"""Read an existing draft clip for Facebook review and publication."""

import base64
from contextlib import contextmanager
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import unquote, urlsplit

import requests

from selected_publish import videos
from social_api import SocialAPIError
from social_post import SocialPostError
from threads_api import public_video_url


_PUBLIC_HOSTS = {"video.twimg.com", "v.redd.it"}
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{8,512}={0,2}")
_MAX_BYTES = 20_000_000
_MAX_JPEG_BYTES = 300_000
_SAMPLE_POINTS = (0.10, 0.25, 0.40, 0.57, 0.70, 0.85, 0.975)


def _public_url(ref):
    try:
        url = public_video_url(ref)
    except SocialAPIError:
        return None
    return url if urlsplit(url).hostname in _PUBLIC_HOSTS else None


def video_ref(draft):
    """Select the first saved clip the review can fetch through a trusted host."""
    for ref in videos(draft or {}):
        if _public_url(ref) or _FILE_ID.fullmatch(ref):
            return ref
    return None


def public_preview_url(draft):
    return _public_url(video_ref(draft))


def _telegram_file(bot, ref):
    # Keep token-bearing URLs out of the UI, the model payload and error logs.
    token = bot.BOT_TOKEN
    if not isinstance(token, str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise SocialPostError("Бот не смог получить доступ к клипу в Telegram.")
    try:
        with bot.requests.get(f"https://api.telegram.org/bot{token}/getFile", params={"file_id": ref},
                              allow_redirects=False, timeout=(5, 8)) as response:
            data = response.json() if response.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        raise SocialPostError("Telegram не выдал файл клипа. Попробуй ещё раз.") from None
    result = data.get("result") if isinstance(data, dict) and data.get("ok") else None
    path = result.get("file_path") if isinstance(result, dict) else None
    if (not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", path)
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise SocialPostError("Telegram не выдал файл клипа. Попробуй ещё раз.")
    size = result.get("file_size")
    if type(size) is int and size > _MAX_BYTES:
        raise SocialPostError("Нужен клип размером до 20 МБ.")
    return f"https://api.telegram.org/file/bot{token}/{path}"


def _download(bot, url, path):
    deadline = monotonic() + 24
    total = 0
    try:
        with bot.requests.get(url, stream=True, allow_redirects=False, timeout=(5, 8)) as response:
            if response.status_code != 200:
                raise SocialPostError("Не удалось скачать клип.")
            declared_size = response.headers.get("Content-Length", "")
            if declared_size.isdecimal() and int(declared_size) > _MAX_BYTES:
                raise SocialPostError("Нужен клип размером до 20 МБ.")
            with path.open("wb") as output:
                for chunk in response.iter_content(chunk_size=65_536):
                    if monotonic() >= deadline:
                        raise SocialPostError("Клип загружается слишком долго. Попробуй ещё раз.")
                    total += len(chunk)
                    if total > _MAX_BYTES:
                        raise SocialPostError("Нужен клип размером до 20 МБ.")
                    output.write(chunk)
    except (requests.RequestException, OSError):
        raise SocialPostError("Не удалось скачать клип. Попробуй ещё раз.") from None
    with path.open("rb") as clip:
        header = clip.read(16)
    if (len(header) != 16 or header[4:8] != b"ftyp"
            or not 16 <= int.from_bytes(header[:4], "big") <= total):
        raise SocialPostError("Нужен файл MP4 или MOV с видео.")


def _ffmpeg():
    if executable := shutil.which("ffmpeg"):
        return executable
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        return get_ffmpeg_exe()
    except (ImportError, OSError, RuntimeError):
        raise SocialPostError("Сервис извлечения кадров пока недоступен.") from None


def _extract(path):
    command = [_ffmpeg(), "-hide_banner", "-nostdin", "-filter_threads", "1"]
    input_flags = ["-protocol_whitelist", "file,pipe", "-enable_drefs", "0", "-use_absolute_path", "0",
                   "-threads", "1", "-f", "mov", "-i", str(path)]
    try:
        # The bundled ffmpeg binary also reports duration when invoked without an output.
        probe = subprocess.run(command + input_flags, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=8)
        stamp = re.search(rb"Duration: (\d\d):(\d\d):(\d\d(?:\.\d+)?)", probe.stderr)
        if not stamp:
            raise SocialPostError("Не удалось определить длительность клипа.")
        hours, minutes, seconds = (float(value) for value in stamp.groups())
        duration = hours * 3600 + minutes * 60 + seconds
        if duration <= 0:
            raise SocialPostError("Клип оказался пустым.")
        times = sorted({int(duration * portion) for portion in _SAMPLE_POINTS})
        deadline = monotonic() + 32
        frames = []
        for second in times:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SocialPostError("Не удалось извлечь кадры вовремя. Попробуй более короткий клип.")
            frame = subprocess.run(command + ["-loglevel", "error", "-ss", str(second)] + input_flags +
                                   ["-map", "0:V:0", "-an", "-frames:v", "1",
                                    "-vf", "scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease",
                                    "-c:v", "mjpeg", "-threads", "1", "-q:v", "3", "-f", "image2pipe", "pipe:1"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=min(8, remaining))
            if frame.returncode == 0 and frame.stdout.startswith(b"\xff\xd8\xff") and len(frame.stdout) <= _MAX_JPEG_BYTES:
                encoded = base64.b64encode(frame.stdout).decode("ascii")
                frames.append({"time_seconds": second, "image_url": f"data:image/jpeg;base64,{encoded}"})
    except (OSError, subprocess.TimeoutExpired):
        raise SocialPostError("Не удалось извлечь кадры из клипа. Попробуй другой файл.") from None
    if not frames:
        raise SocialPostError("Не удалось прочитать ни одного кадра из клипа.")
    return frames


@contextmanager
def downloaded_clip(bot, ref):
    url = _public_url(ref)
    if (not url and not _FILE_ID.fullmatch(ref or "")
            or url and bot.BOT_TOKEN and bot.BOT_TOKEN in unquote(url)):
        raise SocialPostError("У черновика нет доступного MP4 или MOV.")
    url = url or _telegram_file(bot, ref)
    with TemporaryDirectory(prefix="facebook-clip-") as directory:
        path = Path(directory) / "clip.mp4"
        _download(bot, url, path)
        yield path


def sample_frames(bot, draft):
    with downloaded_clip(bot, video_ref(draft)) as path:
        return _extract(path)
