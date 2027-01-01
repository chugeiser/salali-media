import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as s
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import mapped_column as col

from . import config as runtime
from .source import Problem

MB = 1024**2
defaults = dict(
    daily=1024,
    file=500,
    quality=1080,
    active=1,
    workers=2,
    encoders=1,
    queue=100,
    day_budget=0,
    month_budget=0,
    cache=1,
    charge=0,
    maintenance=0,
    alerts=1,
    ram=90,
    disk=1024,
    threshold=80,
    errors=5,
    disabled=[],
)
engine = create_async_engine(
    os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db"), pool_pre_ping=True
)
lock = asyncio.Lock()


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id = col(s.BigInteger, primary_key=True, autoincrement=False)
    created = col(s.Float, default=time.time)
    seen = col(s.Float, default=time.time)
    blocked = col(s.Boolean, default=False)
    quota = col(s.Integer, default=0)
    reset = col(s.Float, default=0)
    quality = col(s.Integer, default=720)


class Settings(Base):
    __tablename__ = "settings"
    id = col(s.Integer, primary_key=True)
    data = col(s.JSON, default=dict)


class Job(Base):
    __tablename__ = "jobs"
    id = col(s.String(32), primary_key=True)
    uid = col(s.BigInteger, index=True)
    mid = col(s.BigInteger)
    started = col(s.Float, default=time.time, index=True)
    ended = col(s.Float)
    state = col(s.String(16), default="queued", index=True)
    site = col(s.String(32))
    fmt = col(s.String(16))
    q = col(s.Integer)
    reserved = col(s.BigInteger, default=0)
    network = col(s.BigInteger, default=0)
    spent = col(s.BigInteger, default=0)
    size = col(s.BigInteger, default=0)
    rx = col(s.BigInteger, default=0)
    tx = col(s.BigInteger, default=0)
    cached = col(s.Boolean, default=False)
    hidden = col(s.Boolean, default=False)
    payload = col(s.JSON)


@asynccontextmanager
async def tx():
    async with lock, async_sessionmaker(engine, expire_on_commit=False).begin() as db:
        if engine.dialect.name == "postgresql":
            await db.execute(s.text("SELECT pg_advisory_xact_lock(716205)"))
        else:
            await db.execute(s.text("BEGIN IMMEDIATE"))
        yield db


async def config(db):
    row = await db.get(Settings, 1)
    values = defaults | (row.data if row else {})
    values["file"] = min(values["file"], runtime.upload_limit)
    return values


async def settings():
    async with tx() as db:
        return await config(db)


async def change(key, value):
    async with tx() as db:
        row = await db.get(Settings, 1)
        if not row:
            row = Settings(id=1, data={})
            db.add(row)
        row.data = {**row.data, key: value}


async def touch(uid):
    async with tx() as db:
        u = await db.get(User, uid)
        if not u:
            u = User(id=uid)
            db.add(u)
        u.seen = time.time()
        return u


def boundaries():
    day = datetime.now(ZoneInfo("Europe/Moscow")).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return day.timestamp(), day.replace(day=1).timestamp()


async def total(db, expr, *where):
    return int(
        await db.scalar(s.select(s.func.coalesce(s.func.sum(expr), 0)).where(*where))
    )


async def usage(db, u):
    return await total(
        db, Job.spent, Job.uid == u.id, Job.ended >= max(boundaries()[0], u.reset)
    ) + await total(db, Job.reserved, Job.uid == u.id)


async def reserve(j, hit=0, *, retry=False):
    async with tx() as db:
        c = await config(db)
        u = await db.get(User, j.uid)
        if not u or u.blocked or c["maintenance"] or j.site in c["disabled"]:
            raise Problem("Сервис временно недоступен.")
        if j.q > c["quality"] or hit > c["file"] * MB:
            raise Problem("Изменились ограничения. Пришлите ссылку заново.")
        if retry:
            current = await db.get(Job, j.id)
            # Switch between a network reservation and a Telegram cache hit.
            if not current or current.ended or bool(current.network) != bool(hit):
                raise Problem("Повторная загрузка недоступна.")
            j = current
            j.reserved = 0
            j.state = "running"
            await db.flush()
        active = s.and_(Job.ended.is_(None), Job.id != j.id)
        if (
            await db.scalar(
                s.select(s.func.count())
                .select_from(Job)
                .where(active, Job.uid == j.uid)
            )
            >= c["active"]
        ):
            raise Problem("Уже есть активная задача.")
        if (
            await db.scalar(s.select(s.func.count()).select_from(Job).where(active))
            >= c["queue"]
        ):
            raise Problem("Очередь заполнена.")
        left = (u.quota or c["daily"]) * MB - await usage(db, u)
        if hit:
            j.reserved = hit if c["charge"] else 0
            if j.reserved > max(left, 0):
                raise Problem("Суточный лимит исчерпан.")
            j.network = 0
        else:
            cap = min(c["file"] * MB, left)
            if cap <= 0:
                raise Problem("Суточный лимит исчерпан.")
            for key, ts in zip(("day_budget", "month_budget"), boundaries()):
                if c[key]:
                    used = await total(
                        db, Job.rx + Job.tx, Job.ended >= ts
                    ) + await total(db, Job.network)
                    cap = min(cap, (c[key] * MB - used) // 2)
            if cap <= 0:
                raise Problem("Исчерпан бюджет трафика сервера.")
            j.reserved = cap
            j.network = 2 * cap
        db.add(j)
        return j


async def finish(id, state, rx=0, tx_bytes=0, size=0, cached=False):
    async with tx() as db:
        j = await db.get(Job, id)
        if not j or j.ended:
            return
        j.state, j.ended, j.rx, j.tx, j.size, j.cached = (
            state,
            time.time(),
            rx,
            tx_bytes,
            size,
            cached,
        )
        j.spent = min(j.reserved, size)
        j.reserved = j.network = 0


async def recover():
    async with tx() as db:
        rows = (
            await db.scalars(
                s.select(Job).where(
                    Job.ended.is_(None),
                    s.or_(Job.state != "queued", Job.payload.is_(None)),
                )
            )
        ).all()
        for j in rows:
            j.state = "interrupted"
            j.ended = time.time()
            j.reserved = j.network = 0
        return rows
