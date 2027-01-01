import asyncio
import json
import logging
import re
import shutil
import time
from contextlib import asynccontextmanager, suppress
from uuid import uuid4
from weakref import WeakValueDictionary

import aiohttp
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import FSInputFile, InputMediaPhoto

from . import cache as adaptive
from . import db, media, queue, source, ui, youtube
from .config import redis, root
from .progress import Reporter, amount
from .source import Problem
from .ui import keyboard as keyboard

timing = logging.getLogger("mediabot.timing")
timing.setLevel(logging.INFO)
running = {}
live = {}
encoding = set()
transfers = WeakValueDictionary()


def live_status(j):
    meter = live.get(j.id)
    if not meter:
        return "Отправка" if j.state == "sending" else "В работе"
    if meter.get("total"):
        return f"Отправка · {amount(meter['tx'])} из {amount(meter['total'])}"
    label = meter["phase"]
    if meter["rx"] and label.startswith("Скачивание"):
        return f"{label} · {amount(meter['rx'])}"
    return label


def stop_button(id):
    return keyboard(("Отмена", "stop:" + id))


async def edit(bot, j, text, stop=False, markup=None):
    if getattr(j, "playlist_label", None):
        text = j.playlist_label + "\n" + text
    with suppress(TelegramAPIError):
        await bot.edit_message_text(
            chat_id=j.uid,
            message_id=j.mid,
            text=text,
            reply_markup=stop_button(j.id) if stop else markup,
            request_timeout=8,
        )


async def stop(bot, j):
    if await queue.cancel(j.id):
        await db.finish(j.id, "cancelled")
        await redis.delete("task:" + j.id)
        await edit(bot, j, "Отменено")
    elif j.id in running and not running[j.id].done():
        if j.state != "sending":
            running[j.id].cancel()


@asynccontextmanager
async def slot(id):
    while True:
        c = await db.settings()
        if len(encoding) < c["encoders"]:
            encoding.add(id)
            break
        await asyncio.sleep(0.8)
    try:
        yield
    finally:
        encoding.discard(id)


class Upload(FSInputFile):
    def __init__(self, path, meter, title=""):
        name = re.sub(r"[^\w .()–-]+", " ", title)[:65].strip(" .")
        super().__init__(path, filename=name + path.suffix if name else None)
        self.meter = meter

    async def read(self, bot):
        async for chunk in super().read(bot):
            self.meter["tx"] += len(chunk)
            yield chunk


async def send(bot, uid, kind, file, info=None):
    info = info or {}
    tags = info.get("tags", {})
    duration = int(float(info.get("duration", 0))) or None
    if kind == "video":
        m = await bot.send_video(uid, file, supports_streaming=True, duration=duration)
    elif kind == "audio":
        m = await bot.send_audio(
            uid,
            file,
            title=tags.get("title", "")[:128] or None,
            performer=tags.get("artist", "")[:128] or None,
            duration=duration,
        )
    else:
        m = await bot.send_document(uid, file)
    return getattr(m, kind).file_id


async def prepare_gallery(session, link, path, cap, progress, meter, expected):
    try:
        await source.resolve(session, link, 720, False, True)
    except source.Photos as album:
        urls = album.urls
    else:
        raise Problem("Состав альбома изменился. Пришли ссылку ещё раз.")
    if len(urls) != expected:
        raise Problem("Состав альбома изменился. Пришли ссылку ещё раз.")
    files = []
    for n, url in enumerate(urls, 1):
        await progress(f"📷 {n}/{len(urls)}", True)
        tmp = path / f"photo{n}"
        await media.download(
            session, url, tmp, min(cap, meter["rx"] + 10 * db.MB), progress, meter, True
        )
        with tmp.open("rb") as f:
            header = f.read(12)
        if header.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif header.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif header[:4] == b"RIFF" and header[8:] == b"WEBP":
            ext = ".webp"
        else:
            raise Problem("Неподдерживаемый формат фотографии.")
        files.append(tmp.rename(tmp.with_suffix(ext)))
    return files


async def send_photos(bot, uid, files, meter):
    for start in range(0, len(files), 10):
        group = [Upload(p, meter) for p in files[start : start + 10]]
        if len(group) == 1:
            await bot.send_photo(uid, group[0])
        else:
            await bot.send_media_group(uid, [InputMediaPhoto(media=p) for p in group])


