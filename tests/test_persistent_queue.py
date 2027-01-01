import json

from test_db import setup

from app import db, queue


async def test_queue_restores_from_database_after_redis_restart():
    j = db.Job(id="a" * 32, uid=1, mid=10, site="direct", fmt="orig", q=0)
    await db.reserve(j)
    data = {"url": "https://example.org/song.mp3", "key": "test:key"}
    await queue.push(j, data)

    await queue.redis.flushdb()
    assert await db.recover() == []
    restored = await queue.restore()
    assert [item.id for item in restored] == [j.id]
    assert json.loads(await queue.redis.get("task:" + j.id)) == data
    assert await queue.pop() == j.id


async def test_running_job_is_interrupted_after_restart():
    j = db.Job(id="b" * 32, uid=1, mid=11, site="direct", fmt="orig", q=0)
    await db.reserve(j)
    await queue.push(j, {"url": "https://example.org/song.mp3"})
    async with db.tx() as session:
        (await session.get(db.Job, j.id)).state = "running"
    interrupted = await db.recover()
    assert [item.id for item in interrupted] == [j.id]
    assert await queue.restore() == []
