"""One public YouTube video, primary resolver."""

import json
import re
from urllib.parse import parse_qs

from . import ytdlp
from .source import Problem, qualities, validate

unavailable = (
    "YouTube не предоставил доступный файл. Проверьте ссылку и доступность видео."
)


def canonical(link):
    p = validate(link)
    if p.hostname == "youtu.be":
        video = p.path.strip("/")
    elif p.hostname in {
        "www.youtube.com",
        "m.youtube.com",
        "youtube.com",
        "music.youtube.com",
    }:
        if p.path == "/watch":
            video = parse_qs(p.query).get("v", [""])[0]
        elif p.path.startswith(("/shorts/", "/embed/")):
            video = p.path.rstrip("/").split("/")[-1]
        else:
            raise Problem(unavailable)
    else:
        raise Problem(unavailable)
    if not re.fullmatch(r"[\w-]{11}", video, re.ASCII):
        raise Problem(unavailable)
    return "https://www.youtube.com/watch?v=" + video


def selection(q, audio):
    sound = "ba[protocol=https][audio_channels<=2]"
    aac = sound + "[ext=m4a]"
    if audio:
        return f"{aac}/{sound}/ba[protocol=https]"
    if q not in qualities:
        raise Problem(unavailable)
    video = f"bv[protocol=https][height<={q}]"
    mux = f"b[protocol=https][height<={q}]"
    vertical = f"bv[protocol=https][width<={q}][height>{q}]"
    return f"{vertical}[vcodec^=avc1]+{aac}/{vertical}+{sound}/{video}[vcodec^=avc1]+{aac}/{video}+{sound}/{mux}/b[protocol=https][width<={q}]"


def parse(info, audio):
    if (
        not isinstance(info, dict)
        or info.get("extractor_key") != "Youtube"
        or info.get("availability") != "public"
        or info.get("is_live")
        or info.get("has_drm")
        or info.get("age_limit", 0) not in (0, None)
    ):
        raise Problem(unavailable)
    tracks = info.get("requested_formats") or [info]
    if not isinstance(tracks, list) or len(tracks) not in ((1,) if audio else (1, 2)):
        raise Problem(unavailable)
    urls = []
    for track in tracks:
        if (
            not isinstance(track, dict)
            or track.get("protocol") != "https"
            or track.get("has_drm")
        ):
            raise Problem(unavailable)
        url = track.get("url") or ""
        if not validate(url).hostname.endswith(".googlevideo.com"):
            raise Problem(unavailable)
        urls.append(url)
    return urls, " ".join(str(info.get("title") or "YouTube").split())[:140] + ".media"


async def resolve(link, q, audio):
    async with ytdlp.slots:
        code, out, err = await ytdlp.invoke(
            canonical(link),
            "^youtube$",
            ["--js-runtimes", "node", "-f", selection(q, audio)],
            "%(.{extractor_key,availability,is_live,age_limit,has_drm,protocol,url,requested_formats,title})j",
        )
    if code:
        if b"429" in err:
            raise Problem("YouTube временно ограничил запросы.")
        if b"sign in" in err.lower():
            raise Problem(
                "YouTube требует вход или подтверждение. Бот не может получить файл."
            )
        if any(
            reason in err.lower()
            for reason in (
                b"timed out",
                b"connection reset",
                b"temporary failure in name resolution",
            )
        ):
            raise TimeoutError
        raise Problem(unavailable)
    try:
        return parse(json.loads(out), audio)
    except ValueError:
        raise Problem(unavailable) from None
