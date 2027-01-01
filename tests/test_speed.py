import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_db import job, setup

from app import catalog, db, media, queue, source, worker
from app.progress import Rate, Reporter, amount


def test_units():
    assert amount(4) == "4 Б"
    assert amount(8192) == "8.0 КиБ"
    assert amount(2**20) == "1.00 МиБ"
    rate = Rate(4 * 2**20)
    first = rate.update(1024, 0)
    assert "КиБ" in first and "осталось" not in first
    assert rate.update(2048, 0.1) is None
    assert "8.0 КиБ/с" in rate.update(9216, 1)
    assert "осталось" in rate.update(33792, 4)
    for i in range(5, 20):
        rate.update(33792 + 1024 * (i - 4), i)
    assert "1.0 КиБ/с" in rate.update(50176, 20)
    assert len(rate.samples) <= 11


async def test_edit_never_blocks_download():
    events = []
    running = asyncio.Event()

    async def send(label):
        events.append(label)
        if label == "download":
            running.set()
            await asyncio.sleep(30)

    report = Reporter(send)
    await asyncio.wait_for(report("download"), 0.5)
    await asyncio.wait_for(running.wait(), 0.5)
    await report("skipped")
    await asyncio.wait_for(report("processing", True), 0.5)
    assert events == ["download", "processing"]
    assert report.task is None


async def test_quick_audio(monkeypatch):
    monkeypatch.setattr(catalog, "redis", queue.redis)
    resolve = AsyncMock()
    monkeypatch.setattr(source, "resolve", resolve)
    url = "https://youtu.be/12345678901"
    key = queue.key("youtube", url, "mp3320", 0)
    await queue.redis.set(key, json.dumps(dict(id="test", size=500, kind="audio")))
    m = AsyncMock()
    m.text = url
    await catalog.inspect_message(m, None, SimpleNamespace(id=1, quality=720), "audio")
    resolve.assert_not_called()
    rows = m.answer.return_value.edit_text.await_args.kwargs[
        "reply_markup"
    ].inline_keyboard
    assert "⚡" in rows[0][0].text
    assert sum("mp3320" in b.callback_data for row in rows for b in row) == 1
    assert not any("video:" in b.callback_data for row in rows for b in row)


@pytest.mark.parametrize("charge", [0, 1])
async def test_two_requests_one_transfer(monkeypatch, tmp_path, charge):
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(worker, "redis", queue.redis)
    monkeypatch.setattr(media, "space", lambda *a: None)
    await db.change("charge", charge)
    await db.touch(2)
    a, b = job(1), job(2)
    b.uid = 2
    for j in (a, b):
        await db.reserve(j)
        await queue.push(j, dict(key="same", url="https://example.org/a.mp4"))
        await queue.pop()
    waiting = asyncio.Event()
    started = asyncio.Event()

    async def download(*args):
        started.set()
        await asyncio.wait_for(waiting.wait(), 3)
        args[2].write_bytes(b"abc")
        args[5]["rx"] = 3

    async def edit(**kwargs):
        if "Жду результат" in kwargs["text"]:
            waiting.set()

    async def process(src, *args, **kwargs):
        return src, {}

    bot = AsyncMock()
    bot.edit_message_text.side_effect = edit
    monkeypatch.setattr(media, "download", AsyncMock(side_effect=download))
    monkeypatch.setattr(media, "process", process)
    monkeypatch.setattr(worker, "send", AsyncMock(return_value="fid"))
    monkeypatch.setattr(source, "resolve", AsyncMock(return_value=("file", "test")))
    first = asyncio.create_task(worker.work(bot, None, a))
    await asyncio.wait_for(started.wait(), 3)
    await asyncio.gather(first, worker.work(bot, None, b))
    media.download.assert_awaited_once()
    assert worker.send.await_count == 2
    assert worker.send.await_args.args[3] == "fid"
    async with db.tx() as sql:
        row = await sql.get(db.Job, b.id)
        assert row.cached and row.state == "done" and row.spent == 3 * charge
        assert not row.network and not row.rx and not row.reserved


