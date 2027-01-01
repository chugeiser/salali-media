import pytest

from app.media import Problem, execute, formats, probe, process


@pytest.fixture
async def sample(tmp_path_factory):
    path = tmp_path_factory.mktemp("sample") / "demo.mp4"
    await execute(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=s=640x480:d=1",
        "-f",
        "lavfi",
        "-i",
        "sine=d=1",
        "-metadata",
        "artist=Test",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        path,
    )
    return path


@pytest.mark.parametrize("fmt", ("video", *formats))
async def test_media(sample, fmt):
    out, info = await process(sample, fmt, 360, 2000000, "Title")
    v, a, *_ = await probe(out)
    assert a and float(info["duration"]) > 0.9
    if fmt == "video":
        assert v["height"] == 360
    if fmt == "orig":
        assert a == "aac"


async def test_cap(sample):
    with pytest.raises(Problem):
        await process(sample, "wav", 720, 1000, "")
