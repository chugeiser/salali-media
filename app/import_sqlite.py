"""Offline one-way import into an empty migrated PostgreSQL database."""

import asyncio
from pathlib import Path

import sqlalchemy as s

from . import db


async def copy(source, target):
    async with source.connect() as src, target.begin() as dst:
        version = s.text("SELECT version_num FROM alembic_version")
        if (await src.execute(version)).scalar_one() != (
            await dst.execute(version)
        ).scalar_one():
            raise ValueError("Разные версии схемы")
        if await src.scalar(
            s.select(s.func.count(db.Job.id)).where(db.Job.ended.is_(None))
        ):
            raise ValueError("Есть незавершённые задания")
        for table in db.Base.metadata.sorted_tables:
            if await dst.scalar(s.select(s.func.count()).select_from(table)):
                raise ValueError("Целевая база не пуста")
            stream = await src.stream(s.select(table))
            async for rows in stream.mappings().partitions(500):
                await dst.execute(table.insert(), [dict(r) for r in rows])
            if await dst.scalar(
                s.select(s.func.count()).select_from(table)
            ) != await src.scalar(s.select(s.func.count()).select_from(table)):
                raise RuntimeError("Разное число строк")


async def main():
    if db.engine.dialect.name != "postgresql" or not Path("/data/bot.db").is_file():
        raise ValueError("Нужны PostgreSQL и /data/bot.db")
    source = db.create_async_engine("sqlite+aiosqlite:////data/bot.db")
    try:
        await copy(source, db.engine)
    finally:
        await source.dispose()
        await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
