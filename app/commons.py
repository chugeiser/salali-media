"""Resolve public-domain audio from a Wikimedia Commons file page."""

import re
from urllib.parse import unquote

import aiohttp

from .source import Problem, validate


def title_from_link(link):
    parsed = validate(link)
    if parsed.hostname != "commons.wikimedia.org":
        raise Problem("Пришли ссылку на аудиофайл Wikimedia Commons.")
    name = unquote(parsed.path.removeprefix("/wiki/"))
    if (
        not name.startswith("File:")
        or len(name) > 160
        or "/" in name
        or "\\" in name
        or not re.search(r"\.(?:ogg|oga|mp3|wav|flac)$", name, re.I)
    ):
        raise Problem("Пришли ссылку на отдельный аудиофайл Wikimedia Commons.")
    return name


def original(payload, requested):
    pages = payload.get("query", {}).get("pages", {})
    if len(pages) != 1:
        raise Problem("Аудиофайл Commons не найден.")
    page = next(iter(pages.values()))
    if page.get("title") != requested.replace("_", " ") or "missing" in page:
        raise Problem("Аудиофайл Commons не найден.")
    info = (page.get("imageinfo") or [{}])[0]
    license_name = (
        info.get("extmetadata", {}).get("LicenseShortName", {}).get("value", "")
    )
    if license_name not in ("CC0", "Public domain"):
        raise Problem("Для этого аудио не подтверждена лицензия CC0 или Public Domain.")
    url = info.get("url") or ""
    parsed = validate(url)
    if parsed.hostname != "upload.wikimedia.org" or not re.search(
        r"\.(?:ogg|oga|mp3|wav|flac)$", parsed.path, re.I
    ):
        raise Problem("Commons не вернул прямую ссылку на аудио.")
    if info.get("size", 0) <= 0 or info.get("size", 0) > 2 * 1024**3:
        raise Problem("Размер аудиофайла недоступен.")
    return url, requested.removeprefix("File:")


async def resolve(session, link):
    name = title_from_link(link)
    try:
        async with session.get(
            "https://commons.wikimedia.org/w/api.php",
            headers={"User-Agent": "SalaliMediaBot/1.0 (metadata lookup)"},
            params={
                "action": "query",
                "titles": name,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "format": "json",
            },
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status != 200:
                raise Problem("Commons временно не отвечает.")
            return original(await response.json(content_type=None), name)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise Problem("Commons временно не отвечает.") from None
