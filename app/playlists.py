import hashlib
import json
import re
from urllib.parse import parse_qs
from uuid import uuid4

from . import cache as adaptive
from . import source, ui, ytdlp
from .config import redis
from .source import Problem

PAGE = 6


def is_set(url):
    p = source.validate(url)
    return p.hostname in {
        "soundcloud.com",
        "www.soundcloud.com",
        "m.soundcloud.com",
    } and bool(re.fullmatch(r"/[\w-]+/sets/[\w-]+/?", p.path, re.ASCII))


async def inspect(url, uid):
    p = source.validate(url)
    video = source.platform(url) == "youtube" and p.path == "/playlist"
    if video:
        code = parse_qs(p.query).get("list", [""])[0]
        if p.hostname not in (
            "www.youtube.com",
            "m.youtube.com",
            "youtube.com",
        ) or not re.fullmatch(r"PL[a-zA-Z0-9_-]{10,60}", code):
            raise Problem("Пришли ссылку на публичный YouTube-плейлист.")
        clean = "https://www.youtube.com/playlist?list=" + code
    elif not is_set(url) or source.platform(url) != "soundcloud":
        raise Problem("Нужна публичная ссылка на плейлист SoundCloud.")
    else:
        clean = "https://soundcloud.com" + source.validate(url).path.rstrip("/")
    cache = "playlist:" + hashlib.sha256(clean.encode()).hexdigest()
    raw = await redis.get(cache)
    if not raw:
        raw = json.dumps(
            await fetch_videos(clean) if video else await fetch_album(clean)
        )
        await adaptive.put(redis, cache, raw, 7200)
    token = uuid4().hex[:16]
    await redis.set(f"set:{uid}:{token}", raw, ex=900)
    return page(token, json.loads(raw), 0)


async def fetch_videos(clean):
    async with ytdlp.slots:
        code, out, _ = await ytdlp.invoke(
            clean,
            "^youtube:tab$,^youtube:playlist$,^youtube$",
            ["--js-runtimes", "node", "--flat-playlist", "--playlist-end", "101"],
            "%(.{id,title,playlist_title,availability,ie_key})j",
        )
    tracks = []
    title = "YouTube"
    lines = out.splitlines()
    for line in lines[:100]:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if (
            not isinstance(item, dict)
            or item.get("ie_key") != "Youtube"
            or item.get("availability") not in (None, "public")
            or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", str(item.get("id", "")))
        ):
            continue
        title = str(item.get("playlist_title") or title)[:100]
        tracks.append(
            [
                "https://www.youtube.com/watch?v=" + str(item["id"]),
                str(item.get("title") or item["id"])[:100],
            ]
        )
    if code or not tracks:
        raise Problem("Нет доступных роликов в плейлисте.")
    return dict(video=True, tracks=tracks, title=title, limited=len(lines) > 100)


async def fetch_album(clean):
    async with ytdlp.slots:
        code, out, _ = await ytdlp.invoke(
            clean,
            "^soundcloud:set$,^soundcloud$",
            ["--flat-playlist", "--playlist-end", "101"],
            "%(.{title,url,playlist_title,ie_key})j",
        )
    if code or not out.strip():
        raise Problem(
            "Не удалось прочитать плейлист SoundCloud. Проверь доступность ссылки."
        )
    tracks = []
    title = "SoundCloud"
    lines = out.splitlines()
    for line in lines[:100]:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if item.get("ie_key") != "Soundcloud":
            continue
        try:
            link = ytdlp.track_url(item.get("url") or "")
        except Problem:
            continue
        title = str(item.get("playlist_title") or title)[:100]
        name = item.get("title") or link.split("/")[-1].replace("-", " ")
        tracks.append([link, str(name)[:100]])
    if not tracks:
        raise Problem("В плейлисте нет доступных ссылок на треки.")
    return dict(title=title, tracks=tracks, limited=len(lines) > 100)


def page(token, album, n):
    tracks = album["tracks"]
    pages = (len(tracks) + PAGE - 1) // PAGE
    if not 0 <= n < pages:
        raise Problem("Страница недоступна.")
    start = n * PAGE
    buttons = ui.keyboard(
        *[
            (f"{i + 1}. {title}", f"set:{token}:pick:{i}")
            for i, (_, title) in enumerate(tracks[start : start + PAGE], start)
        ],
        width=1,
    )
    nav = []
    if n:
        nav.append(("← Назад", f"set:{token}:page:{n - 1}"))
    if n + 1 < pages:
        nav.append(("Далее →", f"set:{token}:page:{n + 1}"))
    label = "Скачать первые 100" if album["limited"] else "Скачать всё"
    text = f"🎧 {album['title']}\nТреков в списке · {len(tracks)}   |   {n + 1}/{pages}\nВыбери трек или скачай доступные оригиналы по очереди."
    if album.get("video"):
        note = " · первые 100" if album["limited"] else ""
        return (
            f"🎬 {album['title']} · {len(tracks)}{note} | {n + 1}/{pages}\nВыбери ролик",
            ui.rows(buttons, ui.keyboard(*nav), ui.keyboard(("← Меню", "home"))),
        )
    return text, ui.rows(
        buttons,
        ui.keyboard(*nav),
        ui.keyboard((label, f"set:{token}:all:0"), ("← Меню", "home"), width=1),
    )


async def handle(bot, m, uid, data):
    from . import catalog

    _, token, op, num = data.split(":")
    raw = await redis.get(f"set:{uid}:{token}")
    if not raw:
        raise Problem("Список устарел. Пришли ссылку ещё раз.")
    album = json.loads(raw)
    i = int(num)
    if op == "page":
        return page(token, album, i)
    if op == "all" and not album.get("video"):
        batch = dict(tracks=album["tracks"], index=0, done=0)
        if not await redis.set(f"batch:{uid}:{token}", 1, nx=True, ex=920):
            raise Problem("Плейлист уже принят.")
        try:
            await advance(bot, m, uid, batch)
        except Exception:
            await redis.delete(f"batch:{uid}:{token}")
            raise
        return None
    if op != "pick" or not 0 <= i < len(album["tracks"]):
        raise Problem("Трек недоступен.")
    key = await card(uid, album["tracks"][i], album.get("video", False))
    text, kb = await catalog.show(uid, key)
    return text, ui.rows(
        kb, ui.keyboard(("← Плейлист", f"set:{token}:page:{i // PAGE}"))
    )


async def card(uid, track, video=False):
    key = uuid4().hex[:16]
    data = dict(
        site="soundcloud",
        uid=uid,
        url=track[0],
        title=track[1],
        choices=[],
        video=False,
        from_set=True,
    )
    if video:
        from . import db

        limit = (await db.settings())["quality"]
        data.update(
            site="youtube",
            video=True,
            auto=True,
            from_set=False,
            choices=[q for q in reversed(source.qualities) if q <= limit],
        )
    await redis.set("link:" + key, json.dumps(data), ex=900)
    return key


async def advance(bot, m, uid, batch):
    from . import catalog

    key = await card(uid, batch["tracks"][batch["index"]])
    await catalog.enqueue(bot, m, uid, key, "orig", 0, batch=batch)
