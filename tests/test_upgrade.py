import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import SendMessage
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_db import setup

from app import (
    catalog,
    config,
    db,
    language,
    main,
    media,
    playlists,
    preferences,
    profile,
    queue,
    source,
)


async def test_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "root", tmp_path / "work")
    preferences.panel(1, "quick:mp3128", 720, main.back)
    preferences.panel(1, "lang:en", 720, main.back)
    assert preferences.options(1) == dict(lang="en", fmt="mp3128")
    assert preferences.options(2)["fmt"] == "ask"
    fn = AsyncMock()
    await language.translate(
        fn, None, SendMessage(chat_id=1, text=main.welcome, reply_markup=main.home)
    )
    req = fn.await_args.args[1]
    assert (
        "Search by song" in req.text
        and req.reply_markup.inline_keyboard[2][1].text == "Settings"
    )
    assert main.home.inline_keyboard[2][1].text == "Настройки"
    monkeypatch.setattr(catalog, "redis", queue.redis)
    monkeypatch.setattr(catalog, "enqueue", AsyncMock())
    m = AsyncMock()
    m.text = "https://youtu.be/12345678901"
    await catalog.inspect_message(m, None, SimpleNamespace(id=1, quality=720), None)
    assert catalog.enqueue.await_args.args[-2:] == ("mp3128", 0)


async def test_cache_owner(monkeypatch):
    monkeypatch.setattr(playlists, "redis", queue.redis)
    fetch = AsyncMock(return_value=dict(title="A", tracks=[["a", "B"]], limited=False))
    monkeypatch.setattr(playlists, "fetch_album", fetch)
    for uid in (1, 2):
        await playlists.inspect("https://soundcloud.com/test/sets/demo", uid)
    fetch.assert_awaited_once()
    j = db.Job(id="test", uid=1, q=0, fmt="orig", site="direct", mid=1)
    await db.reserve(j, 123)
    await db.finish(j.id, "done", size=123, cached=True)
    await queue.redis.set("history:test", "file:test")
    await queue.redis.set(
        "file:test", json.dumps(dict(size=123, id="cache", kind="audio"))
    )
    with pytest.raises(source.Problem):
        await profile.replay(2, 2, j.id)
    buttons = []
    await profile.history(1, buttons=buttons)
    assert buttons[0][1] == "again:test"
    await profile.replay(1, 2, j.id)
    assert await queue.pop()
    await profile.history(1, True)
    with pytest.raises(source.Problem):
        await profile.replay(1, 2, j.id)


async def test_resume(tmp_path, monkeypatch):
    requests = []

    async def stream(req):
        requests.append(req.headers["Range"])
        start = int(requests[-1].split("=")[1].split("-")[0])
        if len(requests) == 2:
            return web.Response(status=503)
        return web.Response(
            status=206,
            body=b"abcdefgh"[start : start + 4],
            headers={"Content-Range": f"bytes {start}-{start + 3}/8"},
        )

    app = web.Application()
    app.router.add_get("/test", stream)
    monkeypatch.setattr(media, "validate", lambda x: None)
    monkeypatch.setattr(media, "VIDEO_BLOCK", 4)
    monkeypatch.setattr(
        media, "urlsplit", lambda x: SimpleNamespace(hostname="test.googlevideo.com")
    )
    async with TestServer(app) as srv:
        path = tmp_path / "test"
        await media.download(
            None,
            str(srv.make_url("/test")),
            path,
            8,
            AsyncMock(),
            dict(rx=0, youtube_video=True),
            False,
        )
        assert requests == ["bytes=0-3", "bytes=4-7", "bytes=4-7"]
        assert path.read_bytes() == b"abcdefgh"


def test_priority():
    j = SimpleNamespace(fmt="video")
    assert queue.priority(j, {"hit": {"size": 100}}) == 25
    assert queue.priority(j, {"hit": {"size": 9000000}}) == 0
