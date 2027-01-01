import asyncio
import json
import logging
import os
import shutil
import sys
import time
from contextlib import suppress

import psutil
import sqlalchemy as s

from . import config, db, source, worker
from .config import admin, admins, api, redis, root
from .db import MB, Job, User
from .profile import profile
from .source import Problem
from .worker import keyboard

labels = dict(
    daily="Сутки МБ",
    file="Файл МБ",
    quality="Макс. p",
    active="На человека",
    workers="Загрузки",
    encoders="FFmpeg",
    queue="Очередь",
    day_budget="Трафик МБ/день",
    month_budget="МБ/месяц",
    cache="Кеш",
    charge="Списывать кеш",
    maintenance="Техработы",
    alerts="Уведомления",
    ram="RAM %",
    disk="Диск МБ",
    threshold="Трафик %",
    errors="Ошибок за 5 мин",
)
toggles = {"cache", "charge", "maintenance", "alerts"}


def check(uid):
    if not admin(uid):
        raise Problem("Нет прав.")


def validate_value(k, v):
    if k == "quality" and v not in source.qualities:
        raise Problem("Выберите 360, 480, 720, 1080, 1440 или 2160.")
    low = 0 if k in ("day_budget", "month_budget", "quota") else 1
    high = dict(
        file=config.upload_limit,
        workers=32,
        active=20,
        queue=10000,
        encoders=16,
        ram=100,
        threshold=100,
    ).get(k, 10**9)
    if not low <= v <= high:
        raise Problem(f"Допустимо от {low} до {high}.")


async def stats():
    async with db.tx() as sql:
        result = [f"Пользователей {await sql.scalar(s.select(s.func.count(User.id)))}"]
        for days, name in [(1, "DAU"), (7, "WAU"), (30, "MAU")]:
            ts = time.time() - 86400 * days
            new, active = (
                await sql.execute(
                    s.select(
                        s.func.count().filter(User.created >= ts),
                        s.func.count().filter(User.seen >= ts),
                    ).select_from(User)
                )
            ).one()
            result.append(f"{name} {active} · новых {new}")
        count, done, errors, avg, hits, saved, rx, tx = (
            await sql.execute(
                s.select(
                    s.func.count(),
                    s.func.count().filter(Job.state == "done"),
                    s.func.count().filter(Job.state.in_(["error", "interrupted"])),
                    s.func.avg(Job.ended - Job.started),
                    s.func.count().filter(Job.cached),
                    s.func.sum(Job.size).filter(Job.cached),
                    s.func.sum(Job.rx),
                    s.func.sum(Job.tx),
                ).select_from(Job)
            )
        ).one()
        result.extend(
            [
                f"Заявок {count} · успешно {done} · ошибок {errors}",
                f"Среднее время с очередью {avg or 0:.1f} с",
                f"Вход {(rx or 0) / MB:.1f} МБ · отправка {(tx or 0) / MB:.1f} МБ",
                f"Кеш {hits} · сэкономлено ≈{(saved or 0) / MB:.1f} МБ отправки",
            ]
        )
        for field in [Job.site, Job.fmt, Job.q]:
            rows = await sql.execute(
                s.select(field, s.func.count())
                .where(Job.state == "done")
                .group_by(field)
                .order_by(s.func.count().desc())
                .limit(6)
            )
            result.append(" · ".join(f"{k} ×{v}" for k, v in rows if k))
        return "\n".join(result)


async def diagnostics():
    tools = [
        ("FFmpeg", ["ffmpeg", "-version"]),
        ("ffprobe", ["ffprobe", "-version"]),
        ("Node", ["node", "--version"]),
        ("yt-dlp", [sys.executable, "-m", "yt_dlp", "--version"]),
    ]
    results = []
    for name, args in tools:
        try:
            async with asyncio.timeout(8):
                out = await worker.media.execute(*args)
            fields = out.decode(errors="replace").split()
            ver = fields[2] if name in ("FFmpeg", "ffprobe") else fields[0]
            results.append(f"{name} ✓ {ver[:32]}")
        except (OSError, Problem, TimeoutError, IndexError):
            results.append(f"{name} ×")
    return " · ".join(results)


def save_settings(path, settings):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(
            {k: settings[k] for k in db.defaults}, f, ensure_ascii=False, indent=2
        )
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


async def health(session):
    async def cobalt():
        async with session.get(api + "/", timeout=5) as r:
            return bool((await r.json())["cobalt"]["services"])

    async def database():
        async with db.tx() as sql:
            return bool(await sql.scalar(s.text("SELECT 1")))

    checks = await asyncio.gather(
        cobalt(), database(), redis.ping(), return_exceptions=True
    )
    text = " · ".join(
        f"{name} {'✓' if ok is True else '×'}"
        for name, ok in zip(["Cobalt", db.engine.dialect.name, "Redis"], checks)
    )
    return text, checks[0] is True


