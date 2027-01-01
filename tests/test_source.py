import pytest

from app.config import admin, admins
from app.source import Problem, platform, public, sites, unpack


@pytest.mark.parametrize("name", sites)
def test_sites(name):
    url = (
        "https://artist.bandcamp.com/track/own-song"
        if name == "bandcamp"
        else "https://" + sites[name].split()[0] + "/video-1_2"
    )
    assert platform(url) == name


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc",
        "https://127.0.0.1/a.mp4",
        "https://user@site.org/a.mp4",
        "https://vk.com/music",
        "https://youtube.com.evil.org/watch",
        "https://[::1]/a.mp4",
    ],
)
def test_bad(url):
    with pytest.raises(Problem):
        platform(url)


def test_ssrf():
    assert public("8.8.8.8")
    assert not any(
        map(public, ["10.1.1.1", "169.254.169.254", "127.0.0.1", "224.0.0.1", "::1"])
    )
    with pytest.raises(Problem):
        unpack({"status": "redirect", "url": "http://localhost"})


def test_admin():
    assert not admin(-1)
    assert all(admin(x) for x in admins)


def test_error():
    with pytest.raises(Problem, match="удалена"):
        unpack({"error": {"code": "deleted"}})
