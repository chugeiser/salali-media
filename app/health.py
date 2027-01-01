import asyncio

import aiohttp

from . import db
from .admin import health
from .config import make_bot


async def check():
    async with aiohttp.ClientSession() as session, make_bot().context() as bot:
        for i in range(15):
            try:
                status, _ = await health(session)
                if "×" not in status and await bot.get_me(request_timeout=5):
                    async with db.tx() as sql:
                        await db.config(sql)
                    print(status + " · Telegram ✓")
                    return
            except Exception:
                pass
            await asyncio.sleep(3)
    raise SystemExit("Проверка сервисов не пройдена")


if __name__ == "__main__":
    asyncio.run(check())