async def monitor(bot, session):
    while True:
        try:
            c = await db.settings()
            if c["alerts"]:
                warnings = []
                if await redis.zcard("queue") + len(worker.running) >= c["queue"]:
                    warnings.append("Очередь заполнена")
                if psutil.virtual_memory().percent >= c["ram"]:
                    warnings.append("Высокое использование RAM")
                if shutil.disk_usage(root).free < c["disk"] * MB:
                    warnings.append("Мало свободного места")
                if not (await health(session))[1]:
                    warnings.append("Cobalt недоступен")
                async with db.tx() as sql:
                    if (
                        await sql.scalar(
                            s.select(s.func.count(Job.id)).where(
                                Job.ended > time.time() - 300, Job.state == "error"
                            )
                        )
                        >= c["errors"]
                    ):
                        warnings.append("Массовые ошибки загрузок")
                    for key, ts in zip(("day_budget", "month_budget"), db.boundaries()):
                        if (
                            c[key]
                            and await db.total(sql, Job.rx + Job.tx, Job.ended >= ts)
                            >= c[key] * MB * c["threshold"] / 100
                        ):
                            warnings.append("Порог трафика · " + labels[key])
                for msg in warnings:
                    if await redis.set("alert:" + msg, 1, nx=True, ex=1800):
                        for uid in admins:
                            with suppress(Exception):
                                await bot.send_message(uid, msg)
        except Exception as e:
            logging.error("monitor: %s", type(e).__name__)
        await asyncio.sleep(45)


async def panel(uid, arg, session):
    check(uid)
    c = await db.settings()
    text = "Администрирование"
    back = ("← Панель", "ad:main")
    parts = arg.split(":")
    op = parts[0]
    buttons = []
    if op == "main":
        buttons = [
            ("Статистика", "ad:stats"),
            ("Пользователь", "ad:find"),
            ("Сервер", "ad:server"),
            ("Настройки", "ad:settings"),
            ("Платформы", "ad:sites"),
            ("← Меню", "home"),
        ]
    elif op == "stats":
        text = await stats()
    elif op == "backup":
        path = root / "backups" / "settings.json"
        await asyncio.to_thread(save_settings, path, c)
        text = (
            "Настройки бота сохранены в "
            + str(path)
            + " (без токенов, файлов и истории)."
        )
        buttons = [("← Сервер", "ad:server")]
    elif op in ("server", "clean"):
        if op == "clean":
            await asyncio.to_thread(worker.queue.clean, worker.running)
        net = psutil.net_io_counters()
        text = (
            (await health(session))[0]
            + "\n"
            + await diagnostics()
            + f"\nЛимит файла {c['file']} МиБ"
            + f"\nИнтерфейсы бота ↓{net.bytes_recv // MB} ↑{net.bytes_sent // MB} МБ"
            + f"\nCPU {psutil.cpu_percent()}% · RAM {psutil.virtual_memory().percent}% · свободно {shutil.disk_usage(root).free // MB} МБ\nВ работе {len(worker.running)} · очередь {await redis.zcard('queue')}"
        )
        buttons = [
            ("Обновить", "ad:server"),
            ("Очистить файлы", "ad:clean"),
            ("Задачи", "ad:tasks:0"),
            ("Сохранить настройки", "ad:backup"),
            ("Техработы " + str(c["maintenance"]), "ad:set:maintenance"),
        ]
    elif op == "tasks":
        offset = int(parts[1])
        async with db.tx() as sql:
            rows = (
                await sql.scalars(
                    s.select(Job)
                    .where(Job.ended.is_(None))
                    .order_by(Job.started)
                    .offset(offset)
                    .limit(11)
                )
            ).all()
        buttons = [
            (f"× {j.uid} · {j.state} · {j.site}", "stop:" + j.id) for j in rows[:10]
        ]
        if len(rows) > 10:
            buttons.append(("Дальше", f"ad:tasks:{offset + 10}"))
    elif op in ("sites", "switch"):
        if op == "switch":
            c["disabled"] = list(set(c["disabled"]) ^ {parts[1]})
            await db.change("disabled", c["disabled"])
        buttons = [
            (("× " if k in c["disabled"] else "✓ ") + k, "ad:switch:" + k)
            for k in [*source.sites, "direct", "telegram"]
        ]
    elif op in ("settings", "set"):
        if op == "set":
            k = parts[1]
            if k in toggles:
                c[k] = 1 - c[k]
                await db.change(k, c[k])
            elif k in labels:
                await redis.set(f"input:{uid}", arg, ex=180)
                return (
                    labels[k]
                    + " · пришлите целое число. Бюджет 0 означает отсутствие ограничения.",
                    keyboard(back),
                )
        buttons = [(f"{label} · {c[k]}", "ad:set:" + k) for k, label in labels.items()]
    elif op in ("find", "quota"):
        await redis.set(f"input:{uid}", arg, ex=180)
        text = (
            "Введите Telegram ID"
            if op == "find"
            else "Новый лимит в МБ, 0 для общего лимита"
        )
    elif op in ("user", "block", "reset"):
        target = int(parts[1])
        async with db.tx() as sql:
            u = await sql.get(User, target)
            if not u:
                raise Problem("Пользователь не найден.")
            if op == "block":
                u.blocked = not u.blocked
            if op == "reset":
                u.reset = time.time()
        text = await profile(target)
        buttons = [
            ("Разблокировать" if u.blocked else "Блокировать", f"ad:block:{target}"),
            ("Лимит", f"ad:quota:{target}"),
            ("Сбросить расход", f"ad:reset:{target}"),
        ]
    if op != "main":
        buttons.append(back)
    return text, keyboard(*buttons, width=1 if op == "tasks" else 2)


async def value(uid, action, text, session):
    check(uid)
    if not text.isascii() or not text.isdigit() or len(text) > 16:
        raise Problem("Ожидалось число.")
    n = int(text)
    op, _, arg = action.partition(":")
    if op == "set":
        validate_value(arg, n)
        await db.change(arg, n)
        return await panel(uid, "settings", session)
    if op == "quota":
        validate_value("quota", n)
        async with db.tx() as sql:
            (await sql.get(User, int(arg))).quota = n
    return await panel(uid, "user:" + (arg or str(n)), session)
