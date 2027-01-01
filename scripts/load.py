"""Run with python -m scripts.load on an isolated local fixture."""

import asyncio
import json
import shutil
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import fakeredis.aioredis
import psutil

from app import db, media, queue, worker


async def run(n):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        queue.root = worker.root = base
        queue.redis = worker.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        db.engine = db.create_async_engine(f"sqlite+aiosqlite:///{base}/load.db")
        async with db.engine.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        sample = base / "sample.mp4"
        await media.execute(
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=640x360:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=d=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            sample,
        )

        async def copy(session, url, path, cap, progress, meter, trusted):
            await asyncio.to_thread(shutil.copyfile, sample, path)
            meter["rx"] = sample.stat().st_size

        media.download = copy
        bot = AsyncMock()
        bot.send_audio.return_value.audio.file_id = "test"
        await db.change("file", 5)

        async def submit(i):
            await db.touch(i)
            j = db.Job(id=uuid4().hex, uid=i, mid=i, fmt="mp3192", site="direct", q=0)
            await db.reserve(j)
            await queue.push(j, dict(url="https://example.org/a.mp4", key=f"test:{i}"))

        psutil.cpu_percent()
        start = time.monotonic()
        await asyncio.gather(*(submit(i) for i in range(1, n + 1)))
        peak = await queue.redis.zcard("queue")
        task = asyncio.create_task(worker.scheduler(bot, None))
        cpu = ram = disk = 0
        try:
            async with asyncio.timeout(900):
                while True:
                    cpu = max(cpu, psutil.cpu_percent())
                    ram = max(ram, psutil.virtual_memory().used)
                    disk = max(
                        disk,
                        sum(p.stat().st_size for p in base.rglob("*") if p.is_file()),
                    )
                    async with db.tx() as sql:
                        rows = (
                            await sql.scalars(
                                db.s.select(db.Job).where(db.Job.ended.is_not(None))
                            )
                        ).all()
                    if len(rows) == n:
                        break
                    await asyncio.sleep(0.2)
            elapsed = sorted(j.ended - j.started for j in rows)
            print(
                json.dumps(
                    dict(
                        requests=n,
                        ok=sum(j.state == "done" for j in rows),
                        seconds=round(time.monotonic() - start, 2),
                        p95_seconds=round(elapsed[int(0.95 * n + 0.999) - 1], 2),
                        peak_queue=peak,
                        host_peak_cpu_pct=cpu,
                        host_peak_used_mb=ram // db.MB,
                        peak_dir_bytes=disk,
                    )
                ),
                flush=True,
            )
            assert all(j.state == "done" for j in rows)
        finally:
            task.cancel()
            await asyncio.gather(task, *worker.running.values(), return_exceptions=True)
            worker.running.clear()
            await db.engine.dispose()
            await queue.redis.aclose()


async def main():
    for n in (10, 50, 100):
        await run(n)


if __name__ == "__main__":
    asyncio.run(main())
