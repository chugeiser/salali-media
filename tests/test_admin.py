import pytest
from test_db import job, setup

from app import admin, config, db, main


async def test_panel(monkeypatch):
    monkeypatch.setattr(config, "admins", {42})
    with pytest.raises(admin.Problem):
        await admin.panel(1, "block:1", None)
    await admin.panel(42, "block:1", None)
    with pytest.raises(admin.Problem):
        await db.reserve(job(1))
    await admin.panel(42, "block:1", None)
    await admin.value(42, "quota:1", "50", None)
    j = job(1)
    await db.reserve(j)
    assert j.reserved == 50 * db.MB
    await db.finish("1", "done", 100, 90, 90)
    assert "успешно 1" in await admin.stats()
    assert "Файл" in await main.history(1) and "720p" in await main.history(1)
    assert "пуста" in await main.history(1, True)
    assert "Файлов 1" in await main.profile(1)
    await admin.value(42, "set:quality", "2160", None)
    assert (await db.settings())["quality"] == 2160
    with pytest.raises(admin.Problem):
        await admin.value(42, "set:workers", "0", None)


def test_bot(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:test")
    assert config.make_bot().id == 123456
    assert [[b.callback_data for b in row] for row in main.home.inline_keyboard] == [
        ["video", "audio"],
        ["status", "history"],
        ["profile", "prefs"],
        ["help"],
    ]
