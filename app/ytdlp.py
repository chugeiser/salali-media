"""Isolated yt-dlp CLI for public metadata and media selection."""

import asyncio
import json
import os
import re
import signal
import sys
from contextlib import suppress

from .source import Problem, validate

slots = asyncio.Semaphore(1)
unavailable = "SoundCloud не предоставил файл для скачивания. Трек может быть доступен только для прослушивания."


def track_url(url):
    p = validate(url)
    if p.hostname not in (
        "soundcloud.com",
        "www.soundcloud.com",
        "m.soundcloud.com",
    ) or not re.fullmatch(r"/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/?", p.path):
        raise Problem(
            "Пришлите полную ссылку SoundCloud вида soundcloud.com/исполнитель/трек."
        )
    return "https://soundcloud.com" + p.path.rstrip("/")


def original(info):
    if (
        info.get("extractor_key") != "Soundcloud"
        or info.get("format_id") != "download"
        or info.get("has_drm")
        or info.get("availability") not in (None, "public")
        or info.get("_type", "video") != "video"
        or info.get("protocol") != "https"
    ):
        raise Problem(unavailable)
    url = info.get("url") or ""
    host = validate(url).hostname
    if not host.endswith((".sndcdn.com", ".soundcloud.com")):
        raise Problem("SoundCloud вернул неизвестный адрес файла.")
    title = " ".join(str(info.get("title") or "SoundCloud").split())[:140]
    return url, title + ".audio"


async def invoke(url, extractor, options, template):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "HOME", "SSL_CERT_FILE"}
    }
    env["PYTHONUTF8"] = "1"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yt_dlp",
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-cache-dir",
        "--no-playlist",
        "--use-extractors",
        extractor,
        "--simulate",
        "--no-warnings",
        "--socket-timeout",
        "8",
        "--retries",
        "1",
        "--extractor-retries",
        "1",
        *options,
        "--print",
        template,
        "--",
        url,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        start_new_session=os.name == "posix",
    )
    try:
        async with asyncio.timeout(35):
            out, err = await proc.communicate()
    except TimeoutError:
        raise Problem("Площадка не ответила вовремя. Повторите позже.") from None
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            await proc.communicate()
    return proc.returncode, out, err


async def run(url):
    code, out, err = await invoke(
        url,
        "^soundcloud$",
        ["--extractor-args", "soundcloud:formats=download", "-f", "download"],
        "%(.{extractor_key,format_id,has_drm,availability,_type,protocol,url,title})j",
    )
    if code:
        if b"429" in err:
            raise Problem("SoundCloud временно ограничил запросы.")
        if b"404" in err:
            raise Problem("Трек SoundCloud не найден.")
        if b"format" in err.lower() or b"login" in err.lower():
            raise Problem(unavailable)
        raise Problem(
            "Не удалось проверить трек через Cobalt и yt-dlp. Попробуйте позже."
        )
    try:
        info = json.loads(out)
    except ValueError:
        raise Problem(unavailable) from None
    if not isinstance(info, dict):
        raise Problem(unavailable)
    return original(info)


async def resolve(url):
    clean = track_url(url)
    async with slots:
        return await run(clean)


def bandcamp_file(info):
    """Select an artist-enabled free download, excluding preview streams."""
    if (
        not isinstance(info, dict)
        or info.get("extractor_key") != "Bandcamp"
        or info.get("availability") not in (None, "public")
        or info.get("has_drm")
        or info.get("is_live")
        or info.get("age_limit") not in (None, 0)
    ):
        raise Problem("Bandcamp не предоставил файл для скачивания.")
    options = []
    for item in info.get("formats") or []:
        if not isinstance(item, dict) or not item.get("format_note"):
            continue
        url = item.get("url") or ""
        try:
            parsed = validate(url)
        except Problem:
            continue
        if (
            not parsed.hostname.endswith(".bandcamp.com")
            or not parsed.path.startswith("/download/")
            or item.get("has_drm")
            or item.get("protocol", "https") != "https"
        ):
            continue
        options.append(item)
    if not options:
        raise Problem("Автор не открыл бесплатное скачивание этого трека на Bandcamp.")
    order = {"mp3-320": 4, "mp3-v0": 3, "flac": 2, "wav": 1}
    chosen = max(
        options,
        key=lambda x: (order.get(x.get("format_id"), 0), x.get("filesize") or 0),
    )
    title = " ".join(str(info.get("title") or "Bandcamp").split())[:140]
    return chosen["url"], title + ".audio"


async def bandcamp_download(link):
    parsed = validate(link)
    if (
        not parsed.hostname.endswith(".bandcamp.com")
        or parsed.hostname == "www.bandcamp.com"
        or not re.fullmatch(r"/track/[A-Za-z0-9_-]+/?", parsed.path)
    ):
        raise Problem("Пришли ссылку на отдельный трек Bandcamp.")
    clean = "https://" + parsed.hostname + parsed.path.rstrip("/")
    async with slots:
        code, out, _ = await invoke(
            clean,
            "^bandcamp$",
            [],
            "%(.{extractor_key,availability,has_drm,is_live,age_limit,formats,title})j",
        )
    if code or not out.strip():
        raise Problem("Не удалось проверить загрузку Bandcamp.")
    try:
        return bandcamp_file(json.loads(out))
    except ValueError:
        raise Problem("Bandcamp вернул неполные данные.") from None


PUBLIC_VIDEO = {
    "vimeo": "Vimeo",
    "dailymotion": "Dailymotion",
    "tiktok": "TikTok",
    "twitter": "Twitter",
    "reddit": "Reddit",
}


async def public_video(link, site, q):
    """Resolve one ordinary HTTPS video after a technical Cobalt failure."""
    extractor = PUBLIC_VIDEO.get(site)
    if not extractor:
        raise Problem("Резервный загрузчик не поддерживает площадку.")
    validate(link)
    async with slots:
        code, out, _ = await invoke(
            link,
            "^" + extractor.lower() + "$",
            ["-f", f"best[protocol=https][height<={q}]/best[protocol=https]"],
            "%(.{extractor_key,availability,age_limit,has_drm,is_live,protocol,url,title})j",
        )
    if code or not out.strip():
        raise Problem("Площадка не предоставила доступный файл.")
    try:
        info = json.loads(out)
    except ValueError:
        raise Problem("Площадка вернула неполные данные.") from None
    if (
        not isinstance(info, dict)
        or info.get("extractor_key", "").lower() != extractor.lower()
        or info.get("availability") not in (None, "public")
        or info.get("age_limit") not in (None, 0)
        or info.get("has_drm")
        or info.get("is_live")
        or info.get("protocol") != "https"
    ):
        raise Problem("Площадка не предоставила доступный файл.")
    media_url = info.get("url") or ""
    validate(media_url)
    return media_url, " ".join(str(info.get("title") or site).split())[:140] + ".media"
