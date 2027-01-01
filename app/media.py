import asyncio
import json
import re
import shutil
import time
from urllib.parse import urljoin, urlsplit

import aiofiles
import aiohttp
import mutagen
from yarl import URL

from .progress import Rate
from .source import Problem, Resolver, api, validate

formats = ("mp3128", "mp3192", "mp3256", "mp3320", "m4a", "ogg", "wav", "flac", "orig")
limit_error = "Файл превышает лимит размера или остаток квоты."


def space(path, needed):
    if shutil.disk_usage(path).free < needed + 512 * 1024**2:
        raise Problem("На сервере недостаточно места.")


class TemporaryFailure(Problem):
    pass


class EmptyStream(Problem):
    pass


async def download(internal, url, path, cap, progress, meter, trusted):
    for attempt in range(2):
        before = meter["rx"]
        try:
            return await transfer(internal, url, path, cap, progress, meter, trusted)
        except (
            TemporaryFailure,
            aiohttp.ClientConnectionError,
            aiohttp.ClientPayloadError,
            asyncio.TimeoutError,
        ):
            if attempt or (meter["rx"] != before and not meter.get("resume")):
                raise
            await asyncio.sleep(1)


async def download_pair(session, tracks, paths, cap, progress, meter):
    """Both tracks share a byte cap but retry and detect empty streams independently."""
    rate = Rate(None)

    async def report(_):
        detail = rate.update(meter["rx"], time.monotonic())
        if detail:
            await progress("Скачивание видео и звука\n" + detail)

    tasks = [
        asyncio.create_task(
            download(
                session, link, path, cap, report, {"rx": 0, "shared": meter}, False
            )
        )
        for link, path in zip(tracks, paths, strict=True)
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


VIDEO_BLOCK = 2 * 1024**2


async def transfer(internal, url, path, cap, progress, meter, trusted):
    offset = meter.get("resume", 0)
    previous = meter["rx"] - offset
    if offset:
        url = meter["resume_url"]
        trusted = False
        if path.stat().st_size != offset:
            raise Problem("Размер временного файла изменился.")
    budget = meter.get("shared", meter)
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=Resolver(), use_dns_cache=False),
        auto_decompress=False,
        trust_env=False,
    ) as external:
        redirects = 0
        expected = meter.get("expected")
        rate = None
        ranged = meter.get("youtube_video", False) or budget.get("youtube_video", False)
        while redirects < 5:
            inside = trusted and url.startswith(api + "/tunnel?")
            if not inside:
                validate(url)
            session = internal if inside else external
            headers = {"Accept-Encoding": "identity"}
            if ranged and (urlsplit(url).hostname or "").endswith(".googlevideo.com"):
                headers["Range"] = f"bytes={offset}-{offset + VIDEO_BLOCK - 1}"
            elif offset:
                headers["Range"] = f"bytes={offset}-"
            if offset and meter.get("etag"):
                headers["If-Range"] = meter["etag"]
            async with session.get(
                URL(url, encoded=True) if url.isascii() and not inside else url,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=900, sock_read=45, connect=15),
                headers=headers,
            ) as r:
                if r.status in (301, 302, 303, 307, 308):
                    if offset:
                        raise Problem("Источник изменился во время передачи.")
                    redirects += 1
                    trusted = False
                    url = urljoin(url, r.headers.get("Location", ""))
                    validate(url)
                    continue
                if r.status in (500, 502, 503, 504):
                    raise TemporaryFailure(
                        "Источник временно недоступен. Повторите позже."
                    )
                if r.status in (401, 403, 429):
                    err = Problem(
                        "Площадка временно ограничила запросы."
                        if r.status == 429
                        else "Площадка не разрешила получить файл."
                    )
                    err.reason = f"http_{r.status}"
                    raise err
                if r.status in (404, 410):
                    raise Problem("Файл удалён или не найден.")
                if r.content_type.startswith("text/"):
                    raise Problem("Контент недоступен.")
                if r.status == 206 and "Range" in headers:
                    match = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", "")
                    )
                    if not match:
                        raise Problem("Некорректная часть видео.")
                    start, end, total = map(int, match.groups())
                    if (
                        start != offset
                        or end
                        != (
                            total
                            if headers["Range"].endswith("-")
                            else min(offset + VIDEO_BLOCK, total)
                        )
                        - 1
                        or total <= offset
                        or expected not in (None, total)
                    ):
                        raise Problem("Нарушена последовательность частей видео.")
                    expected = total
                elif r.status == 200 and not offset:
                    total = r.content_length
                else:
                    raise Problem("Контент недоступен.")
                etag = r.headers.get("ETag", "")
                if offset and meter.get("etag") and etag != meter["etag"]:
                    raise Problem("Источник изменился во время передачи.")
                resumable = (
                    not inside
                    and total
                    and (
                        r.status == 206
                        or (
                            etag.startswith('"')
                            and r.headers.get("Accept-Ranges") == "bytes"
                        )
                    )
                )
                if total and budget["rx"] + total - offset > cap:
                    raise Problem(limit_error)
                if rate is None:
                    rate = Rate(total)
                async with aiofiles.open(path, "ab" if offset else "wb") as out:
                    async for chunk in r.content.iter_chunked(min(131072, cap + 1)):
                        meter["rx"] += len(chunk)
                        n = meter["rx"]
                        if budget is not meter:
                            budget["rx"] += len(chunk)
                        if budget["rx"] > cap:
                            raise Problem(limit_error)
                        space(path, len(chunk))
                        await out.write(chunk)
                        if resumable and n - previous < total:
                            meter.update(
                                resume=n - previous,
                                resume_url=url,
                                expected=total,
                                etag=etag if etag.startswith('"') else "",
                            )
                        else:
                            meter.pop("resume", None)
                        detail = rate.update(n - previous, time.monotonic())
                        if detail:
                            await progress(
                                ("Аудиодорожка" if previous else "Скачивание")
                                + "\n"
                                + detail
                            )
                if expected is not None:
                    offset = meter["rx"] - previous
                    if offset != end + 1:
                        raise TemporaryFailure("Получена неполная часть видео.")
                    if offset < expected:
                        continue
                if meter["rx"] == previous:
                    raise EmptyStream("Источник вернул пустой файл. Попробуйте позже.")
                for k in ("resume", "expected", "resume_url", "etag"):
                    meter.pop(k, None)
                return
    raise Problem("Слишком много перенаправлений.")


