import asyncio
import hashlib
import json
import re
import shutil
from urllib.parse import parse_qs, urlsplit

from . import db
from .config import redis, root

wake = asyncio.Event()


def key(site, url, fmt, q):
    p = urlsplit(url)
    identity = url.split("#")[0]
    if site == "youtube":
        video = (
            parse_qs(p.query).get("v", [None])[0]
            if p.path == "/watch"
            else p.path.split("/")[-1]
            if p.hostname == "youtu.be" or p.path.startswith("/shorts/")
            else None
        )
        if video and re.fullmatch("[a-zA-Z0-9_-]{11}", video):
            identity = video
    return (
        "file:v1:"
        + hashlib.sha256(json.dumps([site, identity, fmt, q]).encode()).hexdigest()
    )


def priority(j, data):
    size = (data.get("hit") or data.get("card") or {}).get("size")
    if size:
        return 25 if size <= 8 * 1024**2 else 0
    return 10 if getattr(j, "fmt", None) in ("mp3128", "mp3192", "m4a", "ogg") else 0


async def push(j, data):
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        if row and row.ended is None:
            row.payload = data
    async with redis.pipeline() as p:
        p.set("task:" + j.id, json.dumps(data))
        p.zadd("queue", {j.id: j.started - priority(j, data)})
        await p.execute()
    wake.set()


async def restore():
    """Rebuild the volatile index from PostgreSQL after a restart."""
    async with db.tx() as sql:
        jobs = (
            await sql.scalars(
                db.s.select(db.Job)
                .where(db.Job.ended.is_(None), db.Job.state == "queued")
                .order_by(db.Job.started)
            )
        ).all()
    await redis.delete("queue")
    recovered = []
    for j in jobs:
        if not j.payload:
            await db.finish(j.id, "interrupted")
            continue
        async with redis.pipeline() as p:
            p.set("task:" + j.id, json.dumps(j.payload))
            p.zadd("queue", {j.id: j.started - priority(j, j.payload)})
            await p.execute()
        recovered.append(j)
    if recovered:
        wake.set()
    return recovered


async def pop():
    items = await redis.zpopmin("queue")
    return items[0][0] if items else None


async def pop_ready(busy):
    """Leave duplicates queued and cancellable until their first transfer ends."""
    offset = 0
    while ids := await redis.zrange("queue", offset, offset + 31):
        raw = await redis.mget(["task:" + id for id in ids])
        for id, payload in zip(ids, raw):
            data = json.loads(payload or "{}")
            key = None if data.get("hit") else data.get("key")
            if key and key in busy:
                continue
            if await redis.zrem("queue", id):
                return id, key
            # A cancellation changed the ranks. Start again on the next tick.
            return None, None
        offset += len(ids)
        if len(ids) < 32:
            break
    return None, None


async def cancel(id):
    await redis.set("stop:" + id, 1, ex=7200)
    return await redis.zrem("queue", id)


def clean(active):
    root.mkdir(exist_ok=True, parents=True)
    for path in root.iterdir():
        if (
            re.fullmatch("[0-9a-f]{32}", path.name)
            and path.name not in active
            and path.is_dir()
            and not path.is_symlink()
        ):
            shutil.rmtree(path)
