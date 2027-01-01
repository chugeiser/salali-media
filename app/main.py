import asyncio
import logging
import re
import time

import aiohttp
from aiogram import Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from . import (
    admin,
    catalog,
    config,
    db,
    language,
    preferences,
    queue,
    songs,
    ui,
    worker,
    ym,
)
from .config import redis
from .profile import history, profile, replay
from .source import Problem, qualities
from .worker import keyboard

dp = Dispatcher()
home = keyboard(
    ("🎬 Видео", "video"),
    ("🎧 Музыка", "audio"),
    ("Мои загрузки", "status"),
    ("История", "history"),
    ("Мой профиль", "profile"),
    ("Настройки", "prefs"),
    ("Помощь", "help"),
)
back = keyboard(("← Меню", "home"))
welcome = "Salali Media\n\nНапиши название песни или исполнителя для поиска по каталогам. Для загрузки пришли ссылку на трек, видео или плейлист SoundCloud."
if config.cloud:
    welcome += f"\n\nДо {config.upload_limit} МиБ на файл."
help_text = (
    "Как скачать файл\n\nМожно отправить собственное видео или аудио и выбрать формат. Для фрагмента добавь после ссылки 0:10-0:30. Для списка YouTube пришли ссылку /playlist?list=PL… Фотоальбомы до 30 фото отправляются группами.\n\n1. Пришлите одну публичную HTTPS-ссылку.\n2. Выберите видео или аудио.\n3. Дождитесь файла в этом чате.\n\n"
    "MP3 и M4A открываются в плеере. Повышение битрейта не улучшает исходную запись. Исходная дорожка копируется из полученного файла.\n\n"
    "/status — очередь и активные задачи\n/cancel — отмена\n/id — ваш Telegram ID\n\n"
    "Скачивайте только с разрешения автора и площадки. Закрытые материалы не поддерживаются."
)


async def tasks(bot, uid, cancel=False):
    async with db.tx() as sql:
        jobs = (
            await sql.scalars(
                db.s.select(db.Job)
                .where(db.Job.uid == uid, db.Job.ended.is_(None))
                .order_by(db.Job.started)
            )
        ).all()
    if not jobs:
        return "Активных загрузок нет.", back
    if cancel and len(jobs) == 1 and jobs[0].state != "sending":
        await worker.stop(bot, jobs[0])
        return "Запрошена отмена загрузки.", back
    lines = ["Ваши загрузки"]
    buttons = []
    for i, j in enumerate(jobs, 1):
        position = await redis.zrank("queue", j.id)
        state = (
            f"Очередь · №{position + 1}"
            if position is not None
            else worker.live_status(j)
        )
        lines.append(f"{i}. {ui.label(j)} — {state}")
        if j.state != "sending":
            buttons.append((f"Отменить №{i}", "stop:" + j.id))
    return "\n".join(lines), keyboard(
        *buttons, ("Обновить", "status"), ("← Меню", "home")
    )


async def guard(uid):
    key = f"rate:{uid}:{int(time.time()) // 30}"
    if await redis.incr(key) == 1:
        await redis.expire(key, 60)
    if int(await redis.get(key) or 0) > (60 if config.admin(uid) else 15):
        raise Problem("Слишком часто. Подождите полминуты.")
    u = await db.touch(uid)
    if u.blocked and not config.admin(uid):
        raise Problem("Доступ ограничен.")
    return u


