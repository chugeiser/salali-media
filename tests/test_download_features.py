import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_db import setup

from app import catalog, db, media, playlists, queue, source, ui, worker, ytdlp


def test_time():
    assert ui.clip_range("link 1:02:30–1:02:42", "link") == [3750, 3762]
    with pytest.raises(source.Problem):
        ui.clip_range("link 0:80-1:00", "link")
    with pytest.raises(source.Problem):
        ui.clip_range("link 0:10-0:01", "link")


async def test_gallery(tmp_path, monkeypatch):
    items = [dict(type="photo", url="https://example.com/image.jpg")] * 11
    with pytest.raises(source.Photos) as album:
        source.unpack(dict(status="picker", picker=items))
    monkeypatch.setattr(source, "resolve", AsyncMock(side_effect=album.value))

    async def download(session, url, path, *args):
        path.write_bytes(b"\xff\xd8\xff")

    monkeypatch.setattr(media, "download", download)
    files = await worker.prepare_gallery(
        None, "demo", tmp_path, 500, AsyncMock(), {"rx": 0}, 11
    )
    bot = AsyncMock()
    await worker.send_photos(bot, 1, files, {})
    assert len(bot.send_media_group.await_args.args[1]) == 10
    bot.send_photo.assert_awaited_once()


async def test_list(monkeypatch):
    for module in (playlists, catalog):
        monkeypatch.setattr(module, "redis", queue.redis)
    item = dict(id="12345678901", title="demo", ie_key="Youtube")
    lines = [item, item | dict(availability="private")]
    monkeypatch.setattr(
        ytdlp,
        "invoke",
        AsyncMock(
            return_value=(0, b"\n".join(json.dumps(x).encode() for x in lines), b"")
        ),
    )
    _, kb = await playlists.inspect(
        "https://www.youtube.com/playlist?list=PL1234567890", 1
    )
    assert len(kb.inline_keyboard) == 2
    action = kb.inline_keyboard[0][0].callback_data
    _, choice = await playlists.handle(None, None, 1, action)
    assert ":video:" in choice.inline_keyboard[0][0].callback_data
    with pytest.raises(source.Problem):
        await playlists.handle(None, None, 2, action)


@pytest.mark.parametrize("fmt", ["video", "mp3192"])
async def test_input(monkeypatch, tmp_path, fmt):
    for module in (catalog, worker):
        monkeypatch.setattr(module, "redis", queue.redis)
    monkeypatch.setattr(worker, "root", tmp_path)
    sample = tmp_path / "test.mp4"
    await media.execute(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=s=320x240:d=5",
        "-f",
        "lavfi",
        "-i",
        "sine=d=5",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        sample,
    )
    m = AsyncMock()
    m.document = None
    m.caption = "0:01-0:03"
    file = SimpleNamespace(
        file_unique_id="sample", file_id="secret", file_size=sample.stat().st_size
    )
    await catalog.telegram_file(m, SimpleNamespace(id=1), file)
    first = (
        m.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    )
    token = first.split(":")[1]
    bot = AsyncMock()

    async def download(id, destination, timeout):
        destination.write_bytes(sample.read_bytes())

    bot.download.side_effect = download
    outputs = []

    async def send(bot, uid, kind, file, info):
        outputs.append((kind, float(info["duration"])))
        return "fake"

    monkeypatch.setattr(worker, "send", send)
    await catalog.enqueue(
        bot, SimpleNamespace(message_id=7), 1, token, fmt, 360 if fmt == "video" else 0
    )
    id = await queue.pop()
    async with db.tx() as sql:
        j = await sql.get(db.Job, id)
    await worker.work(bot, None, j)
    assert outputs and abs(outputs[0][1] - 2) < 0.2
    assert outputs[0][0] == ("audio" if fmt != "video" else "video")
    assert await queue.redis.exists(
        "clip:1:3:" + queue.key("telegram", "tgfile:1:sample", fmt, j.q)
    )


async def test_public_info(monkeypatch):
    from app import songs

    track = songs.public_track(
        "https://open.spotify.com/intl-en/track/" + "a" * 22 + "?si=demo"
    )
    assert track == ("Spotify", "a" * 22)
    assert not songs.public_track(
        "https://open.spotify.com.example.com/track/" + "a" * 22
    )
    assert songs.public_track("https://www.deezer.com/en/track/12") == ("Deezer", "12")
    monkeypatch.setattr(songs, "get", AsyncMock(return_value={"title": "Test"}))
    assert (await songs.track_info(None, track))["title"] == "Test"
