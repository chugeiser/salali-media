from unittest.mock import AsyncMock

import pytest

from app import source, ytdlp


def test_artist_enabled_file_only():
    info = {
        "extractor_key": "Bandcamp",
        "title": "Artist — Song",
        "formats": [
            {"format_id": "mp3-128", "url": "https://t4.bcbits.com/stream/preview.mp3"},
            {
                "format_id": "flac",
                "format_note": "FLAC",
                "filesize": 4096,
                "url": "https://popplers5.bandcamp.com/download/track?file=demo",
            },
        ],
    }
    assert ytdlp.bandcamp_file(info) == (
        "https://popplers5.bandcamp.com/download/track?file=demo",
        "Artist — Song.audio",
    )
    for changed in (
        {"formats": info["formats"][:1]},
        {"availability": "private"},
        {"has_drm": True},
    ):
        with pytest.raises(source.Problem):
            ytdlp.bandcamp_file(info | changed)


async def test_resolver(monkeypatch):
    link = "https://artist.bandcamp.com/track/own-song"
    invoke = AsyncMock(
        return_value=(0, b'{"extractor_key":"Bandcamp","formats":[]}', b"")
    )
    monkeypatch.setattr(ytdlp, "invoke", invoke)
    with pytest.raises(source.Problem, match="Автор не открыл"):
        await source.resolve(None, link, audio=True)
    with pytest.raises(source.Problem):
        await ytdlp.bandcamp_download("https://bandcamp.com/track/own-song")
