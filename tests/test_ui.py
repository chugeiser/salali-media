from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_db import job, setup

from app import catalog, db, main, media, queue, source, ui, worker


def test_links():
    assert (
        ui.extract("Смотри (https://youtu.be/12345678901).")
        == "https://youtu.be/12345678901"
    )
    with pytest.raises(source.Problem):
        ui.extract("https://a.org https://b.org")
    with pytest.raises(source.Problem):
        ui.extract("файл")
    assert ui.progress_bar(125).endswith("100%")
    assert ui.format_name("mp3256", 0) == "MP3 · 256 кбит/с"


def test_cards():
    card = dict(site="youtube", title="Test", video=True, choices=[720, 360])
    text, buttons = ui.card("a", card, 47)
    assert "47 МиБ" in text and "720p" in buttons.inline_keyboard[0][0].text
    _, extra = ui.card("a", card, 47, True)
    assert extra.inline_keyboard[-1][-1].callback_data == "pick:a"
    assert all(
        len(b.callback_data.encode()) <= 64
        for row in extra.inline_keyboard
        for b in row
    )


async def test_retry(tmp_path, monkeypatch):
    for module in (worker, main, catalog):
        monkeypatch.setattr(module, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    await db.change("file", 2)
    j = job(3)
    await db.reserve(j)
    url = "https://example.org/a.mp4"
    card = dict(uid=1, site="direct", video=True, url=url, title="test", choices=[720])
    await queue.push(j, dict(url=url, card=card))
    await queue.pop()
    bot = AsyncMock()
    monkeypatch.setattr(
        media, "download", AsyncMock(side_effect=media.EmptyStream("empty"))
    )
    await worker.work(bot, None, j)
    actions = bot.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard
    _, id, fmt, q = actions[0][0].callback_data.split(":")
    with pytest.raises(source.Problem):
        await catalog.show(2, id)
    await catalog.show(1, id)
    m = SimpleNamespace(message_id=3)
    await catalog.enqueue(bot, m, 1, id, fmt, int(q))
    with pytest.raises(source.Problem):
        await catalog.enqueue(bot, m, 1, id, fmt, int(q))
    assert "№1" in (await main.tasks(bot, 1))[0]
    await main.tasks(bot, 1, True)
    assert not await queue.pop()
    assert "нет" in (await main.tasks(bot, 1))[0]


async def test_network_retry(monkeypatch):
    monkeypatch.setattr(media.asyncio, "sleep", AsyncMock())
    transfer = AsyncMock(side_effect=[media.TemporaryFailure("busy"), None])
    monkeypatch.setattr(media, "transfer", transfer)
    await media.download(None, None, None, 1, None, dict(rx=0), False)
    assert transfer.await_count == 2
    transfer = AsyncMock(side_effect=source.Problem("restricted"))
    monkeypatch.setattr(media, "transfer", transfer)
    with pytest.raises(source.Problem):
        await media.download(None, None, None, 1, None, dict(rx=0), False)
    assert transfer.await_count == 1


async def test_mp3_estimate(tmp_path, monkeypatch):
    monkeypatch.setattr(
        media,
        "probe",
        AsyncMock(return_value=(None, "aac", dict(duration=1800), False)),
    )
    with pytest.raises(source.Problem, match="192 кбит"):
        await media.process(tmp_path / "a", "mp3320", 0, 47 * db.MB, "Title")


def test_upload_name(tmp_path):
    upload = worker.Upload(tmp_path / "media.mp3", {}, "../../Demo / Song")
    assert "/" not in upload.filename and upload.filename.endswith(".mp3")
