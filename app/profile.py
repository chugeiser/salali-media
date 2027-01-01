import json
from datetime import datetime
from uuid import uuid4

import sqlalchemy as s

from . import db, queue, ui
from .db import MB, Job, User
from .source import Problem


async def profile(uid):
    async with db.tx() as sql:
        u = await sql.get(User, uid)
        if not u:
            return "Пользователь не найден"
        c = await db.config(sql)
        used = await db.usage(sql, u) / MB
        limit = u.quota or c["daily"]
        n, v, size = (
            await sql.execute(
                s.select(
                    s.func.count(),
                    s.func.count().filter(Job.fmt == "video"),
                    s.func.sum(Job.size),
                ).where(Job.uid == uid, Job.state == "done")
            )
        ).one()
        return (
            f"ID {uid} · с {datetime.fromtimestamp(u.created, db.ZoneInfo('Europe/Moscow')):%d.%m.%Y}\n"
            f"Файлов {n} · видео {v} · аудио {n - v}\nПолучено {(size or 0) / MB:.2f} МБ\n"
            f"Сегодня с резервом {used:.2f} из {limit} МБ\nОсталось {max(0, limit - used):.2f} МБ · сброс 00:00 МСК"
            + ("\nЗаблокирован" if u.blocked else "")
        )


async def history(uid, clear=False, buttons=None):
    async with db.tx() as sql:
        cond = (Job.uid == uid, Job.state == "done", Job.hidden.is_(False))
        if clear:
            await sql.execute(s.update(Job).where(*cond).values(hidden=True))
        items = (
            await sql.scalars(
                s.select(Job).where(*cond).order_by(Job.started.desc()).limit(12)
            )
        ).all()
        if buttons is not None and items and (await db.config(sql))["cache"]:
            refs = await queue.redis.mget(["history:" + j.id for j in items])
            keys = [key for key in refs if key]
            hits = dict(zip(keys, await queue.redis.mget(keys))) if keys else {}
            for n, (j, key) in enumerate(zip(items, refs), 1):
                if hits.get(key):
                    buttons.append((f"↻ {n} · {ui.label(j)}", "again:" + j.id))
        return (
            "\n".join(
                f"{n}. {datetime.fromtimestamp(j.started, db.ZoneInfo('Europe/Moscow')):%d.%m %H:%M} · {ui.label(j)} · {j.size / MB:.1f} МБ"
                for n, j in enumerate(items, 1)
            )
            or "История пуста"
        )


async def replay(uid, mid, job_id):
    async with db.tx() as sql:
        row = await sql.get(Job, job_id)
        if (
            not row
            or row.uid != uid
            or row.hidden
            or row.state != "done"
            or not (await db.config(sql))["cache"]
        ):
            raise Problem("Повторная отправка недоступна.")
    key = await queue.redis.get("history:" + job_id)
    hit = json.loads(await queue.redis.get(key) or "null") if key else None
    if not hit:
        raise Problem("Файл больше не в кеше. Пришлите ссылку снова.")
    j = Job(id=uuid4().hex, uid=uid, mid=mid, site=row.site, fmt=row.fmt, q=row.q)
    await db.reserve(j, hit["size"])
    try:
        await queue.push(j, dict(key=key, hit=hit, replay=True))
    except Exception:
        await db.finish(j.id, "error")
        raise
