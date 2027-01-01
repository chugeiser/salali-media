from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendVideo
from test_db import job, setup

from app import db, media, queue, source, worker


async def test_bad_cache(monkeypatch, tmp_path):
    j = job(5)
    await db.reserve(j, 123)
    await queue.push(
        j,
        dict(
            hit=dict(id="old", kind="video", size=123),
            url="https://example.org/a.mp4",
            key="cache",
        ),
    )
    monkeypatch.setattr(worker, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    monkeypatch.setattr(media, "space", lambda *a: None)
    bot = AsyncMock()
    bot.send_video.side_effect = TelegramBadRequest(
        method=SendVideo(chat_id=1, video="old"), message="invalid file"
    )
    monkeypatch.setattr(
        source, "resolve", AsyncMock(side_effect=source.Problem("unavailable"))
    )
    await worker.work(bot, None, j)
    source.resolve.assert_awaited_once()
    async with db.tx() as sql:
        row = await sql.get(db.Job, j.id)
        assert not row.reserved and row.state == "error"


async def test_rollover(monkeypatch):
    await db.reserve(job(1))
    await db.finish("1", "done", 30, 30, 30)
    monkeypatch.setattr(db, "boundaries", lambda: (10**11, 0))
    async with db.tx() as sql:
        assert not await db.usage(sql, await sql.get(db.User, 1))


@pytest.mark.parametrize(
    "url",
    [
        "https://rutube.ru/video/private/123",
        "https://soundcloud.com/a/b/s-123",
        "https://example.org/a.mp4?access_token=123",
    ],
)
def test_private(url):
    with pytest.raises(source.Problem):
        source.platform(url)