async def test_pair_cancels_sibling(monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def download(session, link, *args):
        if link == "a":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        await started.wait()
        raise source.Problem("failed")

    monkeypatch.setattr(media, "download", download)
    with pytest.raises(source.Problem, match="failed"):
        await asyncio.wait_for(
            media.download_pair(None, ["a", "b"], [1, 2], 100, AsyncMock(), dict(rx=0)),
            2,
        )
    assert stopped.is_set()


@pytest.mark.parametrize("cap", [5, 6])
async def test_pair_budget(monkeypatch, tmp_path, cap):
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer

    both = asyncio.Event()
    requests = []

    async def stream(request):
        requests.append(request.path)
        if len(requests) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 2)
        return web.Response(body=b"abc")

    app = web.Application()
    app.router.add_get("/{name}", stream)
    async with TestServer(app) as srv, ClientSession() as session:
        monkeypatch.setattr(media, "validate", lambda url: None)
        monkeypatch.setattr(media, "Resolver", media.aiohttp.DefaultResolver)
        meter = dict(rx=0)
        paths = [tmp_path / "a", tmp_path / "b"]
        pair = media.download_pair(
            session,
            [str(srv.make_url("/" + p.name)) for p in paths],
            paths,
            cap,
            AsyncMock(),
            meter,
        )
        if cap < 6:
            with pytest.raises(source.Problem, match=media.limit_error):
                await pair
        else:
            await pair
            assert meter["rx"] == 6 and all(p.read_bytes() == b"abc" for p in paths)


async def test_push_wakes_scheduler(monkeypatch):
    wake = asyncio.Event()
    monkeypatch.setattr(queue, "wake", wake)
    j = job(9)
    await db.reserve(j)
    await queue.push(j, {"key": "sample"})
    assert wake.is_set() and await queue.pop() == j.id


async def test_scheduler_skips_duplicate(monkeypatch):
    monkeypatch.setattr(queue, "wake", asyncio.Event())
    monkeypatch.setattr(worker, "running", {})
    await db.change("workers", 2)
    for i, key in enumerate(("same", "same", "other"), 1):
        await db.touch(i)
        j = job(i)
        j.uid = i
        await db.reserve(j)
        await queue.push(j, dict(key=key))

    started = asyncio.Queue()
    release = asyncio.Event()

    async def work(bot, session, j):
        started.put_nowait(j.id)
        await release.wait()

    monkeypatch.setattr(worker, "work", work)
    task = asyncio.create_task(worker.scheduler(None, None))
    try:
        assert await asyncio.wait_for(started.get(), 2) == "1"
        assert await asyncio.wait_for(started.get(), 2) == "3"
        assert await queue.redis.zrank("queue", "2") == 0
        release.set()
        assert await asyncio.wait_for(started.get(), 2) == "2"
    finally:
        task.cancel()
        release.set()
        await asyncio.gather(task, *worker.running.values(), return_exceptions=True)


async def test_live_status(monkeypatch, tmp_path):
    from app import main

    j = job(9)
    await db.reserve(j)
    await queue.push(j, dict(url="https://example.org/a.mp4", key="file"))
    await queue.pop()
    for module in (main, worker):
        monkeypatch.setattr(module, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(media, "space", lambda *a: None)
    monkeypatch.setattr(source, "resolve", AsyncMock(return_value=("file", "test")))
    snapshots = []

    async def download(session, url, path, cap, progress, meter, trusted):
        meter["rx"] = 2048
        path.write_bytes(b"x" * 2048)
        snapshots.append((await main.tasks(None, 1))[0])
        snapshots.append((await main.tasks(None, 2))[0])

    async def process(src, *a, **kw):
        snapshots.append((await main.tasks(None, 1))[0])
        return src, {}

    async def send(bot, uid, kind, file, info):
        file.meter["tx"] = 1024
        snapshots.append((await main.tasks(None, 1))[0])
        return "fid"

    monkeypatch.setattr(media, "download", download)
    monkeypatch.setattr(media, "process", process)
    monkeypatch.setattr(worker, "send", send)
    await worker.work(AsyncMock(), None, j)
    assert "2.0 КиБ" in snapshots[0] and "Скачивание" in snapshots[0]
    assert "Активных загрузок нет" in snapshots[1]
    assert "Обработка" in snapshots[2]
    assert "1.0 КиБ из 2.0 КиБ" in snapshots[3]
    assert j.id not in worker.live


async def test_duplicate_queue_cancellation_and_cache():
    for index in range(35):
        j = job(index)
        j.started = index
        await queue.push(
            j, dict(key="busy", hit={"id": "cached"} if index == 34 else None)
        )
    assert await queue.pop_ready({"busy"}) == ("34", None)
    assert await queue.cancel("0")
    assert await queue.pop_ready({"busy"}) == (None, None)
    assert await queue.pop_ready(set()) == ("1", "busy")
