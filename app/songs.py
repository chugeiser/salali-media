import asyncio
import json
import re
from contextlib import suppress
from urllib.parse import quote, urlsplit
from uuid import uuid4

import aiohttp
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from . import cache as adaptive
from . import catalog, db, preferences, source, ytdlp
from .config import redis
from .source import Problem

PAGE = 6
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
slots = asyncio.Semaphore(2)


async def get(http, url, params=None):
    async with http.get(
        url,
        params=params,
        timeout=aiohttp.ClientTimeout(total=6),
        allow_redirects=False,
    ) as r:
        if r.status != 200:
            return {}
        raw = bytearray()
        async for part in r.content.iter_chunked(65536):
            raw.extend(part)
            if len(raw) > 2**21:
                return {}
        return json.loads(raw)


def record(site, title, url, cover="", duration=0, **extra):
    if not isinstance(title, str) or not title.strip():
        raise ValueError
    host = source.validate(url).hostname
    if host not in (
        "music.apple.com",
        "open.spotify.com",
        "www.deezer.com",
        "deezer.com",
        "soundcloud.com",
        "www.youtube.com",
        "archive.org",
    ):
        raise ValueError
    if (
        not cover
        or not cover.startswith("https://")
        or not (urlsplit(cover).hostname or "").endswith(
            (
                ".mzstatic.com",
                ".scdn.co",
                ".dzcdn.net",
                ".sndcdn.com",
                ".ytimg.com",
                ".archive.org",
                "archive.org",
            )
        )
    ):
        cover = ""
    return dict(
        site=site,
        title=" ".join(title.split())[:150],
        url=url,
        cover=cover,
        duration=int(duration or 0),
        **extra,
    )


def public_track(text):
    if not re.search(r"https://(?:open\.spotify\.com|(?:www\.)?deezer\.com)/", text):
        return None
    from .ui import extract

    url = extract(text)
    p = source.validate(url)
    if p.hostname == "open.spotify.com":
        m = re.fullmatch(r"/(?:intl-[a-z]{2}/)?track/([A-Za-z0-9]{22})/?", p.path)
        if m:
            return "Spotify", m[1]
    if p.hostname in ("www.deezer.com", "deezer.com"):
        m = re.fullmatch(r"/(?:[a-z]{2}/)?track/(\d{1,15})/?", p.path)
        if m:
            return "Deezer", m[1]
    return None


async def track_info(http, link):
    site, code = link
    try:
        if site == "Spotify":
            url = "https://open.spotify.com/track/" + code
            info = await get(http, "https://open.spotify.com/oembed", {"url": url})
            return record(site, info["title"], url, info.get("thumbnail_url"))
        info = await get(http, "https://api.deezer.com/track/" + code)
        return record(
            site,
            info["artist"]["name"] + " — " + info["title"],
            "https://www.deezer.com/track/" + code,
            info["album"].get("cover_big"),
            info["duration"],
            artist=info["artist"]["name"],
            song=info["title"],
        )
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        raise Problem("Не удалось получить карточку трека. Пришли название.") from None


