import asyncio
import json
import re
from uuid import uuid4

from . import cache as adaptive
from . import config, db, preferences, queue, source, ui
from .config import redis
from .media import formats
from .source import Problem
from .worker import edit

checks = asyncio.Semaphore(2)


async def inspect_link(session, url, site, preferred, c):
    if site == "direct":
        return "", []
    ck = "catalog:" + queue.key(site, url, f"inspect-{preferred}", c["quality"])
    saved = await redis.get(ck)
    if saved:
        return json.loads(saved)
    if checks.locked():
        raise Problem("Сервер перегружен. Повторите через минуту.")
    async with checks:
        _, name = await source.resolve(
            session, url, preferred, site in ("soundcloud", "bandcamp"), True
        )
        if site in ("soundcloud", "bandcamp", "commons"):
            result = [name.rsplit(".", 1)[0][:150], []]
            await adaptive.put(redis, ck, json.dumps(result), 3600)
            return result
        choices = []

        def quality(name):
            m = re.search(r" \((\d{3,4})p(?:\d+)?, [^()]*\)\.\w+$", name)
            return int(m[1]) if m else None

        first = quality(name)
        if first:
            if first <= c["quality"]:
                choices.append(first)
            for q in source.qualities:
                if q > c["quality"] or q in (preferred, first):
                    continue
                try:
                    _, other = await source.resolve(session, url, q, False, True)
                    if quality(other) == q:
                        choices.append(q)
                except Problem:
                    continue
        title = name.rsplit(" (", 1)[0][:150] if " (" in name else ""
        result = [title, sorted(set(choices), key=lambda q: (q != preferred, -q))]
        await adaptive.put(redis, ck, json.dumps(result), 3600)
        return result


async def audio_menu(session, url, site, q, c, mode):
    if site == "youtube":
        from .youtube import canonical

        canonical(url)
        ck = "catalog:" + queue.key(site, url, f"inspect-{q}", c["quality"])
        saved = await redis.get(ck)
        choices = (
            []
            if mode == "audio"
            else [q] + [v for v in source.qualities if v != q and v <= c["quality"]]
        )
        return (json.loads(saved)[0] if saved else ""), choices
    return await inspect_link(session, url, site, q, c)


async def telegram_file(m, user, item):
    c = await db.settings()
    if c["maintenance"] or "telegram" in c["disabled"]:
        raise Problem("Загрузка временно отключена.")
    if m.document and not (item.mime_type or "").startswith(("audio/", "video/")):
        raise Problem("Пришли видео или аудиофайл.")
    limit = min(c["file"], 20 if config.cloud else config.upload_limit)
    if not item.file_size or item.file_size > limit * db.MB:
        raise Problem(f"Лимит входящего файла · {limit} МиБ")
    token = uuid4().hex[:16]
    video = bool(
        m.video
        or m.video_note
        or (getattr(item, "mime_type", None) or "").startswith("video/")
    )
    clip = ui.clip_range(m.caption or "", "__file__")
    data = dict(
        site="telegram",
        uid=user.id,
        url=f"tgfile:{user.id}:{item.file_unique_id}",
        file_id=item.file_id,
        size=item.file_size,
        title=getattr(item, "file_name", None) or "Telegram",
        video=video,
        choices=[q for q in source.qualities if q <= c["quality"]],
        clip=clip,
    )
    await redis.set("link:" + token, json.dumps(data), ex=900)
    text, buttons = ui.card(token, data, c["file"])
    await m.answer(text, reply_markup=buttons)


