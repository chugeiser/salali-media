from unittest.mock import AsyncMock

import pytest
from test_db import setup

from app import queue, songs


async def test_song_pages(monkeypatch):
    monkeypatch.setattr(songs, "redis", queue.redis)
    lookup = AsyncMock(
        return_value=[
            (str(i), f"https://music.apple.com/us/album/{i}") for i in range(8)
        ]
    )
    monkeypatch.setattr(songs, "lookup", lookup)
    m = AsyncMock()
    m.text = "Artist song"
    await songs.search(m, None, 1)
    kb = m.answer.return_value.edit_text.await_args.kwargs["reply_markup"]
    next_page = kb.inline_keyboard[-2][0].callback_data
    _, second = await songs.more(1, next_page)
    assert second.inline_keyboard[0][0].url.endswith("/6")
    with pytest.raises(songs.Problem):
        await songs.more(2, next_page)
    lookup.assert_awaited_once()


async def test_covers_and_take(monkeypatch):
    import json
    from types import SimpleNamespace

    monkeypatch.setattr(songs, "redis", queue.redis)
    monkeypatch.setattr(songs.catalog, "redis", queue.redis)
    doc = {
        "metadata": {
            "licenseurl": songs.CC0,
            "identifier": "demo",
            "mediatype": "audio",
        },
        "files": [{"source": "original", "name": "Demo test.mp3", "size": "42"}],
    }
    item = songs.original(doc, "demo")[0]
    doc["metadata"]["licenseurl"] = "restricted"
    assert not songs.original(doc, "demo")
    other = songs.record(
        "YouTube",
        "Test",
        "https://www.youtube.com/watch?v=12345678901",
        "https://i.ytimg.com/vi/12345678901/hqdefault.jpg",
    )
    assert not any(
        (b.callback_data or "").startswith("take:")
        for row in songs.card(1, "token", [other], 0)[1].inline_keyboard
        for b in row
    )
    await queue.redis.set("songs:1:token", json.dumps([item, other]))
    m = AsyncMock()
    m.photo = None
    m.answer.return_value.message_id = 33
    call = SimpleNamespace(bot=AsyncMock(), message=m, data="browse:token:1")
    await songs.handle(call, None, 1)
    assert m.answer_photo.await_args.args[0] == other["cover"]
    call.data = "take:token:0"
    with pytest.raises(songs.Problem):
        await songs.handle(call, None, 2)
    monkeypatch.setattr(songs, "details", AsyncMock(return_value=[item]))
    await songs.handle(call, None, 1)
    key = await queue.pop()
    data = json.loads(await queue.redis.get("task:" + key))
    assert data["url"] == "https://archive.org/download/demo/Demo%20test.mp3"
    with pytest.raises(songs.Problem):
        await songs.handle(call, None, 1)


async def test_catalog_match(monkeypatch):
    import json
    from types import SimpleNamespace

    track = songs.record(
        "Deezer",
        "Test Artist — Demo",
        "https://www.deezer.com/track/1",
        duration=120,
        artist="Test Artist",
        song="Demo",
    )
    doc = dict(
        metadata=dict(
            identifier="demo",
            mediatype="audio",
            licenseurl=songs.CC0,
            creator="test artist",
        ),
        files=[
            dict(
                name="demo.mp3",
                title="DEMO",
                source="original",
                length="2:01.5",
                size="2048",
            )
        ],
    )
    item = songs.original(doc, "demo")[0]
    assert songs.same_recording(track, item)
    for change in (
        dict(title="Demo Remix"),
        dict(artist="Other"),
        dict(duration=127),
        dict(duration=0),
    ):
        assert not songs.same_recording(track, item | change)
    assert any(
        (b.callback_data or "").startswith("match:")
        for row in songs.card(1, "demo", [track], 0)[1].inline_keyboard
        for b in row
    )
    monkeypatch.setattr(songs, "redis", queue.redis)
    monkeypatch.setattr(songs.catalog, "redis", queue.redis)
    monkeypatch.setattr(
        songs,
        "get",
        AsyncMock(
            side_effect=[{"response": {"docs": [{"identifier": "demo"}]}}, doc, doc]
        ),
    )
    await queue.redis.set("songs:1:demo", json.dumps([track]))
    m = AsyncMock()
    m.answer.return_value.message_id = 15
    await songs.handle(
        SimpleNamespace(data="match:demo:0", message=m, bot=AsyncMock()), None, 1
    )
    job = await queue.pop()
    assert json.loads(await queue.redis.get("task:" + job))["url"] == item["file"]

    async def ambiguous(*args):
        yield item
        yield item

    monkeypatch.setattr(songs, "archive", ambiguous)
    with pytest.raises(songs.Problem):
        await songs.find_open(None, track)


async def test_auto_cc0(monkeypatch):
    track = dict(
        site="Internet Archive · CC0",
        title="Test Song",
        artist="Demo",
        duration=100,
        file="test",
    )
    ref = dict(site="Deezer", title="Test Song", artist="Demo", duration=101)
    assert (
        await songs.automatic(None, "Test Song", [track, track | dict(file="other")])
        is None
    )
    assert await songs.automatic(None, "Demo", [track]) is None
    assert (
        await songs.automatic(None, "Test Song", [track, ref | dict(duration=115)])
        is None
    )
    monkeypatch.setattr(songs, "lookup", AsyncMock(return_value=[ref]))
    monkeypatch.setattr(songs, "find_open", AsyncMock(return_value=track))
    monkeypatch.setattr(songs, "deliver", AsyncMock())
    m = AsyncMock()
    m.text = "Demo — Test Song"
    await songs.search(m, None, 1)
    assert songs.deliver.await_args.args[-1] == track
    monkeypatch.setattr(songs, "details", AsyncMock(return_value=[track]))
    m.text = "https://archive.org/details/demo"
    await songs.archive_link(m, None, 1)
    assert songs.deliver.await_count == 2