@dp.message(
    F.chat.type == "private",
    F.text | F.caption | F.video | F.audio | F.video_note | F.voice | F.document,
)
async def message(m: Message, http):
    uid = m.from_user.id
    try:
        u = await guard(uid)
        item = m.video or m.audio or m.video_note or m.voice or m.document
        if item and not (m.caption and "https://" in m.caption):
            return await catalog.telegram_file(m, u, item)
        action = await redis.getdel(f"input:{uid}")
        if m.text == "/id":
            await m.answer(f"Ваш Telegram ID: {uid}")
            return
        if m.text in ("/status", "/cancel"):
            text, kb = await tasks(m.bot, uid, m.text == "/cancel")
        elif m.text == "/admin":
            text, kb = await admin.panel(uid, "main", http)
        elif m.text and m.text.startswith("/"):
            await redis.delete(f"mode:{uid}")
            text, kb = (help_text, back) if m.text == "/help" else (welcome, home)
        elif action and m.text:
            text, kb = await admin.value(uid, action, m.text, http)
        else:
            if not await redis.set(f"check:{uid}", 1, nx=True, ex=180):
                raise Problem("Проверка уже выполняется.")
            try:
                content = m.text or m.caption or ""
                track = songs.public_track(content)
                if track:
                    if (await db.settings())["maintenance"]:
                        raise Problem("Сервис временно недоступен.")
                    return await ym.display(
                        m, uid, [await songs.track_info(http, track)]
                    )
                link = ym.parse(content)
                queries = ym.lines(content) if not link and "\n" in content else []
                if link or len(queries) > 1:
                    if (await db.settings())["maintenance"]:
                        raise Problem("Сервис временно недоступен.")
                    return await ym.start(m, http, uid, link, queries)
                if (
                    m.text
                    and "://" not in m.text
                    and not any(
                        e.type in ("url", "text_link", "email")
                        for e in m.entities or []
                    )
                ):
                    if (await db.settings())["maintenance"]:
                        raise Problem("Сервис временно недоступен.")
                    return await songs.search(m, http, uid)
                if m.text and re.fullmatch(
                    r"https://archive\.org/details/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}/?",
                    m.text.strip(),
                ):
                    return await songs.archive_link(m, http, uid)
                await catalog.inspect_message(
                    m, http, u, await redis.getdel(f"mode:{uid}")
                )
            finally:
                await redis.delete(f"check:{uid}")
            return
        if kb is home:
            kb = preferences.player(home, preferences.options(uid)["lang"] == "en")
        await m.answer(text, reply_markup=kb)
    except Problem as e:
        await m.answer(str(e))
    except Exception as e:
        logging.error("message: %s", type(e).__name__)
        await m.answer("Сервис временно недоступен.")


