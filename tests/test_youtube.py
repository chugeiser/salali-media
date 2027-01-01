from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_db import job, setup

from app import db, media, queue, source, worker, youtube

link = "https://www.youtube.com/watch?v=12345678901&list=RD12345678901&start_radio=1"


def test_canonical():
    assert youtube.canonical(link) == "https://www.youtube.com/watch?v=12345678901"
    assert youtube.canonical("https://youtu.be/12345678901") == youtube.canonical(link)
    with pytest.raises(source.Problem):
        youtube.canonical("https://evil.org/watch?v=12345678901")


@pytest.mark.parametrize(
    "bad",
    [
        dict(has_drm=True),
        dict(availability="private"),
        dict(age_limit=18),
        dict(url="https://127.0.0.1/x"),
        dict(protocol="m3u8"),
    ],
)
def test_refuse(bad):
    info = dict(
        extractor_key="Youtube",
        availability="public",
        protocol="https",
        url="https://example.googlevideo.com/video",
    )
    with pytest.raises(source.Problem):
        youtube.parse(info | bad, False)


async def test_empty(tmp_path, monkeypatch):
    app = web.Application()

    async def stream(request):
        return web.Response(body=b"")

    app.router.add_get("/tunnel", stream)
    async with TestServer(app) as srv, aiohttp.ClientSession() as session:
        monkeypatch.setattr(media, "api", str(srv.make_url("/")).rstrip("/"))
        with pytest.raises(media.EmptyStream):
            await media.download(
                session,
                media.api + "/tunnel?id=1",
                tmp_path / "source",
                100,
                AsyncMock(),
                dict(rx=0),
                True,
            )


@pytest.mark.parametrize("q", [0, 360, 480])
async def test_primary(q, monkeypatch, tmp_path):
    await db.change("file", 3)
    j = job(1)
    j.site = "youtube"
    j.q = q
    j.fmt = "video" if q else "mp3320"
    await db.reserve(j)
    await queue.push(j, dict(url=link, key="test"))
    await queue.pop()
    monkeypatch.setattr(worker, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(source, "resolve", AsyncMock(return_value=("empty", "Title")))
    fallback = AsyncMock(
        return_value=(["video", "audio"] if q else ["audio"], "Test.mp4")
    )
    monkeypatch.setattr(youtube, "resolve", fallback)

    async def download(session, url, path, cap, progress, meter, trusted):
        if url == "empty":
            raise media.EmptyStream("empty")
        assert not trusted
        args = (
            ["color=s=640x480:d=1", "-c:v", "libx264", "-f", "mp4"]
            if url == "video"
            else ["sine=d=1", "-c:a", "aac", "-f", "mp4"]
        )
        await media.execute("ffmpeg", "-v", "error", "-f", "lavfi", "-i", *args, path)
        meter.get("shared", meter)["rx"] += path.stat().st_size

    monkeypatch.setattr(media, "download", download)

    async def send(bot, uid, kind, file, info):
        v, a, *_ = await media.probe(file.path)
        assert a and (not q or v["height"] == q)
        return "fid"

    monkeypatch.setattr(worker, "send", send)
    await worker.work(AsyncMock(), None, j)
    source.resolve.assert_not_called()
    fallback.assert_awaited_once_with(link, q, not q)
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        assert row.state == "done" and row.rx > 0 and row.size > 0


@pytest.mark.parametrize("behavior", ["parts", "ignore", "wrong", "oversize"])
async def test_video_blocks(tmp_path, monkeypatch, behavior):
    from types import SimpleNamespace

    body = b"abcdefghijk"
    requests = []

    async def stream(request):
        requests.append(request.headers["Range"])
        if behavior == "ignore":
            return web.Response(body=body)
        start = int(request.headers["Range"].split("=")[1].split("-")[0])
        if behavior == "wrong" and start:
            start = 0
        data = body[start : start + 4]
        return web.Response(
            status=206,
            body=data,
            headers={
                "Content-Range": f"bytes {start}-{start + len(data) - 1}/{len(body)}"
            },
        )

    app = web.Application()
    app.router.add_get("/tunnel", stream)
    monkeypatch.setattr(media, "VIDEO_BLOCK", 4)
    monkeypatch.setattr(
        media, "urlsplit", lambda url: SimpleNamespace(hostname="test.googlevideo.com")
    )
    async with TestServer(app) as srv, aiohttp.ClientSession() as session:
        monkeypatch.setattr(media, "api", str(srv.make_url("/")).rstrip("/"))
        path = tmp_path / "test"
        meter = dict(rx=0, youtube_video=True)
        task = media.download(
            session,
            media.api + "/tunnel?id=x",
            path,
            10 if behavior == "oversize" else 11,
            AsyncMock(),
            meter,
            True,
        )
        if behavior in ("wrong", "oversize"):
            with pytest.raises(source.Problem):
                await task
            assert meter["rx"] == (4 if behavior == "wrong" else 0)
        else:
            await task
            assert path.read_bytes() == body and meter["rx"] == 11
            assert len(requests) == (1 if behavior == "ignore" else 3)
