import json
import os

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from . import config, media, ui


def options(uid, **updates):
    path = config.root / "preferences" / f"{int(uid)}.json"
    data = {"lang": "ru", "fmt": "ask"}
    if path.exists():
        data.update(json.loads(path.read_text("utf8")))
    if updates:
        data.update(updates)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), "utf8")
        tmp.replace(path)
    return data


def player(menu, en=False):
    path = config.root.parent / "player_url"
    url = os.getenv("PLAYER_URL") or (
        path.read_text().strip() if path.is_file() else ""
    )
    if not url.startswith("https://"):
        return menu
    button = InlineKeyboardButton(
        text="♫ Плеер", web_app=WebAppInfo(url=url + ("?en" if en else ""))
    )
    return ui.rows(menu, InlineKeyboardMarkup(inline_keyboard=[[button]]))


def panel(uid, data, q, kb):
    update = {}
    if data.startswith("quick:") and data[6:] in (*media.formats, "video", "ask"):
        update["fmt"] = data[6:]
    if data in ("lang:en", "lang:ru"):
        update["lang"] = data[5:]
    prefs = options(uid, **update)

    def choice(f):
        label = "Спрашивать" if f == "ask" else ui.format_name(f, q)
        return ("✓ " if prefs["fmt"] == f else "") + label, "quick:" + f

    return (
        f"Предпочтительное качество · {q}p\nБыстрая загрузка по ссылке · выбери формат или «Спрашивать».",
        ui.rows(
            kb,
            ui.keyboard(*map(choice, ("ask", "video", *media.formats))),
            ui.keyboard(
                ("Русский", "lang:ru"), ("English", "lang:en"), ("← Меню", "home")
            ),
        ),
    )
