import json
from unittest.mock import AsyncMock

import pytest

from app import source, ytdlp


async def test_public_video_resolver(monkeypatch):
    info = {
        "extractor_key": "Vimeo",
        "availability": "public",
        "protocol": "https",
        "url": "https://cdn.example.org/video.mp4",
        "title": "Demo",
    }
    invoke = AsyncMock(return_value=(0, json.dumps(info).encode(), b""))
    monkeypatch.setattr(ytdlp, "invoke", invoke)
    link = "https://vimeo.com/123456"
    assert await ytdlp.public_video(link, "vimeo", 720) == (info["url"], "Demo.media")
    for bad in (
        {"has_drm": True},
        {"availability": "private"},
        {"protocol": "m3u8"},
        {"url": "http://localhost/file"},
    ):
        invoke.return_value = (0, json.dumps(info | bad).encode(), b"")
        with pytest.raises(source.Problem):
            await ytdlp.public_video(link, "vimeo", 720)


async def test_fallback_only_for_technical_error(monkeypatch):
    link = "https://vimeo.com/123456"
    fallback = AsyncMock(return_value=("https://cdn.example.org/video.mp4", "Demo"))
    monkeypatch.setattr(ytdlp, "public_video", fallback)
    cobalt = AsyncMock(side_effect=source.FetchFailure("temporary"))
    monkeypatch.setattr(source, "cobalt", cobalt)
    assert await source.resolve(None, link) == fallback.return_value
    fallback.assert_awaited_once()
    cobalt.side_effect = source.Problem("private")
    with pytest.raises(source.Problem, match="private"):
        await source.resolve(None, link)
    fallback.assert_awaited_once()
