"""Optional Windows integration check with temporary loopback PostgreSQL."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pgserver


async def check():
    import tempfile

    from app import admin, db, import_sqlite

    with tempfile.TemporaryDirectory() as d:
        url = f"sqlite+aiosqlite:///{Path(d) / 'data.db'}"
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env={**os.environ, "DATABASE_URL": url},
            check=True,
        )
        src = db.create_async_engine(url)
        async with src.begin() as conn:
            await conn.execute(db.User.__table__.insert().values(id=17))
        await import_sqlite.copy(src, db.engine)
        await src.dispose()
        async with db.tx() as sql:
            assert await sql.get(db.User, 17)

    await db.touch(1)
    await db.change("active", 10)
    await db.change("daily", 600)

    async def run(i):
        j = db.Job(id=str(i), uid=1, q=720, fmt="video", site="direct", mid=i)
        try:
            await db.reserve(j)
        except db.Problem:
            return 0
        return j.reserved

    sizes = await asyncio.gather(*(run(i) for i in range(10)))
    assert sum(sizes) == 600 * db.MB
    for i, n in enumerate(sizes):
        if n:
            await db.finish(str(i), "done", 100, 90, 90)
    print(await admin.stats())
    await db.engine.dispose()


if __name__ == "__main__":
    tmp = Path.cwd() / ("pgtest-" + uuid.uuid4().hex)
    with pgserver.get_server(tmp, cleanup_mode="delete") as server:
        os.environ["DATABASE_URL"] = server.get_uri().replace(
            "postgresql://", "postgresql+asyncpg://"
        )
        for args in [("upgrade", "head"), ("check",)]:
            subprocess.run([sys.executable, "-m", "alembic", *args], check=True)
        asyncio.run(check())
