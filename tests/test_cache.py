import json
from unittest.mock import AsyncMock

from test_db import setup

from app import cache, queue, songs


async def test_lifetimes(monkeypatch):
    r = queue.redis
    f = dict(id="file", kind="audio", size=5)
    for i, ttl in enumerate([30, 30, 90, 30]):
        await cache.delivered(
            r, "k", str(i), f, cached=i > 0, now=i if i < 3 else 32 * cache.DAY
        )
        assert ttl * cache.DAY - 2 <= await r.ttl("k") <= ttl * cache.DAY
        assert await r.get("history:" + str(i)) == "k"
    await cache.delivered(r, "k", "old", dict(f, id="old"), cached=True)
    assert json.loads(await r.get("k"))["id"] == "file"
    monkeypatch.setattr(
        r, "info", AsyncMock(return_value={"used_memory": 70, "maxmemory": 100})
    )
    await cache.put(r, "optional", "data", 60)
    assert not await r.exists("optional")
    await cache.delivered(r, "new", "job", f, cached=False)
    assert not await r.exists("new")


async def test_search(monkeypatch):
    monkeypatch.setattr(songs, "redis", queue.redis)
    lookup = AsyncMock(return_value=[{"title": "fake"}])
    monkeypatch.setattr(songs, "fetch_results", lookup)
    assert await songs.lookup(None, "Hello world") == await songs.lookup(
        None, "hello  WORLD"
    )
    lookup.assert_awaited_once()
    assert await queue.redis.ttl(cache.search_key("hello world")) in (1799, 1800)