@dp.callback_query(F.message.chat.type == "private")
async def callback(call: CallbackQuery, http):
    uid, m, data = call.from_user.id, call.message, call.data
    await call.answer()
    try:
        u = await guard(uid)
        await redis.delete(f"input:{uid}")
        text, kb = welcome, home
        if data.startswith("ad:"):
            text, kb = await admin.panel(uid, data[3:], http)
        elif data.startswith("ym:"):
            if (await db.settings())["maintenance"]:
                raise Problem("Сервис временно недоступен.")
            result = await ym.handle(call, http, uid)
            if result is None:
                return
            text, kb = result
        elif data.startswith("set:"):
            from . import playlists

            result = await playlists.handle(call.bot, m, uid, data)
            if result is None:
                return
            text, kb = result
        elif data.startswith(("browse:", "take:", "match:")):
            return await songs.handle(call, http, uid)
        elif data.startswith("songs:"):
            text, kb = await songs.more(uid, data)
        elif data == "status":
            text, kb = await tasks(call.bot, uid)
        elif data == "help":
            text, kb = help_text, back
        elif data in ("video", "audio"):
            await redis.set(f"mode:{uid}", data, ex=300)
            text, kb = (
                (
                    "Напиши название песни, пришли ссылку Яндекс Музыки или список до 50 строк в формате «Исполнитель — название»."
                    if data == "audio"
                    else "Пришлите ссылку на видео. Я проверю доступные разрешения."
                ),
                back,
            )
        elif data == "profile":
            text, kb = (
                await profile(uid),
                keyboard(("Мои загрузки", "status"), ("← Меню", "home")),
            )
        elif data == "clear":
            text, kb = (
                "Очистить историю? Статистика и расход лимита сохранятся.",
                keyboard(("Очистить", "confirm_clear"), ("Отмена", "history")),
            )
        elif data.startswith("again:"):
            return await replay(uid, m.message_id, data[6:])
        elif data in ("history", "confirm_clear"):
            buttons = []
            text, kb = (
                await history(uid, data == "confirm_clear", buttons),
                ui.rows(
                    keyboard(*buttons, width=1),
                    keyboard(("Очистить историю", "clear"), ("← Меню", "home")),
                ),
            )
        elif data == "prefs" or data.startswith(("pref:", "lang:", "quick:")):
            c = await db.settings()
            if data.startswith("pref:"):
                q = int(data[5:])
                if q in qualities and q <= c["quality"]:
                    async with db.tx() as sql:
                        (await sql.get(db.User, uid)).quality = q
                    u.quality = q
            kb = keyboard(
                *[
                    (
                        ("✓ " if q == min(u.quality, c["quality"]) else "") + f"{q}p",
                        f"pref:{q}",
                    )
                    for q in qualities
                    if q <= c["quality"]
                ],
            )
            text, kb = preferences.panel(uid, data, min(u.quality, c["quality"]), kb)
        elif data.startswith(("more:", "pick:")):
            text, kb = await catalog.show(uid, data[5:], data.startswith("more:"))
        elif data.startswith("go:"):
            _, id, fmt, q = data.split(":")
            return await catalog.enqueue(call.bot, m, uid, id, fmt, int(q))
        elif data.startswith("stop:"):
            async with db.tx() as sql:
                j = await sql.get(db.Job, data[5:])
            if not j or j.ended:
                raise Problem("Задача уже завершена.")
            if j.uid != uid:
                admin.check(uid)
            if j.state == "sending":
                raise Problem("Файл уже отправляется.")
            await worker.stop(call.bot, j)
            if m.message_id == j.mid and uid == j.uid:
                return
            text, kb = (
                await tasks(call.bot, uid)
                if j.uid == uid
                else await admin.panel(uid, "server", http)
            )
        else:
            await redis.delete(f"mode:{uid}")
        if kb is home:
            kb = preferences.player(home, preferences.options(uid)["lang"] == "en")
        if m.photo:
            return await m.answer(text, reply_markup=kb)
        await m.edit_text(text, reply_markup=kb)
    except Problem as e:
        await m.answer(str(e))
    except TelegramBadRequest:
        pass
    except Exception as e:
        logging.error("callback: %s", type(e).__name__)
        await m.answer("Ошибка сервиса. Попробуйте позже.")


async def drain(background, timeout=60):
    # Stop dispatch before taking the snapshot of active transfers.
    for task in background:
        task.cancel()
    await asyncio.gather(*background, return_exceptions=True)
    jobs = list(worker.running.values())
    if jobs:
        _, pending = await asyncio.wait(jobs, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


async def main():
    if not config.admins and not config.cloud:
        raise RuntimeError("ADMINS required")
    if config.cloud:
        logging.warning("Cloud Bot API mode; upload limit %s MiB", config.upload_limit)
    queue.clean(set())
    bot = config.make_bot()
    bot.session.middleware(language.translate)
    async with bot.context(), aiohttp.ClientSession() as session:
        await bot.get_me()
        for job in await db.recover():
            await redis.delete("task:" + job.id)
            await worker.edit(
                bot, job, "Задача прервана перезапуском. Пришлите ссылку снова."
            )
        for job in await queue.restore():
            await worker.edit(
                bot, job, "Задание восстановлено после перезапуска. В очереди.", True
            )
        tasks = [
            asyncio.create_task(fn(bot, session))
            for fn in (worker.scheduler, admin.monitor)
        ]
        try:
            await dp.start_polling(
                bot, http=session, close_bot_session=False, tasks_concurrency_limit=32
            )
        finally:
            await drain(tasks)
            await redis.aclose()
            await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
