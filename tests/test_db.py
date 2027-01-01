import asyncio

import fakeredis.aioredis
import pytest

from app import db, queue
from app.db import MB, Job, Problem


@pytest.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    eng = db.create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/db")
    monkeypatch.setattr(db, "engine", eng)
    monkeypatch.setattr(db, "lock", asyncio.Lock())
    monkeypatch.setattr(
        queue, "redis", fakeredis.aioredis.FakeRedis(decode_responses=True)
    )
    async with eng.begin() as conn:
        await conn.run_sync(db.Base.metadata.create_all)
    await db.touch(1)
    yield
    await eng.dispose()


def job(i):
    return Job(id=str(i), uid=1, q=720, fmt="video", site="direct", mid=3)


async def test_reserve():
    await db.change("active", 10)
    await db.change("daily", 600)
    results = await asyncio.gather(
        *(db.reserve(job(i)) for i in range(10)), return_exceptions=True
    )
    assert sum(isinstance(x, Problem) for x in results) == 8
    async with db.tx() as session:
        assert await db.total(session, Job.reserved) == 600 * MB
    await db.finish("0", "cancelled", 420)
    await db.recover()
    async with db.tx() as session:
        assert await db.total(session, Job.reserved) == 0


async def test_cache():
    assert queue.key(
        "youtube", "https://youtu.be/12345678901", "video", 720
    ) == queue.key("youtube", "https://youtube.com/watch?v=12345678901", "video", 720)
    await db.reserve(job(1), 100)
    await db.finish("1", "done", size=100, cached=True)
    async with db.tx() as s:
        assert await db.usage(s, await s.get(db.User, 1)) == 0
    await db.change("charge", 1)
    await db.reserve(job(2), 100)
    await db.finish("2", "done", size=100, cached=True)
    async with db.tx() as s:
        assert await db.usage(s, await s.get(db.User, 1)) == 100


async def test_queue():
    j = job(1)
    await db.reserve(j)
    await queue.push(j, {})
    assert await queue.cancel(j.id)
    assert not await queue.pop()
    await queue.push(j, {})
    assert await queue.pop() == "1"


def test_clean(monkeypatch, tmp_path):
    monkeypatch.setattr(queue, "root", tmp_path)
    for x in ["a" * 32, "b" * 32, "other"]:
        (tmp_path / x).mkdir()
    queue.clean({"a" * 32})
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a" * 32, "db", "other"]
