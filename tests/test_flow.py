import json

import aiohttp
from aiogram.types import Update
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_db import setup

from app import admin, catalog, config, db, main, media, queue, source, worker


async def test_bot_flow(monkeypatch, tmp_path):
    await db.change("file", 5)
    app = web.Application()
    fixture = tmp_path / "file.mp4"
    await media.execute(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=s=320x240:d=1",
        "-f",
        "lavfi",
        "-i",
        "sine=d=1",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        fixture,
    )
    calls = []
    user = dict(id=1, is_bot=False, first_name="Test")
    base = dict(message_id=7, date=1700000000, chat=dict(id=1, type="private"))

    async def api(r):
        data = await r.post()
        method = r.match_info["method"]
        calls.append((method, dict(data)))
        if method == "answerCallbackQuery":
            return web.json_response(dict(ok=True, result=True))
        result = dict(base, text=data.get("text", ""))
        if method == "sendAudio":
            result["audio"] = dict(
                file_id="cache-id", file_unique_id="unique", duration=1
            )
        return web.json_response(dict(ok=True, result=result))

    async def resolve(r):
        return web.json_response(
            dict(
                status="tunnel", url=source.api + "/tunnel?id=test", filename="Demo.mp4"
            )
        )

    async def stream(r):
        return web.FileResponse(fixture)

    app.router.add_post("/bot123456:test/{method}", api)
    app.router.add_post("/", resolve)
    app.router.add_get("/tunnel", stream)
    from unittest.mock import AsyncMock

    primary = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(worker.youtube, "resolve", primary)
    monkeypatch.setattr(worker, "root", tmp_path)
    for module in (main, admin, catalog, worker):
        monkeypatch.setattr(module, "redis", queue.redis)
    async with TestServer(app) as srv, aiohttp.ClientSession() as session:
        url = str(srv.make_url("/")).rstrip("/")
        monkeypatch.setenv("BOT_TOKEN", "123456:test")
        monkeypatch.setenv("BOT_API", url)
        for module in (source, media):
            monkeypatch.setattr(module, "api", url)
        async with config.make_bot().context() as bot:
            for i in range(2):
                msg = {**base, "from": user, "text": "https://youtu.be/12345678901"}
                await main.dp.feed_update(
                    bot, Update(update_id=i * 2 + 1, message=msg), http=session
                )
                buttons = json.loads(calls[-1][1]["reply_markup"])["inline_keyboard"]
                data = next(
                    b["callback_data"]
                    for row in buttons
                    for b in row
                    if "mp3320" in b["callback_data"]
                )
                query = {
                    "id": str(i),
                    "from": user,
                    "message": msg,
                    "data": data,
                    "chat_instance": "abc",
                }
                await main.dp.feed_update(
                    bot, Update(update_id=i * 2 + 2, callback_query=query), http=session
                )
                id = await queue.pop()
                assert id, calls
                async with db.tx() as sql:
                    j = await sql.get(db.Job, id)
                await worker.work(bot, session, j)
                async with db.tx() as sql:
                    row = await sql.get(db.Job, id)
                    assert row.state == "done", calls
                    assert row.cached == bool(i)
                    assert row.tx == (0 if i else row.size)
    primary.assert_awaited_once()
    uploads = [p["audio"] for method, p in calls if method == "sendAudio"]
    assert len(uploads) == 2 and uploads[1] == "cache-id"