async def work(bot, session, j):
    owned = None
    path = root / j.id
    meter = {"rx": 0, "tx": 0, "phase": "Подготовка"}
    size = sent = 0
    status = "error"
    cached = False
    text = "Ошибка обработки. Попробуйте позже."
    data = {}
    stage = "queue"
    started = time.monotonic()
    received = None
    processed = None
    progress = Reporter(lambda label: edit(bot, j, ui.label(j) + "\n" + label, True))

    async def sending():
        meter["phase"] = "Отправка из кеша" if not sent else "Отправка"
        meter["total"] = sent
        nonlocal stage
        stage = "telegram"
        async with db.tx() as sql:
            row = await sql.get(db.Job, j.id)
            row.state = "sending"
        await edit(bot, j, ui.label(j) + "\nОтправка в Telegram…")

    live[j.id] = meter
    try:
        async with asyncio.timeout(2400):
            data = json.loads(await redis.get("task:" + j.id) or "{}")
            batch = data.get("batch")
            if batch:
                i = batch["index"]
                j.playlist_label = (
                    f"🎧 {i + 1}/{len(batch['tracks'])} · {batch['tracks'][i][1]}"
                )
            if not data:
                raise Problem("Ссылка устарела. Пришлите её ещё раз.")
            if await redis.exists("stop:" + j.id):
                raise asyncio.CancelledError
            c = await db.settings()
            hit = data.get("hit")
            key = data.get("key")
            if c["cache"] and key and not hit:
                lock = transfers.setdefault(key, asyncio.Lock())
                if lock.locked():
                    meter["phase"] = "Ожидание файла"
                    await progress("Этот файл уже загружается. Жду результат…", True)
                await lock.acquire()
                owned = lock
                c = await db.settings()
                if c["cache"]:
                    hit = json.loads(await redis.get(key) or "null")
                    if hit:
                        j = await db.reserve(j, hit["size"], retry=True)
            async with db.tx() as sql:
                user = await sql.get(db.User, j.uid)
                if user.blocked or j.site in c["disabled"] or j.q > c["quality"]:
                    raise Problem("Загрузка отключена.")
                (await sql.get(db.Job, j.id)).state = "running"
            if hit:
                await sending()
                try:
                    await send(bot, j.uid, hit["kind"], hit["id"])
                except TelegramBadRequest:
                    await redis.delete(data["key"])
                    if data.get("replay"):
                        raise Problem(
                            "Файл больше не в кеше. Пришлите ссылку снова."
                        ) from None
                    j = await db.reserve(j, retry=True)
                else:
                    cached = True
                    size = hit["size"]
            if not cached:
                cap = min(j.reserved, c["file"] * db.MB)
                media.space(root, cap * 2 * c["workers"])
                path.mkdir()
                meter["phase"] = "Проверка источника"
                await progress("Проверка источника")
                if j.fmt == "photos":
                    stage = "photos"
                    files = await prepare_gallery(
                        session,
                        data["url"],
                        path,
                        cap,
                        progress,
                        meter,
                        data["card"]["photos"],
                    )
                    sent = sum(p.stat().st_size for p in files)
                    await sending()
                    await send_photos(bot, j.uid, files, meter)
                    size = sent
                    status = "done"
                    text = f"Готово · 📷 {len(files)}"
                    return
                audio = j.fmt != "video" and j.site not in ("vk", "facebook", "ok")
                src = path / "source"
                audio_src = None
                use_source = j.site != "youtube"
                cooldown = "cooldown:youtube:" + ("audio" if audio else "video")
                if not use_source and await redis.exists(cooldown):
                    use_source = True
                fallback = False
                if j.site == "telegram":
                    stage = "telegram_input"
                    card = data["card"]
                    if card["size"] > cap:
                        raise Problem(media.limit_error)
                    await progress("Скачивание", True)
                    await bot.download(card["file_id"], destination=src, timeout=120)
                    meter["rx"] = src.stat().st_size
                    if meter["rx"] != card["size"]:
                        raise Problem("Файл получен не полностью.")
                    title = card["title"]
                    use_source = False
                elif not use_source:
                    try:
                        stage = "youtube_resolve"
                        meter["phase"] = "Проверка дорожек YouTube"
                        resolve_start = time.monotonic()
                        tracks, title = await youtube.resolve(data["url"], j.q, audio)
                        stage = "youtube_transfer"
                        meter["youtube_video"] = not audio
                        transfer_start = time.monotonic()
                        meter["phase"] = "Скачивание"
                        if len(tracks) == 2:
                            audio_src = path / "sound"
                            await media.download_pair(
                                session, tracks, (src, audio_src), cap, progress, meter
                            )
                        else:
                            await media.download(
                                session, tracks[0], src, cap, progress, meter, False
                            )
                        timing.info(
                            "youtube q=%d resolve_s=%.2f transfer_s=%.2f bytes=%d",
                            j.q,
                            transfer_start - resolve_start,
                            time.monotonic() - transfer_start,
                            meter["rx"],
                        )
                    except (
                        aiohttp.ClientPayloadError,
                        media.EmptyStream,
                        media.TemporaryFailure,
                        aiohttp.ClientConnectionError,
                        TimeoutError,
                    ):
                        if meter["rx"]:
                            raise
                        meter["youtube_video"] = False
                        audio_src = None
                        fallback = True
                        use_source = True
                        meter["phase"] = "Повторная проверка источника"
                if use_source:
                    stage = "resolve"
                    if (data.get("card") or {}).get("from_set"):
                        from . import ytdlp

                        url, title = await ytdlp.resolve(data["url"])
                    else:
                        url, title = await source.resolve(
                            session, data["url"], j.q or min(720, c["quality"]), audio
                        )
                    stage = "transfer"
                    meter["phase"] = "Скачивание"
                    await media.download(
                        session, url, src, cap, progress, meter, j.site != "direct"
                    )
                    if fallback:
                        with suppress(Exception):
                            await redis.set(cooldown, 1, ex=90)
                received = time.monotonic()
                stage = "processing"
                meter["phase"] = "Ожидание обработки"
                await progress("Подготовка файла", True)
                async with slot(j.id):
                    meter["phase"] = "Обработка файла"
                    await progress("Обработка файла")
                    media.space(path, cap)
                    out, info = await media.process(
                        src,
                        j.fmt,
                        j.q,
                        cap,
                        (
                            title.rsplit(".", 1)[0]
                            or (data.get("card") or {}).get("title", "")
                        )[:128],
                        audio_src=audio_src,
                        clip=(data.get("card") or {}).get("clip"),
                    )
                kind = (
                    "video"
                    if j.fmt == "video"
                    else "audio"
                    if out.suffix in (".mp3", ".m4a")
                    else "document"
                )
                sent = out.stat().st_size
                processed = time.monotonic()
                await sending()
                fid = await send(
                    bot,
                    j.uid,
                    kind,
                    Upload(
                        out,
                        meter,
                        info.get("tags", {}).get("title") or title.rsplit(".", 1)[0],
                    ),
                    info,
                )
                size = sent
            if c["cache"] and key:
                with suppress(Exception):
                    file = hit if cached else dict(id=fid, kind=kind, size=size)
                    await adaptive.delivered(redis, key, j.id, file, cached=cached)
            status = "done"
            text = f"Готово · {size / db.MB:.2f} МиБ" + (
                " · из кеша" if cached else f" · {time.monotonic() - started:.1f} с"
            )
    except asyncio.CancelledError:
        status, text = "cancelled", "Отменено"
    except Problem as e:
        if data.get("batch") and (
            getattr(e, "reason", "") == "http_429" or "временно ограничил" in str(e)
        ):
            data["batch"]["halt"] = True
        logging.warning(
            "failed site=%s format=%s stage=%s cause=%s bytes=%s",
            j.site,
            j.fmt,
            stage,
            getattr(e, "reason", type(e).__name__),
            meter["rx"],
        )
        text = str(e)
        if str(e) == media.limit_error:
            text = f"Размер превышает доступные {cap / db.MB:.1f} МиБ. Выберите меньшее разрешение или другой формат."
    except TelegramAPIError as e:
        logging.warning(
            "failed site=%s stage=%s cause=%s", j.site, stage, type(e).__name__
        )
        text = "Telegram не принял файл. Попробуйте другой формат."
    except (TimeoutError, aiohttp.ClientError) as e:
        logging.warning(
            "failed site=%s stage=%s cause=%s", j.site, stage, type(e).__name__
        )
        text = "Источник не ответил вовремя. Повторите попытку."
    except Exception as e:
        logging.error("job %s: %s", j.id, type(e).__name__)
    finally:
        live.pop(j.id, None)
        if owned is not None:
            owned.release()
        await progress.close()
        if received and processed:
            timing.info(
                "timing site=%s input_bytes=%d fetch_s=%.2f process_s=%.2f upload_s=%.2f",
                j.site,
                meter["rx"],
                received - started,
                processed - received,
                time.monotonic() - processed,
            )
        if path.exists():
            await asyncio.to_thread(shutil.rmtree, path, True)
        await db.finish(j.id, status, meter["rx"], meter["tx"], size, cached)
        with suppress(Exception):
            await redis.delete("task:" + j.id, "stop:" + j.id)
        batch = data.get("batch")
        if batch:
            from types import SimpleNamespace

            from . import playlists

            batch["done"] += int(status == "done")
            batch["index"] += 1
            total = len(batch["tracks"])
            reason = ""
            if status == "cancelled":
                reason = "Остановлено."
            elif batch.get("halt"):
                reason = text
            elif batch["index"] < total:
                try:
                    await playlists.advance(
                        bot, SimpleNamespace(message_id=j.mid), j.uid, batch
                    )
                    return
                except Problem as exc:
                    reason = str(exc)
                except Exception:
                    reason = "Очередь недоступна."
            j.playlist_label = ""
            skipped = batch["index"] - batch["done"] - int(status == "cancelled")
            await edit(
                bot,
                j,
                f"Плейлист · отправлено {batch['done']} из {total} · пропущено {skipped}\n{reason or (text if status == 'error' else 'Готово')}",
                markup=keyboard(("← Меню", "home")),
            )
            return
        next_id = None
        with suppress(Exception):
            if data.get("card") and data["card"].get("uid") == j.uid:
                if (
                    status == "done"
                    and j.site == "youtube"
                    and j.fmt != "video"
                    and c["cache"]
                    and await redis.exists(data["key"])
                ):
                    data["card"]["fast"] = sorted(
                        set(data["card"].get("fast", [])) | {j.fmt}
                    )
                token = uuid4().hex[:16]
                await redis.set("link:" + token, json.dumps(data["card"]), ex=900)
                next_id = token
        await edit(
            bot,
            j,
            ui.label(j) + "\n" + text,
            markup=ui.result_buttons(next_id, j, status),
        )


