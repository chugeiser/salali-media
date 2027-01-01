"""Optional Redis data must leave space for the task queue."""

import hashlib
import json
import time

from redis.exceptions import RedisError, ResponseError

DAY = 86400
NORMAL = 30 * DAY
POPULAR = 90 * DAY


async def room(redis):
    try:
        info = await redis.info("memory")
        limit = info.get("maxmemory") or 64 * 1024**2
        return info["used_memory"] < limit * 0.70
    except ResponseError as exc:
        if "unknown command" in str(exc).lower():
            return await redis.dbsize() < 1000
        return False


async def put(redis, key, value, ttl):
    try:
        if len(value.encode()) <= 65536 and await room(redis):
            await redis.set(key, value, ex=ttl)
    except RedisError:
        pass


def search_key(query):
    norm = " ".join(query.casefold().split())
    return "search:v1:" + hashlib.sha256(norm.encode()).hexdigest()


async def delivered(redis, key, job_id, file, *, cached, now=None):
    if not await room(redis):
        return
    now = int(time.time() if now is None else now)

    # Concurrent sends can finish in a different order than their queue snapshots.
    async def update(pipe):
        current = json.loads(await pipe.get(key) or "null")
        if cached and current and current["id"] != file["id"]:
            return
        events = (current or {}).get("uses", []) if cached else []
        uses = [stamp for stamp in events if now - NORMAL < stamp <= now][-2:] + [now]
        ttl = POPULAR if len(uses) == 3 else NORMAL
        pipe.multi()
        pipe.set(key, json.dumps(dict(file, uses=uses)), ex=ttl)
        pipe.set("history:" + job_id, key, ex=ttl)

    await redis.transaction(update, key)