async def apple(http, q):
    data = await get(
        http,
        "https://itunes.apple.com/search",
        dict(term=q, entity="song", country="us", limit=12),
    )
    for x in data.get("results", []):
        with suppress(KeyError, ValueError, Problem, TypeError):
            yield record(
                "Apple Music",
                x["artistName"] + " — " + x["trackName"],
                x["trackViewUrl"],
                (x.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
                x.get("trackTimeMillis", 0) / 1000,
                artist=x["artistName"],
                song=x["trackName"],
            )


async def deezer(http, q):
    data = await get(http, "https://api.deezer.com/search", dict(q=q, limit=12))
    for x in data.get("data", []):
        with suppress(KeyError, ValueError, Problem, TypeError):
            yield record(
                "Deezer",
                x["artist"]["name"] + " — " + x["title"],
                "https://www.deezer.com/track/" + str(int(x["id"])),
                x["album"].get("cover_big"),
                x.get("duration"),
                artist=x["artist"]["name"],
                song=x["title"],
            )


async def flat(q, sc):
    prefix = "scsearch" if sc else "ytsearch"
    ie = "soundcloud" if sc else "youtube"
    args = [] if sc else ["--js-runtimes", "node"]
    async with slots:
        _, out, _ = await ytdlp.invoke(
            prefix + "8:" + q,
            f"^{ie}:search$,^{ie}$",
            args + ["--flat-playlist"],
            "%(.{id,webpage_url,title,thumbnails,duration,uploader,channel})j",
        )
    for line in out.splitlines():
        with suppress(ValueError, Problem, KeyError, TypeError):
            x = json.loads(line)
            if sc:
                url = ytdlp.track_url(x["webpage_url"])
                cover = next(
                    (
                        t["url"]
                        for t in x.get("thumbnails", [])
                        if t.get("id") in ("t500x500", "crop")
                    ),
                    "",
                )
                yield record(
                    "SoundCloud",
                    x["title"],
                    url,
                    cover,
                    x.get("duration"),
                    artist=x.get("uploader") or "",
                )
            elif re.fullmatch(r"[a-zA-Z0-9_-]{11}", x["id"]):
                yield record(
                    "YouTube",
                    x["title"],
                    "https://www.youtube.com/watch?v=" + x["id"],
                    "https://i.ytimg.com/vi/" + x["id"] + "/hqdefault.jpg",
                    x.get("duration"),
                    artist=(x.get("channel") or x.get("uploader") or "").removesuffix(
                        " - Topic"
                    ),
                )


def seconds(value):
    parts = str(value).split(":")
    if len(parts) > 3 or any(
        not re.fullmatch(r"\d{1,7}(?:\.\d+)?", part) for part in parts
    ):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + float(part)
    return int(total)


def identity(t):
    artist = t.get("artist")
    title = t.get("song") or t["title"]
    if not t.get("song"):
        pieces = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
        if len(pieces) == 2:
            artist, title = pieces

    def clean(s):
        return " ".join(re.findall(r"\w+", s.casefold())) if isinstance(s, str) else ""

    return clean(artist), clean(title)


def same_recording(t, item):
    return (
        item["site"] == "Internet Archive · CC0"
        and item.get("file")
        and all(identity(t))
        and identity(t) == identity(item)
        and min(t["duration"], item["duration"]) > 0
        and abs(t["duration"] - item["duration"]) <= 2
    )


async def find_open(http, t):
    artist, title = identity(t)
    if not artist or not title or not t["duration"] or t.get("file"):
        raise Problem("Недостаточно данных для сверки трека.")
    try:
        async with asyncio.timeout(12):
            matches = [
                item
                async for item in archive(http, title, artist)
                if same_recording(t, item)
            ]
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ):
        raise Problem("Не удалось проверить доступность файла.") from None
    if len(matches) != 1:
        raise Problem(
            "Однозначного совпадения в каталоге CC0 нет. Проверь другие результаты."
        )
    return matches[0]


def original(doc, identifier):
    md = doc.get("metadata", {})
    if (
        not re.fullmatch("[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", identifier)
        or md.get("identifier") != identifier
        or md.get("mediatype") != "audio"
        or md.get("licenseurl") != CC0
        or md.get("access-restricted-item")
        or doc.get("is_dark")
    ):
        return []
    result = []
    for f in doc.get("files", []):
        name = f.get("name", "")
        if (
            f.get("source") != "original"
            or f.get("private")
            or not re.fullmatch(r"[^/\\]{1,180}\.(?:mp3|m4a|flac|ogg|wav)", name, re.I)
        ):
            continue
        size = int(f.get("size") or 0)
        if size <= 0:
            continue
        link = "https://archive.org/download/" + identifier + "/" + quote(name, safe="")
        if source.platform(link) != "direct":
            continue
        result.append(
            record(
                "Internet Archive · CC0",
                f.get("title") or name.rsplit(".", 1)[0],
                "https://archive.org/details/" + identifier,
                "https://archive.org/services/img/" + identifier,
                duration=seconds(f.get("length")),
                artist=f.get("artist") or f.get("creator") or md.get("creator") or "",
                file=link,
                size=size,
                identifier=identifier,
            )
        )
    return result


async def details(http, identifier):
    if not re.fullmatch("[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", identifier):
        return []
    return original(
        await get(http, "https://archive.org/metadata/" + identifier), identifier
    )


async def archive(http, q, artist=None):
    term = " ".join(re.findall(r"[\w]+", q))
    if not term:
        return
    condition = f'(title:"{term}" OR creator:"{term}")'
    if artist:
        condition = f'(title:"{term}" OR creator:"{artist}")'
    data = await get(
        http,
        "https://archive.org/advancedsearch.php",
        {
            "q": f'mediatype:audio AND licenseurl:"{CC0}" AND {condition}',
            "fl[]": "identifier",
            "rows": 3,
            "output": "json",
        },
    )
    batches = await asyncio.gather(
        *(
            details(http, d["identifier"])
            for d in data.get("response", {}).get("docs", [])[:3]
        ),
        return_exceptions=True,
    )
    for batch in batches:
        if isinstance(batch, list):
            for item in batch:
                yield item


async def lookup(http, query):
    key = adaptive.search_key(query)
    saved = await redis.get(key)
    if saved is not None:
        return json.loads(saved)
    results = await fetch_results(http, query)
    if results:
        await adaptive.put(redis, key, json.dumps(results), 1800)
    return results