safe = [
    "-v",
    "error",
    "-max_alloc",
    "67108864",
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,ogg,mp3,flac,wav,aac",
]


async def execute(*args):
    p = await asyncio.create_subprocess_exec(
        *map(str, args),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(900):
            out = await p.stdout.read(1048577)
            while len(out) <= 1048576:
                chunk = await p.stdout.read(65536)
                if not chunk:
                    break
                out += chunk
            if len(out) > 1048576 or await p.wait():
                raise Problem(
                    "Не удалось прочитать медиафайл."
                    if args[0] == "ffprobe"
                    else "FFmpeg не смог обработать файл."
                )
            return out
    finally:
        if p.returncode is None:
            p.kill()
            await p.communicate()


async def probe(path):
    data = json.loads(
        await execute(
            "ffprobe",
            *safe,
            "-show_entries",
            "stream=codec_type,codec_name,width,height:stream_disposition=attached_pic:format=duration:format_tags=title,artist,album",
            "-of",
            "json",
            path,
        )
    )
    streams = data.get("streams", [])
    video = next(
        (
            x
            for x in streams
            if x["codec_type"] == "video"
            and not x.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio = next((x["codec_name"] for x in streams if x["codec_type"] == "audio"), None)
    return (
        video,
        audio,
        data.get("format", {}),
        any(s.get("disposition", {}).get("attached_pic") for s in streams),
    )


def tags(path, title):
    if not title or path.suffix not in (".m4a", ".mp3", ".flac", ".ogg"):
        return
    f = mutagen.File(path, easy=True)
    if f is not None and not f.get("title"):
        f["title"] = [title]
        f.save()


async def verify_samples(path, duration, video, audio):
    # Decode both ends of long recordings without a second full transcode.
    for offset in [0, duration - 1.0] if duration > 2 else [0]:
        args = ["ffmpeg", "-nostdin", *safe, "-xerror", "-threads", "1"]
        if offset:
            args.extend(["-ss", f"{offset:.3f}"])
        args.extend(["-i", path, "-t", "1" if duration > 2 else "2"])
        if video:
            args.extend(["-map", "0:V:0"])
        if audio:
            args.extend(["-map", "0:a:0"])
        try:
            async with asyncio.timeout(18):
                await execute(
                    *args,
                    "-threads",
                    "1",
                    "-abort_on",
                    "empty_output",
                    "-f",
                    "null",
                    "-",
                )
        except (Problem, TimeoutError) as exc:
            raise Problem(
                "Не удалось декодировать файл. Выбери другой формат."
            ) from exc


async def process(src, fmt, q, cap, title, *, audio_src=None, clip=None):
    v, a, meta, cover = await probe(src)
    args = [
        "ffmpeg",
        "-nostdin",
        "-y",
        *safe,
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-i",
        src,
    ]
    duration = float(meta.get("duration") or 0)
    if clip:
        start, end = clip
        if start >= end or start < 0 or (duration and start >= duration):
            raise Problem("Фрагмент за пределами записи.")
        duration = (min(end, duration) if duration else end) - start
        args[-2:-2] = ["-ss", str(start)]
    if fmt == "video":
        if not v:
            raise Problem("Видеодорожка не найдена.")
        ext = "mp4"
        if audio_src is not None:
            _, a, _, _ = await probe(audio_src)
            if not a:
                raise Problem("Нет звука во второй дорожке.")
            args += [
                *safe,
                "-threads",
                "1",
                *(["-ss", str(start)] if clip else []),
                "-i",
                audio_src,
            ]
        args += [
            "-map",
            "0:V:0",
            "-map",
            "1:a:0" if audio_src is not None else "0:a:0?",
        ]
        w, h = v["width"], v["height"]
        if clip or min(w, h) > q or v["codec_name"] != "h264":
            args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
            if min(w, h) > q:
                args += ["-vf", f"scale=-2:{q}" if w >= h else f"scale={q}:-2"]
        else:
            args += ["-c:v", "copy"]
        args += [
            "-c:a",
            "copy" if a == "aac" and not clip else "aac",
            "-movflags",
            "+faststart",
        ]
    else:
        if not a:
            raise Problem("Аудиодорожка отсутствует.")
        if fmt.startswith("mp3"):
            estimate = duration * int(fmt[3:]) * 125
            if estimate > cap * 1.01:
                fit = next(
                    (
                        k
                        for k in (320, 256, 192, 128)
                        if duration * k * 125 < cap * 0.98
                    ),
                    None,
                )
                hint = (
                    f"Попробуйте MP3 · {fit} кбит/с."
                    if fit
                    else "Выберите более короткую запись."
                )
                raise Problem(
                    f"MP3 займёт около {estimate / 2**20:.1f} МиБ. Доступно {cap / 2**20:.1f} МиБ. "
                    + hint
                )
        args += ["-map", "0:a:0"]
        if fmt == "orig":
            ext = {
                "aac": "m4a",
                "mp3": "mp3",
                "opus": "ogg",
                "vorbis": "ogg",
                "flac": "flac",
                "alac": "m4a",
            }.get(a, "mka")
            args += ["-c:a", "copy"]
        elif fmt.startswith("mp3"):
            ext = "mp3"
            args += ["-c:a", "libmp3lame", "-b:a", fmt[3:] + "k"]
        else:
            ext = fmt
            args += [
                "-c:a",
                {
                    "ogg": "copy" if a == "vorbis" else "libvorbis",
                    "m4a": "copy" if a == "aac" else "aac",
                    "wav": "copy" if a == "pcm_s16le" else "pcm_s16le",
                    "flac": "copy" if a == "flac" else "flac",
                }[fmt],
            ]
        if cover and ext in ("mp3", "m4a", "flac"):
            args += [
                "-map",
                "0:v:0" if not v else "0:v:1?",
                "-c:v",
                "copy",
                "-disposition:v:0",
                "attached_pic",
            ]
    if clip:
        args += ["-t", str(duration)]
    out = src.with_name("media." + ext)
    await execute(*args, "-map_metadata", "0", "-threads", "1", "-fs", cap + 1, out)
    if out.stat().st_size > cap:
        raise Problem(limit_error)
    try:
        await asyncio.to_thread(tags, out, title)
    except (ValueError, TypeError, mutagen.MutagenError):
        pass
    video, audio, info, _ = await probe(out)
    if out.stat().st_size > cap:
        raise Problem(limit_error)
    if (
        fmt == "video"
        and (not video or min(video["width"], video["height"]) > q)
        or a
        and not audio
    ):
        raise Problem("Не удалось проверить результат FFmpeg.")
    if float(info.get("duration", 0)) + 2 < duration:
        raise Problem(limit_error)
    await verify_samples(out, float(info.get("duration") or 0), video, audio)
    return out, info
