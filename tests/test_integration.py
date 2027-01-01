import asyncio
import time
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_db import job, setup

from app import catalog, db, media, queue, source, worker


async def test_contract(tmp_path, monkeypatch):
    app = web.Application()

    async def resolve(request):
        body = await request.json()
        assert body["alwaysProxy"] and body["audioFormat"] == "best"
        assert body["localProcessing"] == "disabled"
        q = min(int(body["videoQuality"]), 720)
        return web.json_response(
            dict(
                status="tunnel",
                url=source.api + "/tunnel?id=1",
                filename=f"Demo ({q}p, youtube, demo).mp4",
            )
        )

    async def stream(request):
        if request.query["id"] == "2":
            raise web.HTTPFound("https://127.0.0.1/a.mp4")
        return web.Response(body=b"1234")

    app.router.add_post("/", resolve)
    app.router.add_get("/tunnel", stream)
    monkeypatch.setattr(catalog, "redis", queue.redis)
    async with TestServer(app) as srv, aiohttp.ClientSession() as session:
        for module in (source, media):
            monkeypatch.setattr(module, "api", str(srv.make_url("/")).rstrip("/"))
        name, options = await catalog.inspect_link(
            session, "https://youtu.be/12345678901", "youtube", 720, db.defaults
        )
        assert name == "Demo" and options == [720, 480, 360]

        async def pull(id, cap):
            await media.download(
                session,
                source.api + f"/tunnel?id={id}",
                tmp_path / "media",
                cap,
                AsyncMock(),
                dict(rx=0),
                True,
            )

        await pull(1, 4)
        assert (tmp_path / "media").read_bytes() == b"1234"
        with pytest.raises(source.Problem):
            await pull(1, 3)
        with pytest.raises(source.Problem):
            await pull(2, 5)


async def test_mixed_dns(monkeypatch):
    monkeypatch.setattr(
        asyncio.get_running_loop(),
        "getaddrinfo",
        AsyncMock(
            return_value=[
                (2, 1, 6, "", (ip, 443)) for ip in ("8.8.8.8", "192.168.10.1")
            ]
        ),
    )
    with pytest.raises(source.Problem):
        await source.Resolver().resolve("example.org", 443)


async def test_lost_redis(monkeypatch):
    monkeypatch.setattr(worker, "redis", queue.redis)
    j = job(1)
    j.started = time.time() - 61
    await db.reserve(j)
    await worker.reconcile(AsyncMock())
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        assert not row.reserved and row.state == "interrupted"


async def test_budget():
    await db.change("day_budget", 50)
    await db.change("active", 2)
    j = job(1)
    await db.reserve(j)
    assert j.reserved == 25 * db.MB
    with pytest.raises(source.Problem):
        await db.reserve(job(2))
    await db.finish("1", "cancelled", 10 * db.MB)
    j = job(3)
    await db.reserve(j)
    assert j.reserved == 20 * db.MB


async def test_sending():
    await db.reserve(job(1))
    async with db.tx() as sql:
        (await sql.get(db.Job, "1")).state = "sending"
    with pytest.raises(source.Problem):
        await db.reserve(job(2))


async def test_upload(tmp_path):
    p = tmp_path / "sample"
    p.write_bytes(b"1234")
    meter = dict(tx=0)
    assert [x async for x in worker.Upload(p, meter).read(None)] == [b"1234"]
    assert meter["tx"] == 4
