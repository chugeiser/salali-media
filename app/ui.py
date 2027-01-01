"""Plain text Telegram UI. User-provided titles are never parsed as markup."""

import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .source import Problem

names = {
    "commons": "Wikimedia Commons",
    "bandcamp": "Bandcamp",
    "youtube": "YouTube",
    "soundcloud": "SoundCloud",
    "vk": "VK",
    "ok": "ОК",
    "twitter": "X",
    "direct": "Файл",
    "tiktok": "TikTok",
    "rutube": "RUTUBE",
}


def platform(site):
    return names.get(site, site.capitalize())


def format_name(fmt, q):
    if fmt == "video":
        return f"MP4 · до {q}p"
    if fmt.startswith("mp3"):
        return f"MP3 · {fmt[3:]} кбит/с"
    return "Исходная дорожка" if fmt == "orig" else fmt.upper()


def label(j):
    return f"{platform(j.site)}  ·  {format_name(j.fmt, j.q)}"


def keyboard(*pairs, width=2):
    buttons = [InlineKeyboardButton(text=t, callback_data=k) for t, k in pairs]
    return InlineKeyboardMarkup(
        inline_keyboard=[buttons[i : i + width] for i in range(0, len(buttons), width)]
    )


def rows(*groups):
    return InlineKeyboardMarkup(
        inline_keyboard=[row for markup in groups for row in markup.inline_keyboard]
    )


def extract(text):
    links = re.findall(r'https://[^\s<>"«»]+', text or "", re.I)
    if len(links) > 1:
        raise Problem("Пришлите одну ссылку за раз.")
    if not links:
        raise Problem("Вставьте публичную ссылку, которая начинается с https://")
    url = links[0].rstrip(".,!;…")
    if url.count(")") > url.count("("):
        url = url.rstrip(")")
    return url


def clip_range(text, url):
    rest = text.replace(url, " ")
    spans = re.findall(
        r"(?<![\d:])(\d+(?::\d+){1,2})\s*[-–—]\s*(\d+(?::\d+){1,2})(?![\d:])", rest
    )
    if not spans:
        return None

    def seconds(stamp):
        parts = stamp.split(":")
        if any(len(x) > 3 for x in parts) or any(int(x) >= 60 for x in parts[1:]):
            raise Problem("Проверь время фрагмента, например 0:10-0:30.")
        result = 0
        for part in parts:
            result = result * 60 + int(part)
        return result

    a, b = map(seconds, spans[0])
    if len(spans) != 1 or not a < b <= 86400:
        raise Problem("Укажи один интервал с началом раньше конца.")
    return [a, b]


def progress_bar(percent):
    n = min(100, max(0, int(percent)))
    return "▰" * (n // 10) + "▱" * (10 - n // 10) + f"  {n}%"


def card(id, data, limit, extra=False):
    title = data.get("title", "")
    title = " ".join(title.split())[:150]
    top = platform(data["site"]) + (f"  ·  {title}" if title else "")
    top += f"\nДо {limit} МиБ на файл"
    if data.get("clip"):
        a, b = data["clip"]
        top += f"\n✂ {a // 60}:{a % 60:02}–{b // 60}:{b % 60:02}"
    if data.get("photos"):
        return top, keyboard(
            (f"📷 Скачать фото · {data['photos']}", f"go:{id}:photos:0"),
            ("← Меню", "home"),
        )
    if extra:
        return (
            top + "\n\nMP3 и M4A откроются в плеере. Остальные форматы придут файлами.",
            rows(
                keyboard(
                    *[(f"MP3 · {x}", f"go:{id}:mp3{x}:0") for x in (128, 192, 256, 320)]
                ),
                keyboard(
                    *[
                        (x.upper(), f"go:{id}:{x}:0")
                        for x in ("m4a", "ogg", "wav", "flac")
                    ]
                ),
                keyboard(
                    ("Исходная дорожка", f"go:{id}:orig:0"), ("← Назад", "pick:" + id)
                ),
            ),
        )
    if data["site"] == "youtube":
        top += "\nИсходная дорожка — без перекодирования."
    groups = []
    fast = data.get("fast", [])
    if fast:
        groups.append(
            keyboard(
                *[("⚡ " + format_name(f, 0), f"go:{id}:{f}:0") for f in fast], width=1
            )
        )
        top += "\n⚡ Уже в кеше Telegram"
    if data["video"]:
        groups.append(
            keyboard(
                *[
                    (
                        f"🎬 {q}p" if not data.get("auto") else f"🎬 Авто · до {q}p",
                        f"go:{id}:video:{q}",
                    )
                    for q in data["choices"]
                ]
            )
        )
    groups.extend(
        [
            keyboard(
                *[
                    (format_name(f, 0), f"go:{id}:{f}:0")
                    for f in ("m4a", "orig", "mp3320", "mp3128")
                    if f not in fast
                ],
                ("Ещё форматы", "more:" + id),
            ),
            keyboard(("← Меню", "home")),
        ]
    )
    return (
        top + "\n\nВыберите формат. Скачивайте только с разрешения автора и площадки.",
        rows(*groups),
    )


def result_buttons(id, j, status):
    choices = []
    if id:
        if status != "done":
            choices.append(("Повторить", f"go:{id}:{j.fmt}:{j.q}"))
        choices.append(("Другой формат", "pick:" + id))
    return rows(keyboard(*choices), keyboard(("Главное меню", "home")))