async def reconcile(bot):
    async with db.tx() as sql:
        rows = (
            await sql.scalars(
                db.s.select(db.Job).where(
                    db.Job.ended.is_(None), db.Job.started < time.time() - 60
                )
            )
        ).all()
    for j in rows:
        if j.id in running:
            continue
        if (
            await redis.exists("task:" + j.id)
            and await redis.zscore("queue", j.id) is not None
        ):
            continue
        await db.finish(j.id, "interrupted")
        await edit(bot, j, "Очередь прервана. Отправьте ссылку снова.")


async def scheduler(bot, session):
    active_keys = {}
    wake = queue.wake
    last_check = time.monotonic()
    while True:
        wake.clear()
        try:
            if time.monotonic() - last_check > 30:
                await reconcile(bot)
                last_check = time.monotonic()
            for id, task in list(running.items()):
                if task.done():
                    running.pop(id)
                    active_keys.pop(id, None)
                    if task.cancelled():
                        await db.finish(id, "cancelled")
                    elif task.exception():
                        await db.finish(id, "error")
            c = await db.settings()
            if len(running) < c["workers"]:
                if c["cache"]:
                    id, key = await queue.pop_ready(set(active_keys.values()))
                else:
                    id, key = await queue.pop(), None
                if id:
                    async with db.tx() as sql:
                        j = await sql.get(db.Job, id)
                    if j and not j.ended:
                        active_keys[id] = key
                        running[id] = asyncio.create_task(work(bot, session, j))
                        running[id].add_done_callback(lambda _: wake.set())
                    continue
        except Exception as e:
            logging.error("scheduler: %s", type(e).__name__)
        with suppress(TimeoutError):
            await asyncio.wait_for(wake.wait(), timeout=0.7)