async def fetch_results(http, query):
    async def collect(provider):
        items = []
        try:
            async with asyncio.timeout(9):
                async for t in provider:
                    items.append(t)
        except (
            Problem,
            TimeoutError,
            aiohttp.ClientError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            pass
        return items

    groups = await asyncio.gather(
        *(
            collect(x)
            for x in (
                archive(http, query),
                flat(query, True),
                flat(query, False),
                deezer(http, query),
                apple(http, query),
            )
        )
    )
    unique = {}
    for group in groups:
        for item in group:
            unique.setdefault(item.get("file") or (item["site"], item["url"]), item)
    return list(unique.values())


def page(token, tracks, pos):
    pages = (len(tracks) + PAGE - 1) // PAGE
    if not 0 <= pos < pages:
        raise Problem("Страница недоступна.")

    def nav(text, i):
        return InlineKeyboardButton(text=text, callback_data=f"songs:{token}:{i}")

    rows = [
        [InlineKeyboardButton(text=name[:90], url=url)]
        for name, url in tracks[pos * PAGE : (pos + 1) * PAGE]
    ]
    arrows = []
    if pos:
        arrows.append(nav("← Назад", pos - 1))
    if pos + 1 < pages:
        arrows.append(nav("Больше треков →", pos + 1))
    if arrows:
        rows.append(arrows)
    rows.append([InlineKeyboardButton(text="← Меню", callback_data="home")])
    return (
        f"🎵 Найдено треков · {len(tracks)}  |  {pos + 1}/{pages}\nВыбери трек, чтобы открыть его в Apple Music.",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )


async def automatic(http, query, tracks):
    needle = " ".join(re.findall(r"\w+", query.casefold()))
    if not needle:
        return None
    opened = []
    refs = []
    for track in tracks:
        artist, title = identity(track)
        if not title or needle not in (
            title,
            (artist + " " + title).strip(),
            (title + " " + artist).strip(),
        ):
            continue
        if track.get("file") and track["site"] == "Internet Archive · CC0":
            opened.append(track)
        elif artist and track["duration"]:
            refs.append(track)
    if len(opened) > 1:
        return None
    if refs:
        if (
            len({identity(r) for r in refs}) != 1
            or max(r["duration"] for r in refs) - min(r["duration"] for r in refs) > 2
        ):
            return None
        if not opened:
            with suppress(Problem):
                opened.append(await find_open(http, refs[0]))
        if not opened or not all(same_recording(r, opened[0]) for r in refs):
            return None
    return opened[0] if opened else None


async def archive_link(m, http, uid):
    identifier = urlsplit(m.text.strip()).path.split("/")[2]
    msg = await m.answer("Проверка ссылки…")
    try:
        tracks = await details(http, identifier)
        if not tracks:
            raise Problem("Нет доступных оригиналов CC0.")
        if len(tracks) == 1:
            return await deliver(m.bot, msg, http, uid, tracks[0])
        token = uuid4().hex[:16]
        await redis.set(f"songs:{uid}:{token}", json.dumps(tracks[:50]), ex=900)
        await show(msg, uid, token, tracks[:50], 0)
    except Problem as exc:
        await msg.edit_text(str(exc))
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        await msg.edit_text("Не удалось проверить доступность файла.")


async def search(m, http, uid, *, query=None, auto=True):
    query = " ".join((query or m.text).split())
    if not 2 <= len(query) <= 120:
        raise Problem("Введи название песни или исполнителя от 2 до 120 символов.")
    msg = await m.answer("🔎 Ищу по каталогам…")
    try:
        tracks = await lookup(http, query)
        if not tracks:
            raise Problem(
                "Совпадений нет. Попробуй добавить исполнителя или убрать лишние слова."
            )
        if isinstance(tracks[0], dict):
            selected = await automatic(http, query, tracks) if auto else None
            if selected:
                return await deliver(m.bot, msg, http, uid, selected)
            tracks = tracks[:60]
        token = uuid4().hex[:16]
        await redis.set(f"songs:{uid}:{token}", json.dumps(tracks), ex=900)
        if isinstance(tracks[0], dict):
            return await show(msg, uid, token, tracks, 0)
        text, kb = page(token, tracks, 0)
        await msg.edit_text(text, reply_markup=kb)
    except Problem as exc:
        await msg.edit_text(str(exc))


async def more(uid, data):
    _, token, pos = data.split(":")
    raw = await redis.get(f"songs:{uid}:{token}")
    if not raw:
        raise Problem("Результаты устарели. Пришли название ещё раз.")
    return page(token, json.loads(raw), int(pos))


def card(uid, token, tracks, i):
    en = preferences.options(uid)["lang"] == "en"
    t = tracks[i]
    site = t["site"]
    duration = t["duration"]
    label = f"   ·   {duration // 60}:{duration % 60:02}" if duration else ""
    if t.get("size"):
        label += f"   ·   {t['size'] / db.MB:.1f} MiB"
    caption = f"{site}{label}\n{t['title']}\n\n{i + 1} / {len(tracks)}"

    def button(text, n, op="browse"):
        return InlineKeyboardButton(text=text, callback_data=f"{op}:{token}:{n}")

    rows = []
    if t.get("file"):
        rows.append([button("↓ Download" if en else "↓ Скачать", i, "take")])
    elif duration and all(identity(t)):
        rows.append(
            [
                button(
                    "↓ Find a CC0 download" if en else "↓ Найти и скачать CC0",
                    i,
                    "match",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=("Open · " if en else "Открыть · ") + site, url=t["url"]
            )
        ]
    )
    if site != "Яндекс Музыка":
        rows.append(
            [
                InlineKeyboardButton(
                    text="Yandex Music · Search" if en else "Поиск · Яндекс Музыка",
                    url="https://music.yandex.ru/search?text="
                    + quote(t["title"][:100], safe=""),
                )
            ]
        )
    if len(tracks) > 1:
        rows.append(
            [
                button("‹ " + ("Back" if en else "Назад"), (i - 1) % len(tracks)),
                button(("Next" if en else "Далее") + " ›", (i + 1) % len(tracks)),
            ]
        )
    first = {}
    for n, r in enumerate(tracks):
        first.setdefault(r["site"], n)
    tabs = [
        button("↓ CC0" if "CC0" in k else k, n) for k, n in first.items() if k != site
    ]
    rows.extend(tabs[k : k + 2] for k in range(0, len(tabs), 2))
    rows.append(
        [InlineKeyboardButton(text="← Menu" if en else "← Меню", callback_data="home")]
    )
    return caption, InlineKeyboardMarkup(inline_keyboard=rows)


async def show(m, uid, token, tracks, i):
    text, kb = card(uid, token, tracks, i)
    cover = tracks[i]["cover"]
    if cover:
        try:
            if m.photo:
                await m.edit_media(
                    InputMediaPhoto(media=cover, caption=text), reply_markup=kb
                )
            else:
                await m.answer_photo(cover, caption=text, reply_markup=kb)
                with suppress(TelegramBadRequest):
                    await m.delete()
            return
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                return
    if m.photo:
        await m.answer(text, reply_markup=kb)
        with suppress(TelegramBadRequest):
            await m.delete()
    else:
        await m.edit_text(text, reply_markup=kb)


async def handle(call, http, uid):
    op, token, num = call.data.split(":")
    tracks = json.loads(await redis.get(f"songs:{uid}:{token}") or "[]")
    i = int(num)
    if not 0 <= i < len(tracks):
        raise Problem("Результаты устарели. Пришли название ещё раз.")
    if op == "browse":
        return await show(call.message, uid, token, tracks, i)
    t = tracks[i]
    if op == "match":
        if not await redis.set(f"match:{uid}", 1, nx=True, ex=15):
            raise Problem("Проверка уже выполняется.")
        msg = await call.message.answer("Ищу совпадение в каталоге CC0…")
        try:
            t = await find_open(http, t)
        except Problem as exc:
            return await msg.edit_text(str(exc))
        finally:
            await redis.delete(f"match:{uid}")
        await msg.edit_text(
            "Совпали исполнитель, название и длительность · Internet Archive CC0"
        )
    elif not t.get("file") or op != "take":
        raise Problem("Скачивание недоступно.")
    if not await redis.set(f"take:{uid}:{token}:{i}", 1, nx=True, ex=12):
        raise Problem("Заявка уже принята.")
    msg = await call.message.answer("Проверка ссылки…")
    try:
        await deliver(call.bot, msg, http, uid, t)
    except Problem as exc:
        await msg.edit_text(str(exc))


async def deliver(bot, msg, http, uid, t):
    try:
        allowed = await details(http, t["identifier"])
    except (
        TimeoutError,
        aiohttp.ClientError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
    ):
        raise Problem("Не удалось проверить доступность файла.") from None
    if t not in allowed:
        raise Problem("Скачивание недоступно.")
    if t["size"] > (await db.settings())["file"] * db.MB:
        raise Problem("Файл превышает лимит размера.")
    key = uuid4().hex[:16]
    data = dict(
        site="direct",
        uid=uid,
        url=t["file"],
        title=t["title"],
        size=t["size"],
        choices=[],
        video=False,
    )
    await redis.set("link:" + key, json.dumps(data), ex=900)
    fmt = preferences.options(uid)["fmt"]
    try:
        await catalog.enqueue(
            bot, msg, uid, key, fmt if fmt not in ("ask", "video") else "orig", 0
        )
    except Problem as e:
        await msg.edit_text(str(e))
