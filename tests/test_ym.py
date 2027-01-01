from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_db import setup

from app import queue, songs, ym


def test_links():
    assert ym.parse("https://music.yandex.ru/album/3/track/42?utm=abc")[:3] == (
        "track",
        "tracks/42",
        "https://music.yandex.ru/album/3/track/42",
    )
    assert ym.parse("https://music.yandex.ru.evil/track/42") is None
    assert ym.parse("https://music.yandex.ru/users/test/playlists/2")[0] == "playlist"
    assert ym.parse("https://music.yandex.ru/playlists/example")[1] is None
    with pytest.raises(ym.Problem):
        ym.parse("https://music.yandex.ru/album/../secret")
    assert ym.lines("1. A — B\n• C - D") == ["A — B", "C - D"]
    assert ym.lines("A — B\nhttps://example.com") == []


def test_card():
    item = dict(
        id=42,
        title="Song",
        artists=[dict(name="Test")],
        durationMs=120000,
        coverUri="avatars.yandex.net/get-test/42/%%",
    )
    row = ym.unpack("album", dict(result=dict(volumes=[[item]])))[0]
    assert row["duration"] == 120 and row["cover"].endswith("400x400")
    assert ym.unpack("playlist", dict(result=dict(tracks=[dict(track=item)]))) == [row]
    assert (
        ym.unpack("track", dict(result=[item | dict(coverUri="fake.site/%%")]))[0][
            "cover"
        ]
        == ""
    )


async def test_unavailable(monkeypatch):
    monkeypatch.setattr(ym, "redis", queue.redis)
    http = MagicMock()
    http.get.return_value.__aenter__.return_value.status = 451
    m = AsyncMock()
    link = ym.parse("https://music.yandex.ru/album/5")
    await ym.start(m, http, 1, link, [])
    assert "Яндекс" in m.answer.await_args.args[0]
    await ym.start(m, http, 1, link, [])
    http.get.assert_called_once()


async def test_list(monkeypatch):
    monkeypatch.setattr(ym, "redis", queue.redis)
    monkeypatch.setattr(songs, "search", AsyncMock())
    m = AsyncMock()
    await ym.start(m, None, 1, None, [f"Artist — Test{i}" for i in range(7)])
    kb = m.answer.await_args.kwargs["reply_markup"]
    call = SimpleNamespace(message=m, data=kb.inline_keyboard[-2][0].callback_data)
    with pytest.raises(ym.Problem):
        await ym.handle(call, None, 2)
    _, kb = await ym.handle(call, None, 1)
    call.data = kb.inline_keyboard[0][0].callback_data
    await ym.handle(call, None, 1)
    songs.search.assert_awaited_once_with(
        m, None, 1, query="Artist — Test6", auto=False
    )
