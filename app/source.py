import asyncio
import ipaddress
import re
import socket
from urllib.parse import unquote, urlsplit

import aiohttp

from .config import api


class Problem(Exception):
    pass


sites = {
    "commons": "commons.wikimedia.org",
    "bandcamp": "bandcamp.com",
    "bilibili": "bilibili.com b23.tv",
    "bluesky": "bsky.app",
    "dailymotion": "dailymotion.com dai.ly",
    "loom": "loom.com",
    "newgrounds": "newgrounds.com",
    "snapchat": "snapchat.com",
    "streamable": "streamable.com",
    "tumblr": "tumblr.com",
    "youtube": "youtube.com youtu.be",
    "vk": "vk.com vk.ru vkvideo.ru",
    "soundcloud": "soundcloud.com",
    "tiktok": "tiktok.com",
    "instagram": "instagram.com",
    "twitch": "twitch.tv",
    "twitter": "twitter.com x.com",
    "rutube": "rutube.ru",
    "reddit": "reddit.com redd.it",
    "vimeo": "vimeo.com",
    "pinterest": "pinterest.com pin.it",
    "facebook": "facebook.com fb.watch",
    "ok": "ok.ru",
}
qualities = (360, 480, 720, 1080, 1440, 2160)


def public(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        host != "168.63.129.16"
        and ip.version == 4
        and ip.is_global
        and not ip.is_multicast
        and not ip.is_reserved
    )


def validate(url):
    try:
        p = urlsplit(url)
        h = p.hostname or ""
        if (
            len(url) > 2048
            or re.search(r"[\s\\\x00-\x1f]", url)
            or p.scheme != "https"
            or p.port not in (443, None)
            or p.username is not None
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", h)
            or h.endswith((".local", ".internal", ".localhost", ".home", ".arpa"))
        ):
            raise ValueError
        return p
    except ValueError:
        raise Problem("Нужна корректная публичная HTTPS-ссылка.")


def platform(url):
    p = validate(url)
    if re.search(
        r"(?i)(?:^|&)(?:access_key|access_token|secret_token|password|signature|x-amz-signature)=",
        unquote(p.query),
    ) or re.search(r"(?i)%2f|%5c|%25", p.path):
        raise Problem("Ссылка с ключом доступа не поддерживается.")
    for name, domains in sites.items():
        if any(
            p.hostname == d or p.hostname.endswith("." + d) for d in domains.split()
        ):
            if (
                name == "bandcamp"
                and not re.fullmatch(r"/track/[A-Za-z0-9_-]+/?", p.path)
                or name == "vk"
                and not re.fullmatch(r"/(?:video|clip)-?\d+_\d+/?", p.path)
                or name == "soundcloud"
                and len(p.path.strip("/").split("/")) > 2
                and not re.fullmatch(r"/[\w-]+/sets/[\w-]+/?", p.path, re.ASCII)
                or name == "rutube"
                and "/private/" in unquote(p.path).lower()
            ):
                raise Problem("Нет разрешённого способа получения этой записи.")
            return name
    if re.search(r"\.(mp4|mov|webm|mkv|mp3|m4a|flac|wav|ogg|opus|aac)$", p.path, re.I):
        return "direct"
    raise Problem(
        "Площадка не поддерживается. Для прямой ссылки нужно расширение медиафайла."
    )


class Resolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
        if not records or not all(public(r[4][0]) for r in records):
            raise Problem("Адрес запрещён.")
        return [
            dict(
                hostname=host,
                host=r[4][0],
                port=port,
                family=socket.AF_INET,
                proto=0,
                flags=socket.AI_NUMERICHOST,
            )
            for r in records
        ]

    async def close(self):
        pass


class FetchFailure(Problem):
    """Technical Cobalt error eligible for an alternative provider."""


class Photos(Problem):
    def __init__(self, urls):
        super().__init__("Фотографии")
        self.urls = urls


def unpack(data):
    status = data.get("status")
    if status in ("redirect", "tunnel"):
        url = data["url"]
        if status != "tunnel" or not url.startswith(api + "/tunnel?"):
            validate(url)
        filename = data.get("filename") or ""
        if re.search(r"\.(?:png|webp|jpe?g)$", filename, re.I):
            raise Photos([url])
        return url, filename
    code = data.get("error", {}).get("code", "")
    if code in {"error.api.fetch.empty", "error.api.fetch.fail"}:
        raise FetchFailure("Cobalt не получил файл от площадки.")
    if "deleted" in code or "not_found" in code:
        raise Problem("Запись удалена или не найдена.")
    if status == "picker":
        items = data.get("picker")
        if (
            not isinstance(items, list)
            or not 1 <= len(items) <= 30
            or not all(
                isinstance(x, dict)
                and x.get("type") == "photo"
                and isinstance(x.get("url"), str)
                for x in items
            )
        ):
            raise Problem("Поддерживаются альбомы до 30 фотографий без видео.")
        for x in items:
            if not x["url"].startswith(api + "/tunnel?"):
                validate(x["url"])
        raise Photos([x["url"] for x in items])
    if "private" in code or "login" in code:
        raise Problem("Запись закрыта.")
    raise Problem(
        "Cobalt не может получить материал. Проверьте доступность и разрешения."
    )


async def resolve(session, url, q=720, audio=False, classic=False):
    site = platform(url)
    if site == "commons":
        from . import commons

        return await commons.resolve(session, url)
    if site == "bandcamp":
        from . import ytdlp

        return await ytdlp.bandcamp_download(url)
    if site == "direct":
        return url, ""
    try:
        return await cobalt(session, url, q, audio, classic)
    except FetchFailure:
        from . import ytdlp

        if site == "soundcloud" and audio:
            return await ytdlp.resolve(url)
        if site in ytdlp.PUBLIC_VIDEO:
            return await ytdlp.public_video(url, site, q)
        raise


async def cobalt(session, url, q, audio, classic):
    body = dict(
        url=url,
        videoQuality=str(q),
        downloadMode="audio" if audio else "auto",
        audioFormat="best",
        alwaysProxy=True,
        filenameStyle="nerdy" if classic else "basic",
        youtubeVideoCodec="vp9" if q > 1080 else "h264",
        localProcessing="disabled",
    )
    for i in range(3):
        try:
            async with session.post(
                api + "/",
                json=body,
                headers={"Accept": "application/json"},
                allow_redirects=False,
                timeout=25,
            ) as r:
                if r.status == 429:
                    raise Problem("Сервер перегружен. Попробуйте позже.")
                if r.status >= 500:
                    raise TimeoutError
                return unpack(await r.json())
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError):
            if i == 2:
                raise FetchFailure("Ошибка соединения с Cobalt.")
            await asyncio.sleep(2**i)