async def inspect_message(m, session, u, mode):
    msg = await m.answer("Проверка ссылки…")
    try:
        url = ui.extract(m.text or m.caption)
        site = source.platform(url)
        c = await db.settings()
        if c["maintenance"] or site in c["disabled"]:
            raise Problem("Загрузка временно отключена.")
        from . import playlists

        clip = ui.clip_range(m.text or m.caption, url)
        if (site == "soundcloud" and playlists.is_set(url)) or (
            site == "youtube" and source.validate(url).path == "/playlist"
        ):
            if clip:
                raise Problem("Для обрезки укажи ссылку на отдельную запись.")
            text, kb = await playlists.inspect(url, u.id)
            await msg.edit_text(text, reply_markup=kb)
            return
        q = min(u.quality, c["quality"])
        photos = 0
        try:
            title, choices = await audio_menu(session, url, site, q, c, mode)
        except source.Photos as album:
            if clip:
                raise Problem("Для обрезки нужна видеозапись.")
            photos = len(album.urls)
            title, choices = "Фотоальбом", []
        id = uuid4().hex[:16]
        audio_only = site in ("soundcloud", "bandcamp", "commons") or (
            site == "direct"
            and not re.search(r"\.(mp4|mov|webm|mkv)$", source.validate(url).path, re.I)
        )
        data = dict(
            uid=u.id,
            clip=clip,
            photos=photos,
            url=url,
            site=site,
            choices=choices or [q],
            video=not audio_only and mode != "audio",
            auto=site == "youtube" or not choices,
            title=title,
        )
        if site == "youtube" and c["cache"] and not clip:
            keys = [queue.key(site, url, f, 0) for f in formats]
            hits = await redis.mget(keys)
            data["fast"] = [
                f
                for f, hit in zip(formats, hits)
                if hit and json.loads(hit)["size"] <= c["file"] * db.MB
            ]
        await redis.set("link:" + id, json.dumps(data), ex=900)
        fmt = preferences.options(u.id)["fmt"]
        if (
            not mode
            and not photos
            and (
                fmt in formats
                or (fmt == "video" and data["video"] and q in data["choices"])
            )
        ):
            return await enqueue(m.bot, msg, u.id, id, fmt, q if fmt == "video" else 0)
        text, buttons = ui.card(id, data, c["file"])
        await msg.edit_text(text, reply_markup=buttons)
    except Problem as e:
        await msg.edit_text(str(e), reply_markup=ui.keyboard(("← Меню", "home")))


async def read_card(uid, id):
    data = json.loads(await redis.get("link:" + id) or "{}")
    if data.get("uid") != uid:
        raise Problem("Кнопки действуют 15 минут. Пришлите ссылку заново.")
    return data


async def show(uid, id, extra=False):
    data = await read_card(uid, id)
    if await redis.exists("claim:" + id):
        raise Problem("Эта заявка уже принята.")
    return ui.card(id, data, (await db.settings())["file"], extra)


async def enqueue(bot, m, uid, id, fmt, q, *, batch=None):
    data = await read_card(uid, id)
    if data.get("photos"):
        if fmt != "photos" or q:
            raise Problem("Выбери фотографии.")
    elif fmt == "video":
        if not data["video"] or q not in data["choices"]:
            raise Problem("Качество недоступно.")
    elif fmt not in formats or q:
        raise Problem("Неизвестный формат.")
    key = queue.key(data["site"], data["url"], fmt, q)
    if data.get("clip"):
        a, b = data["clip"]
        key = f"clip:{a}:{b}:" + key
    if data.get("from_set"):
        key = "original:" + key
    c = await db.settings()
    hit = json.loads(await redis.get(key) or "null") if c["cache"] else None
    j = db.Job(
        id=uuid4().hex, uid=uid, mid=m.message_id, site=data["site"], fmt=fmt, q=q
    )
    if not await redis.set("claim:" + id, 1, nx=True, ex=920):
        raise Problem("Заявка уже принята.")
    try:
        await db.reserve(j, hit["size"] if hit else 0)

        prefix = (
            f"Плейлист · {batch['index'] + 1}/{len(batch['tracks'])}\n" if batch else ""
        )
        await edit(bot, j, f"{prefix}{ui.label(j)}\nВ очереди", True)
        await queue.push(
            j, dict(url=data["url"], key=key, hit=hit, card=data, batch=batch)
        )
    except Exception:
        await db.finish(j.id, "error")
        await redis.delete("claim:" + id)
        raise
