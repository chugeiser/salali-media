import os
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from redis.asyncio import Redis

cloud = os.getenv("BOT_API", "").rstrip("/") == "https://api.telegram.org"
upload_limit = 47 if cloud else 1900
admins = {int(i) for i in os.getenv("ADMINS", "").split(",") if i.strip()}
root = Path(os.getenv("WORK_DIR", "work")).resolve()
api = os.getenv("COBALT_URL", "http://cobalt:9000").rstrip("/")
redis = Redis.from_url(
    os.getenv("REDIS_URL", "redis://redis"), decode_responses=True, socket_timeout=5
)


def make_bot():
    server = TelegramAPIServer.from_base(os.getenv("BOT_API", "http://telegram:8081"))
    return Bot(os.environ["BOT_TOKEN"], session=AiohttpSession(api=server, timeout=300))


def admin(uid):
    return uid in admins
