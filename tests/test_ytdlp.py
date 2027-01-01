import asyncio
from unittest.mock import AsyncMock

import pytest

from app import source, ytdlp

link = "https://soundcloud.com/artist/track"
sample = dict(
    extractor_key="Soundcloud",
    format_id="download",
    protocol="https",
    title="Demo",
    url="https://cf-media.sndcdn.com/demo.mp3",
)


async def test_fallback(monkeypatch):
    cobalt = AsyncMock(side_effect=source.FetchFailure("error"))
    monkeypatch.setattr(source, "cobalt", cobalt)
    run = AsyncMock(return_value=ytdlp.original(sample))
    monkeypatch.setattr(ytdlp, "run", run)
    assert await source.resolve(None, link + "?utm_source=x", audio=True) == (
        sample["url"],
        "Demo.audio",
    )
    run.assert_awaited_once_with(link)
    with pytest.raises(source.FetchFailure):
        await source.resolve(None, "https://youtu.be/12345678901", audio=True)
    assert run.await_count == 1


@pytest.mark.parametrize(
    "code",
    [
        "error.api.content.paid",
        "error.api.content.region",
        "error.api.content.private",
        "error.api.content.too_long",
    ],
)
async def test_refusal(monkeypatch, code):
    async def refusal(*a):
        source.unpack({"status": "error", "error": {"code": code}})

    monkeypatch.setattr(source, "cobalt", refusal)
    run = AsyncMock()
    monkeypatch.setattr(ytdlp, "run", run)
    with pytest.raises(source.Problem):
        await source.resolve(None, link, audio=True)
    run.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        dict(format_id="hls-aac"),
        dict(has_drm=True),
        dict(url="https://127.0.0.1/a"),
        dict(url="https://sndcdn.com.example.org/test"),
        dict(availability="private"),
        dict(protocol="m3u8_native"),
    ],
)
def test_original_only(data):
    with pytest.raises(source.Problem):
        ytdlp.original(sample | data)


@pytest.mark.parametrize(
    "url",
    [
        link + "/s-123",
        "https://example.com/a/b",
        "https://soundcloud.com/a/../path",
        "https://on.soundcloud.com/a",
    ],
)
def test_track(url):
    with pytest.raises(source.Problem):
        ytdlp.track_url(url)


async def test_process(monkeypatch):
    import json
    from unittest.mock import Mock

    proc = Mock(
        returncode=0,
        communicate=AsyncMock(return_value=(json.dumps(sample).encode(), b"")),
    )
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert await ytdlp.resolve(link) == (sample["url"], "Demo.audio")
    assert (
        "--simulate" in spawn.call_args.args and "--no-playlist" in spawn.call_args.args
    )
    assert "BOT_TOKEN" not in spawn.call_args.kwargs["env"]
    assert "DATABASE_URL" not in spawn.call_args.kwargs["env"]


async def test_real_cli_metadata(monkeypatch, tmp_path):
    import json

    p = tmp_path / "info.json"
    p.write_text(
        json.dumps(
            dict(
                id="42",
                title="Demo",
                extractor="soundcloud",
                extractor_key="Soundcloud",
                webpage_url=link,
                formats=[
                    dict(
                        url=sample["url"],
                        format_id="download",
                        vcodec="none",
                        ext="mp3",
                    )
                ],
            )
        )
    )
    original = asyncio.create_subprocess_exec

    async def offline(*args, **kwargs):
        return await original(*args[:-2], "--load-info-json", str(p), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", offline)
    assert await ytdlp.resolve(link) == (sample["url"], "Demo.audio")


async def test_cancel_stops_ytdlp_group(monkeypatch):
    import signal
    from unittest.mock import Mock

    proc = Mock(returncode=None, pid=123456)
    proc.communicate = AsyncMock(side_effect=[asyncio.CancelledError(), (b"", b"")])
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    kill = Mock()
    monkeypatch.setattr(ytdlp.os, "killpg", kill, raising=False)
    with pytest.raises(asyncio.CancelledError):
        await ytdlp.run(link)
    if ytdlp.os.name == "posix":
        assert spawn.call_args.kwargs["start_new_session"]
        kill.assert_called_once_with(proc.pid, signal.SIGKILL)
    else:
        proc.kill.assert_called_once()
    assert proc.communicate.await_count == 2
