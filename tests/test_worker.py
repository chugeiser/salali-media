import asyncio
from unittest.mock import AsyncMock

from test_db import job, setup

from app import db, media, queue, source, worker


async def test_cancel_active(monkeypatch, tmp_path):
    j = job(3)
    await db.reserve(j)
    await queue.push(j, dict(url="https://example.org/a.mp4"))
    await queue.pop()
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(worker, "redis", queue.redis)
    monkeypatch.setattr(media, "space", lambda *a: None)
    started = asyncio.Event()

    async def download(*args):
        started.set()
        await asyncio.sleep(10)

    monkeypatch.setattr(media, "download", download)
    bot = AsyncMock()
    task = asyncio.create_task(worker.work(bot, None, j))
    worker.running[j.id] = task
    await asyncio.wait_for(started.wait(), 3)
    await worker.stop(bot, j)
    await task
    worker.running.clear()
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        assert row.state == "cancelled" and not row.reserved
    assert not (tmp_path / j.id).exists()


async def test_cached_no_download(monkeypatch, tmp_path):
    j = job(4)
    await db.reserve(j, 300)
    await queue.push(j, dict(hit=dict(id="fid", size=300, kind="video")))
    monkeypatch.setattr(worker, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(source, "resolve", AsyncMock())
    bot = AsyncMock()
    await worker.work(bot, None, j)
    bot.send_video.assert_awaited_once()
    source.resolve.assert_not_called()
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        assert row.cached and row.size == 300 and row.rx == row.tx == 0
