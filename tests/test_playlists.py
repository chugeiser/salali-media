import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_db import setup

from app import catalog, db, playlists, queue, source, worker, ytdlp


@pytest.mark.parametrize("cancel", [False, True])
async def test_set(monkeypatch, cancel):
    for module in (playlists, catalog, worker):
        monkeypatch.setattr(module, "redis", queue.redis)
    entries = [
        {
            "ie_key": "Soundcloud",
            "url": f"https://soundcloud.com/test/t{i}",
            "playlist_title": "Demo",
        }
        for i in range(7)
    ]
    monkeypatch.setattr(
        ytdlp,
        "invoke",
        AsyncMock(
            return_value=(0, b"\n".join(json.dumps(x).encode() for x in entries), b"")
        ),
    )
    _, kb = await playlists.inspect("https://soundcloud.com/test/sets/demo", 1)
    bot = AsyncMock()
    m = SimpleNamespace(message_id=7)

    def handle(data):
        return playlists.handle(bot, m, 1, data)

    rows = kb.inline_keyboard
    _, second = await handle(rows[6][0].callback_data)
    text, _ = await handle(second.inline_keyboard[0][0].callback_data)
    assert "t6" in text
    action = rows[-2][0].callback_data
    with pytest.raises(source.Problem):
        await playlists.handle(bot, m, 2, action)
    for entry in entries[1:]:
        await queue.redis.set(
            "original:" + queue.key("soundcloud", entry["url"], "orig", 0),
            json.dumps(dict(id="cached", kind="audio", size=300)),
        )
    monkeypatch.setattr(
        ytdlp, "resolve", AsyncMock(side_effect=source.Problem("unavailable"))
    )
    monkeypatch.setattr(worker, "send", AsyncMock(return_value="sent"))
    await handle(action)
    with pytest.raises(source.Problem):
        await handle(action)
    count = 0
    while await queue.redis.zcard("queue"):
        assert await queue.redis.zcard("queue") == 1
        id = (await queue.redis.zrange("queue", 0, 0))[0]
        async with db.tx() as sql:
            j = await sql.get(db.Job, id)
        if cancel and count == 1:
            await worker.stop(bot, j)
            break
        await queue.pop()
        await worker.work(bot, None, j)
        count += 1
        assert count <= 7
    assert worker.send.await_count == (0 if cancel else 6)
    assert await queue.redis.zcard("queue") == 0
    if not cancel:
        assert "6 из 7" in bot.edit_message_text.await_args.kwargs["text"]
