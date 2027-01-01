"""Public Yandex Music links and user-supplied track lists. No account data."""

import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import preferences, songs, ui
from .config import redis
from .source import Problem

BASE = "https://music.yandex.ru"
LIMIT = 50
PAGE = 6


def parse(text):
    if not re.search(r"https://music\.yandex\.(?:ru|com|by|kz|uz)/", text, re.I):
        return None
    url = ui.extract(text)
    p = urlsplit(url)
    if not re.fullmatch(r"music\.yandex\.(ru|com|by|kz|uz)", p.netloc, re.I):
        return None
    path = p.path.rstrip("/")
    if m := re.fullmatch(r"(?:/album/[0-9]{1,14})?/track/([0-9]{1,14})", path):
        kind, endpoint = "track", "tracks/" + m[1]
    elif m := re.fullmatch(r"/album/([0-9]{1,14})", path):
        kind, endpoint = "album", "albums/" + m[1] + "/with-tracks"
    elif re.fullmatch(
        r"/users/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,80}/playlists/[0-9]{1,14}", path
    ):
        kind, endpoint = "playlist", path[1:]
    elif re.fullmatch(r"/playlists/[a-zA-Z0-9_-]{1,80}", path):
        kind, endpoint = "playlist", None
    else:
        raise Problem("Пришли ссылку на трек, альбом или плейлист Яндекс Музыки.")
    return kind, endpoint, BASE + path, text.replace(url, "").strip()


def lines(text):
    result = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:\d+[.)]\s+|[•-]\s+)", "", line).strip()
        if not line:
            continue
        if len(line) > 120 or "://" in line or not re.fullmatch(r".+\s[-–—]\s.+", line):
            return []
        result.append(line)
    return result


def unpack(kind, payload):
    result = payload.get("result")
    if kind == "track":
        items = result
    elif kind == "album":
        items = [t for volume in result.get("volumes", []) for t in volume]
    else:
        items = [
            x.get("track") for x in result.get("tracks", []) if isinstance(x, dict)
        ]
    tracks = []
    for x in items or []:
        if not isinstance(x, dict) or not re.fullmatch(
            r"[0-9]{1,14}", str(x.get("id", ""))
        ):
            continue
        artist = ", ".join(
            a["name"]
            for a in x.get("artists", [])
            if isinstance(a, dict) and isinstance(a.get("name"), str)
        )
        title = x.get("title")
        if not isinstance(title, str) or not title or not artist:
            continue
        if x.get("version"):
            title += f" ({x['version']})"
        cover = x.get("coverUri") or ""
        if not isinstance(cover, str) or not re.fullmatch(
            r"avatars\.yandex\.net/[a-zA-Z0-9_./-]+/%%", cover
        ):
            cover = ""
        tracks.append(
            dict(
                site="Яндекс Музыка",
                title=(artist + " — " + title)[:150],
                artist=artist,
                song=title,
                url=BASE + "/track/" + str(x["id"]),
                cover="https://" + cover.replace("%%", "400x400") if cover else "",
                duration=int(x.get("durationMs") or 0) // 1000,
            )
        )
        if len(tracks) >= LIMIT:
            break
    return tracks


async def metadata(http, kind, endpoint):
    if not endpoint or await redis.exists("ym:unavailable"):
        return []
    try:
        async with http.get(
            "https://api.music.yandex.net/" + endpoint,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=6),
        ) as r:
            if r.status in (451, 429):
                await redis.set(
                    "ym:unavailable", 1, ex=3600 if r.status == 451 else 120
                )
            if r.status != 200:
                return []
            body = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > 2097152:
                    return []
            return unpack(kind, json.loads(body))
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
    ):
        return []


def menu(uid, token, data, page):
    en = preferences.options(uid)["lang"] == "en"
    hits = data["items"]
    pages = (len(hits) + PAGE - 1) // PAGE
    if not 0 <= page < pages:
        raise Problem("Страница недоступна.")
    start = page * PAGE
    rows = []
    for i, x in enumerate(hits[start : start + PAGE], start):
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{i + 1}. " + x["title"][:74],
                    callback_data=f"ym:{token}:pick:{i}",
                )
            ]
        )
    nav = []
    for n, label in [(page - 1, "‹"), (page + 1, "›")]:
        if 0 <= n < pages:
            nav.append(
                InlineKeyboardButton(text=label, callback_data=f"ym:{token}:page:{n}")
            )
    if nav:
        rows.append(nav)
    if data["url"]:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Yandex Music ↗" if en else "Яндекс Музыка ↗", url=data["url"]
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="← Menu" if en else "← Меню", callback_data="home")]
    )
    heading = "Choose a track" if en else "Выбери трек"
    return f"🎧 {heading} · {len(hits)} · {page + 1}/{pages}", InlineKeyboardMarkup(
        inline_keyboard=rows
    )


async def start(m, http, uid, link, queries):
    en = preferences.options(uid)["lang"] == "en"
    url = ""
    tracks = []
    if link:
        kind, endpoint, url, extra = link
        tracks = await metadata(http, kind, endpoint)
        queries = lines(extra)
        if not tracks and not queries:
            text = (
                "No public track data. Send Artist — Title, one song per line."
                if en
                else "Яндекс не вернул данные по ссылке. Пришли «Исполнитель — название», можно списком до 50 строк."
            )
            return await m.answer(
                text,
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Яндекс Музыка ↗", url=url)],
                        ui.keyboard(
                            ("← Menu" if en else "← Меню", "home")
                        ).inline_keyboard[0],
                    ]
                ),
            )
    if len(queries) > LIMIT:
        raise Problem("Пришли до 50 треков за раз.")
    items = tracks or [dict(title=x) for x in queries]
    token = uuid4().hex[:16]
    data = dict(items=items, url=url)
    await redis.set(f"ym:{uid}:{token}", json.dumps(data, ensure_ascii=False), ex=900)
    if tracks and len(tracks) == 1:
        return await display(m, uid, tracks)
    text, kb = menu(uid, token, data, 0)
    await m.answer(text, reply_markup=kb)


async def display(m, uid, tracks):
    token = uuid4().hex[:16]
    await redis.set(f"songs:{uid}:{token}", json.dumps(tracks), ex=900)
    msg = await m.answer("Проверка ссылки…")
    await songs.show(msg, uid, token, tracks, 0)


async def handle(call, http, uid):
    _, token, op, n = call.data.split(":")
    data = json.loads(await redis.get(f"ym:{uid}:{token}") or "null")
    if not data:
        raise Problem("Результаты устарели. Пришли название ещё раз.")
    i = int(n)
    if op == "page":
        return menu(uid, token, data, i)
    if op != "pick" or not 0 <= i < len(data["items"]):
        raise Problem("Страница недоступна.")
    item = data["items"][i]
    if item.get("site"):
        await display(call.message, uid, [item])
    else:
        if not await redis.set(f"check:{uid}", 1, nx=True, ex=180):
            raise Problem("Проверка уже выполняется.")
        try:
            await songs.search(call.message, http, uid, query=item["title"], auto=False)
        finally:
            await redis.delete(f"check:{uid}")
