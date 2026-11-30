"""
Кросспостинг постов Telegram-канала в Discord и VK.

Переменные окружения (все необязательные — без них сервис просто пропускается):
  DISCORD_WEBHOOK_URL — вебхук канала Discord
  VK_TOKEN            — ПОЛЬЗОВАТЕЛЬСКИЙ токен админа группы (права: wall, photos,
                        video, offline); как получить — HANDOFF.md, «ВАЖНО про VK»
  VK_GROUP_ID         — числовой id группы VK (без минуса)
  VK_COMMUNITY_TOKEN  — ключ СООБЩЕСТВА (права: сообщения, фотографии) — только
                        для кнопки «📌 В беседу VK», см. send_to_vk_chat
  VK_CHAT_PEER_ID     — в какую беседу писать (по умолчанию 2000000001,
                        «FPS Girls Chat»)

Стоп-тег #nocross в тексте поста отменяет кросспостинг.
Все ошибки логируются, но никогда не роняют основной цикл бота.
"""

import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

import article
import discord_language

VK_API = "https://api.vk.com/method"
# Без превью ссылок: Discord сам рисует карточку под каждой ссылкой в тексте
# (ссылка на канал Telegram давала карточку «FPS Girls Channel» с его описанием).
# Флаг SUPPRESS_EMBEDS убирает карточки ссылок; фото и видео-файлы остаются.
DISCORD_FLAGS = 1 << 2  # SUPPRESS_EMBEDS, владелец попросил 27.10.2026
VK_V = "5.199"

# Теги из структуры сообщества (Google-таблица владельца): в VK они
# локальные — #Tag@fpsgirls; в Telegram/Discord суффикс не нужен.
VK_LOCAL_TAGS = {
    # категории
    "admin", "art", "clip", "cosplay", "don", "design", "event",
    "happybirthday", "happynewyear", "interview", "mislipozitivno", "mem",
    "music", "news", "originalcontent", "pagippechalka", "poleznosti",
    "prazdniki", "predlojka", "streamer", "tournament", "vote",
    # игры
    "eft_arena", "tarkovarena", "escapefromtarkov", "tarkov",
    "r6", "rainbowsixsiege", "cs", "cs2", "valorant", "apex",
    # бренд
    "fpsgirls", "womeninesports",
}


def apply_text_links(text, entities, fmt):
    """Вшивает скрытые гиперссылки Telegram (entities type=text_link) в текст.
    fmt='markdown' → [якорь](url) для Discord; fmt='plain' → «якорь (url)» для VK.
    Смещения entities — в UTF-16 code units (эмодзи занимают 2), поэтому режем
    текст в кодировке utf-16-le."""
    links = [e for e in (entities or [])
             if e.get("type") == "text_link" and e.get("url")]
    if not text or not links:
        return text or ""
    b = text.encode("utf-16-le")
    out, pos = [], 0
    for e in sorted(links, key=lambda e: e.get("offset", 0)):
        off, ln = e["offset"] * 2, e["length"] * 2
        if off < pos:  # перекрывающиеся entities не трогаем
            continue
        anchor = b[off:off + ln].decode("utf-16-le")
        out.append(b[pos:off].decode("utf-16-le"))
        if fmt == "markdown":
            out.append(f"[{anchor}]({e['url']})")
        else:
            out.append(f"{anchor} ({e['url']})")
        pos = off + ln
    out.append(b[pos:].decode("utf-16-le"))
    return "".join(out)


def adapt_text_for_vk(text):
    """#News → #News@fpsgirls для тегов из структуры сообщества."""
    def repl(m):
        tag = m.group(1)
        if tag.lower() in VK_LOCAL_TAGS:
            return f"#{tag}@fpsgirls"
        return m.group(0)
    return re.sub(r"#(\w+)(?!@)", repl, text or "")


def _log(msg):
    print(f"  🔁 crosspost: {msg}")


def _download(url, timeout=20):
    # без User-Agent часть хостов (Pinterest, DeviantArt) отвечает 403
    r = requests.get(url, timeout=timeout,
                     headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.content


# ── Сжатие видео ──────────────────────────────────────────────────────────────

def _ffmpeg_exe():
    # imageio-ffmpeg приносит статический ffmpeg через pip — apt на Railway не нужен
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except Exception as e:
        _log(f"ffmpeg недоступен ({e}) — сжатие видео пропускаю")
        return None


def _video_duration(exe, path, input_flags=()):
    # у imageio-ffmpeg нет ffprobe — длительность берём из вывода ffmpeg -i
    p = subprocess.run([exe, "-hide_banner", "-nostdin", *input_flags, "-i", path],
                       capture_output=True, text=True, errors="replace", timeout=60)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr or "")
    if not m:
        return 0
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def compress_video_file(exe, src, dst, target_bytes, *, mp4_only=False):
    """Encode the entire clip and verify the actual output size."""
    input_flags = ("-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0",
                   "-use_absolute_path", "0", "-threads", "2") if mp4_only else ()
    dur = _video_duration(exe, src, input_flags)
    if not dur:
        _log("сжатие: не удалось определить длительность видео")
        return False
    audio_k = 96
    for factor in (0.90, 0.72):  # вторая попытка с запасом, если первая не влезла
        video_k = int(target_bytes * 8 / dur / 1000 * factor) - audio_k
        if mp4_only:
            video_k = min(video_k, 6000)
        if video_k < 120:
            _log(f"сжатие: видео слишком длинное ({int(dur)} с) для лимита "
                 f"{target_bytes // 1_000_000} МБ — качество будет кашей, пропускаю")
            return False
        result = subprocess.run(
            [exe, "-y", "-nostdin", "-loglevel", "error", *input_flags, "-i", src,
             "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-threads", "2",
             "-vf", "scale=-2:'max(2,trunc(min(720,ih)/2)*2)'",
             *(["-pix_fmt", "yuv420p"] if mp4_only else []),
             "-c:v", "libx264", "-preset", "veryfast",
             "-b:v", f"{video_k}k", "-maxrate", f"{video_k}k",
             "-bufsize", f"{video_k * 2}k",
             "-c:a", "aac", "-b:a", f"{audio_k}k",
             "-movflags", "+faststart", dst],
            capture_output=True, timeout=300)
        if result.returncode == 0 and os.path.exists(dst) and 0 < os.path.getsize(dst) <= target_bytes:
            return True
    _log("сжатие: не удалось уложиться в лимит")
    return False


def compress_video(data, target_bytes):
    """Пережимает видео под target_bytes (H.264 ≤720p, битрейт из длительности).
    Возвращает новые байты или None, если не удалось/не имеет смысла."""
    exe = _ffmpeg_exe()
    if not exe:
        return None
    tmp = tempfile.mkdtemp(prefix="crosspost_")
    src, dst = os.path.join(tmp, "in.mp4"), os.path.join(tmp, "out.mp4")
    try:
        with open(src, "wb") as f:
            f.write(data)
        if compress_video_file(exe, src, dst, target_bytes):
            with open(dst, "rb") as f:
                return f.read()
        return None
    except Exception as e:
        _log(f"сжатие видео: {e}")
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── Discord ───────────────────────────────────────────────────────────────────

def _result(ok, why="", **extra):
    """Итог отправки: ok=True отправлено, False ошибка, None не настроено.
    extra — адрес копии (message_id/post_id), он нужен, чтобы потом её править."""
    res = {"ok": ok, "why": why}
    res.update(extra)
    return res


def send_to_discord(text, photo_urls=(), video_urls=(), post_url="", videos_skipped=0,
                    entities=(), *, require_photos=False, before_publish=None):
    """Возвращает результат через _result: вызывающий код должен показывать
    владельцу настоящий итог, а не «готово» вслепую."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        _log("discord: DISCORD_WEBHOOK_URL не задан — пропускаю")
        return _result(None, "DISCORD_WEBHOOK_URL не задан", publication_attempted=False)
    if "discord.com/api/webhooks/" not in webhook:
        _log("discord: DISCORD_WEBHOOK_URL не похож на вебхук")
        return _result(False, "DISCORD_WEBHOOK_URL не похож на вебхук", publication_attempted=False)
    publication_attempted = False
    try:
        options = {}
        url = webhook + ("&" if "?" in webhook else "?") + "wait=true"
        if before_publish:
            parsed = urlsplit(webhook)
            if (parsed.scheme != "https" or parsed.hostname != "discord.com" or parsed.port not in (None, 443)
                    or parsed.username or parsed.password or not parsed.path.startswith("/api/webhooks/")):
                return _result(False, "адрес вебхука Discord не подтверждён", publication_attempted=False)
            query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "wait"]
            url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode([*query, ("wait", "true")]), ""))
            options["allow_redirects"] = False
        # медиа загружаем файлами, а не ссылками: ссылки Telegram содержат
        # токен бота, их нельзя отдавать наружу.
        # Лимит Discord — на ВЕСЬ запрос (все файлы вместе), а не на каждый файл;
        # у буст-серверов лимит выше — поднимается через DISCORD_MAX_UPLOAD_MB.
        budget = int(float(os.environ.get("DISCORD_MAX_UPLOAD_MB", "10")) * 1_000_000) - 600_000
        files, total, idx = {}, 0, 0
        video_dropped = videos_skipped > 0
        photos = list(photo_urls)
        for url in photos[:10]:
            try:
                data = _download(url)
            except Exception as e:
                _log(f"discord: фото не скачалось: {type(e).__name__}")
                continue
            if total + len(data) > budget:
                _log("discord: фото не влезает в лимит запроса — пропускаю")
                continue
            files[f"files[{idx}]"] = (f"photo{idx}.jpg", data)
            total += len(data)
            idx += 1
        if require_photos and idx != len(photos):
            return _result(False, "не удалось прикрепить выбранное фото", publication_attempted=False)
        for url in list(video_urls)[:3]:
            try:
                data = _download(url, timeout=120)
            except Exception as e:
                _log(f"discord: видео не скачалось: {type(e).__name__}")
                video_dropped = True
                continue
            free = budget - total
            if len(data) > free:
                _log(f"discord: видео {len(data)//1_000_000} МБ не влезает в лимит запроса "
                     f"(свободно {free//1_000_000} МБ) — пробую сжать")
                packed = compress_video(data, free) if free > 1_500_000 else None
                if not packed:
                    _log("discord: видео уйдёт ссылкой")
                    video_dropped = True
                    continue
                data = packed
            files[f"files[{idx}]"] = (f"video{idx}.mp4", data)
            total += len(data)
            idx += 1
        content = discord_language.english(apply_text_links(text, entities, "markdown"))[:1900]
        if video_dropped and post_url:
            content = (content + f"\n🎬 Video: {post_url}").strip()
        if not content and not files:
            return _result(None, "нечего отправлять", publication_attempted=False)
        # wait=true — Discord вернёт созданное сообщение с его id: без него
        # потом нечего править по кнопке «Обновить»
        if before_publish:
            before_publish()
        publication_attempted = True
        if files:
            r = requests.post(url, data={"payload_json": json.dumps({"content": content,
                                                                 "flags": DISCORD_FLAGS})},
                              files=files, timeout=120, **options)
            if not require_photos and r.status_code in (400, 413):
                # не оставляем Discord совсем без поста: повторяем текстом со ссылкой
                _log(f"discord HTTP {r.status_code}: {r.text[:200]} — повторяю без файлов")
                fallback = content or post_url
                if not fallback:
                    return _result(False, f"HTTP {r.status_code}")
                r = requests.post(url, json={"content": fallback, "flags": DISCORD_FLAGS}, timeout=30, **options)
        else:
            r = requests.post(url, json={"content": content, "flags": DISCORD_FLAGS}, timeout=30, **options)
        if r.status_code >= 300:
            _log(f"discord HTTP {r.status_code}")
            return _result(False, f"HTTP {r.status_code}", rejected=(r.status_code in (400, 401, 403, 404, 413, 422, 429)))
        try:
            mid = (r.json() or {}).get("id")
        except ValueError:
            mid = None
        _log(f"discord ✅{' (id ' + str(mid) + ')' if mid else ''}")
        return _result(True, "", message_id=mid)
    except Exception as e:
        _log(f"discord: {type(e).__name__}")
        return _result(False, "Discord не подтвердил отправку" if publication_attempted else "подготовка Discord остановлена",
                       publication_attempted=publication_attempted)


def edit_in_discord(message_id, text, entities=(), markdown=False):
    """Правит уже отправленное сообщение вебхука (кнопка «Обновить»)."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook or not message_id:
        return _result(None, "нет вебхука или id сообщения")
    try:
        content = discord_language.english(apply_text_links(text, entities, "markdown"))[:1900]
        base = webhook.split("?")[0].rstrip("/")
        r = requests.patch(f"{base}/messages/{message_id}",
                           json={"content": content, "flags": DISCORD_FLAGS}, timeout=30)
        if r.status_code >= 300:
            _log(f"discord edit HTTP {r.status_code}: {r.text[:200]}")
            return _result(False, f"HTTP {r.status_code}")
        _log("discord обновлён ✅")
        return _result(True, "", message_id=message_id)
    except Exception as e:
        _log(f"discord edit: {e}")
        return _result(False, str(e)[:200])


def replace_photo_in_discord(message_id, photo_url):
    """Меняет вложения сообщения вебхука на одну новую картинку (/replace).
    Текст не трогаем: поле content не передаём, Discord оставит его как было.
    В attachments перечислен только новый файл — старые Discord уберёт сам."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook or not message_id:
        return _result(None, "нет вебхука или id сообщения")
    try:
        data = _download(photo_url)
        base = webhook.split("?")[0].rstrip("/")
        payload = {"attachments": [{"id": 0, "filename": "photo0.jpg"}]}
        r = requests.patch(f"{base}/messages/{message_id}",
                           data={"payload_json": json.dumps(payload)},
                           files={"files[0]": ("photo0.jpg", data)}, timeout=120)
        if r.status_code >= 300:
            _log(f"discord replace HTTP {r.status_code}: {r.text[:200]}")
            return _result(False, f"HTTP {r.status_code}")
        _log("discord: картинка заменена ✅")
        return _result(True, "", message_id=message_id)
    except Exception as e:
        _log(f"discord replace: {e}")
        return _result(False, str(e)[:200])


# ── VK ────────────────────────────────────────────────────────────────────────

class VkFloodControl(RuntimeError):
    """ВК ограничил частоту запросов для токена (error_code 9)."""


# Когда ВК включает «Flood control», он отбивает ЛЮБЫЕ запросы с этим токеном,
# даже чтение (проверено 18.09.2026: users.get и wall.get тоже давали ошибку 9).
# Повторы только продлевают блокировку — раньше бот на каждое фото делал по три
# попытки, и галерея из 10 картинок превращалась в десятки запросов. Поэтому
# после первой такой ошибки ВК-часть встаёт на паузу, а посты идут в Discord.
VK_FLOOD_COOLDOWN = 6 * 3600
_vk_blocked_until = [0.0]
# Кросспост идёт в своём потоке, а /sync и кнопка «Обновить» — в потоках команд:
# без замка два потока могли одновременно поймать флуд и прислать владельцу
# два одинаковых предупреждения, заодно продлив паузу.
_vk_pause_lock = threading.Lock()
# Кто сообщит владельцу о начале блокировки — основной бот ставит сюда tg_send
on_vk_blocked = None


def _vk_pause_left():
    """Сколько минут ещё длится пауза ВК (0 — паузы нет). Округление вверх:
    при остатке меньше минуты пауза ещё идёт, иначе бот вернулся бы в ВК раньше."""
    left = _vk_blocked_until[0] - time.time()
    return math.ceil(left / 60) if left > 0 else 0


def _vk_start_pause(error):
    with _vk_pause_lock:
        if _vk_blocked_until[0] > time.time():
            _log(f"vk: {error} — пауза уже идёт")
            return  # уже на паузе: не продлеваем и не шлём второе сообщение
        _vk_blocked_until[0] = time.time() + VK_FLOOD_COOLDOWN
    hours = VK_FLOOD_COOLDOWN // 3600
    _log(f"vk: {error} — ставлю ВК на паузу на {hours} ч")
    if on_vk_blocked:
        try:
            # /recross тут не советуем: он пересылает пост и в Discord, где копия
            # уже есть (вышел бы дубль), и работает только для черновиков бота
            on_vk_blocked(
                "⚠️ ВКонтакте ограничил частоту запросов для токена бота (Flood control).\n"
                f"Кросспост в ВК на паузе {hours} ч, посты продолжают уходить в Discord, "
                "после паузы ВК включится сам. Посты, вышедшие за это время, в ВК не попадут — "
                "их нужно будет перенести вручную.\n"
                "Если ВК не оживёт за сутки — пересоздай VK_TOKEN (ссылка в HANDOFF.md)."
            )
        except Exception as e:
            _log(f"vk: не смогла сообщить о паузе: {e}")


def _vk(method, **params):
    params["access_token"] = os.environ.get("VK_TOKEN", "")
    params["v"] = VK_V
    r = requests.post(f"{VK_API}/{method}", data=params, timeout=30)
    data = r.json()
    if "error" in data:
        err = data["error"]
        if isinstance(err, dict) and err.get("error_code") == 9:
            raise VkFloodControl(f"{method}: Flood control")
        raise RuntimeError(f"{method}: {err.get('error_msg', err) if isinstance(err, dict) else err}")
    return data["response"]


def _vk_upload_photo_once(group_id, data, upload_url=None):
    upload_url = upload_url or _vk("photos.getWallUploadServer", group_id=group_id)["upload_url"]
    up = requests.post(upload_url,
                       files={"photo": ("photo.jpg", data)},
                       timeout=60).json()
    # сервер загрузки VK иногда отвечает пустым photo="[]" — это повод для ретрая
    if not up.get("photo") or up.get("photo") == "[]":
        raise RuntimeError(f"пустой ответ сервера загрузки: {str(up)[:120]}")
    saved = _vk("photos.saveWallPhoto", group_id=group_id,
                photo=up["photo"], server=up["server"], hash=up["hash"])[0]
    return f"photo{saved['owner_id']}_{saved['id']}"


def _vk_upload_photos(group_id, photo_urls):
    attachments = []
    # Один адрес загрузки на весь пост: раньше его запрашивали на каждое фото,
    # и галерея из 10 картинок давала лишние 10 запросов к ВК.
    upload_url = None
    for url in list(photo_urls)[:10]:
        try:
            data = _download(url)
        except Exception as e:
            _log(f"vk: фото не скачалось: {type(e).__name__}")
            continue
        for attempt in range(3):
            try:
                if upload_url is None:
                    upload_url = _vk("photos.getWallUploadServer", group_id=group_id)["upload_url"]
                attachments.append(_vk_upload_photo_once(group_id, data, upload_url))
                break
            except VkFloodControl:
                raise  # повтор при флуд-контроле только продлевает блокировку
            except Exception as e:
                upload_url = None  # адрес мог протухнуть — на повторе возьмём новый
                if attempt == 2:
                    _log(f"vk: фото не загрузилось после 3 попыток: {type(e).__name__}")
                else:
                    time.sleep(1.5)
    return attachments


def _vk_video_title(text, index, count):
    """Use the approved post's headline or opening sentence as the VK Video name."""
    title = "Клип FPS Girls"
    for line in article.plain(text or "").splitlines():
        line = re.sub(r"(?:https?://|www\.|\bt\.me/)\S+", "", line, flags=re.I)
        line = line.strip()
        if (not line or re.fullmatch(r"(?:#\w+(?:@\w+)?\s*)+", line)
                or re.match(r"^(?:источник|source|FPS Girls)\s*(?:[:·|]|$)", line, re.I)):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"(?<!\w)#(\w+)(?:@\w+)?", r"\1", line)
        if any(ch.isalnum() for ch in line):
            title = re.split(r"(?<=[.!?])\s+", " ".join(line.split()), maxsplit=1)[0].rstrip(".") or title
            break
    suffix = f" · {index}/{count}" if count > 1 else ""
    limit = 100 - len(suffix)
    if len(title) > limit:
        prefix = title[:limit - 1]
        title = (prefix if title[limit - 1].isspace() else prefix.rpartition(" ")[0] or prefix).rstrip() + "…"
    return title + suffix


def _vk_upload_video(group_id, url, title):
    # Нужно право «Видео» у пользовательского токена владельца.
    data = _download(url, timeout=120)
    if not data:
        raise RuntimeError("пустой видеофайл")
    resp = _vk("video.save", group_id=group_id, name=title)
    response = requests.post(resp["upload_url"],
                             files={"video_file": ("video.mp4", data)}, timeout=300)
    response.raise_for_status()
    up = response.json()
    if not isinstance(up, dict) or "error" in up or str(up.get("video_id")) != str(resp["video_id"]):
        raise RuntimeError("сервер VK не подтвердил загрузку видео")
    return f"video{resp['owner_id']}_{resp['video_id']}"


def send_to_vk(text, photo_urls=(), video_urls=(), post_url="", videos_skipped=0,
               entities=(), *, require_video=False, require_photos=False, before_publish=None):
    """Возвращает результат через _result — см. send_to_discord."""
    token = os.environ.get("VK_TOKEN", "")
    group_id = os.environ.get("VK_GROUP_ID", "").lstrip("-")
    if not token or not group_id:
        _log("vk: VK_TOKEN/VK_GROUP_ID не заданы — пропускаю")
        return _result(None, "VK_TOKEN/VK_GROUP_ID не заданы", publication_attempted=False)
    left = _vk_pause_left()
    if left:
        _log(f"vk: пауза после Flood control, ещё ~{left} мин — пропускаю")
        return _result(False, f"ВК ограничил частоту запросов, пауза ещё ~{left} мин", publication_attempted=False)
    publication_attempted = False
    try:
        video_urls = list(video_urls)
        if require_video and (not video_urls or len(video_urls) > 3 or videos_skipped):
            return _result(False, "неполный набор видео", publication_attempted=False)
        attachments = _vk_upload_photos(group_id, photo_urls)
        if require_photos and len(attachments) != len(photo_urls):
            return _result(False, "не удалось прикрепить выбранное фото", publication_attempted=False)
        video_dropped = videos_skipped > 0
        clips = video_urls[:3]
        for index, url in enumerate(clips, 1):
            try:
                attachments.append(_vk_upload_video(group_id, url, _vk_video_title(text, index, len(clips))))
            except VkFloodControl:
                raise
            except Exception as e:
                video_dropped = True
                # Download errors can contain a Telegram URL with the bot token.
                msg = type(e).__name__
                _log(f"vk: видео не загрузилось: {msg}")
                if require_video:
                    return _result(False, "видео не загрузилось", publication_attempted=False)
        message = adapt_text_for_vk(apply_text_links(text, entities, "plain"))
        if video_dropped and post_url:
            message = (message + f"\n🎬 Видео: {post_url}").strip()
        if not (message or attachments):
            return _result(None, "нечего отправлять")
        if before_publish:
            before_publish()
        publication_attempted = True
        resp = _vk("wall.post", owner_id=f"-{group_id}", from_group=1,
                   message=message, attachments=",".join(attachments))
        post_id = (resp or {}).get("post_id")
        _log(f"vk ✅{' (запись ' + str(post_id) + ')' if post_id else ''}")
        # attachments храним: wall.edit без них удалит вложения из записи
        return _result(True, "", post_id=post_id, attachments=attachments)
    except VkFloodControl as e:
        _vk_start_pause(e)
        return _result(False, "ВК ограничил частоту запросов (Flood control)",
                       publication_attempted=publication_attempted)
    except Exception as e:
        if require_video and not publication_attempted:
            _log(f"vk: подготовка видео остановлена: {type(e).__name__}")
            return _result(False, "подготовка видео остановлена", publication_attempted=False)
        _log(f"vk: {e}")
        return _result(False, str(e)[:200], publication_attempted=publication_attempted)


def edit_in_vk(post_id, text, attachments=(), entities=(), markdown=False):
    """Правит уже опубликованную запись на стене (кнопка «Обновить»)."""
    group_id = os.environ.get("VK_GROUP_ID", "").lstrip("-")
    if not os.environ.get("VK_TOKEN") or not group_id or not post_id:
        return _result(None, "нет токена VK или номера записи")
    left = _vk_pause_left()
    if left:
        return _result(False, f"ВК ограничил частоту запросов, пауза ещё ~{left} мин")
    try:
        message = adapt_text_for_vk(apply_text_links(text, entities, "plain"))
        if markdown:
            message = adapt_text_for_vk(article.md_links_to_plain(text))
        # вложения передаём заново: без них wall.edit вычистит их из записи
        _vk("wall.edit", owner_id=f"-{group_id}", post_id=post_id,
            message=message, attachments=",".join(attachments or []))
        _log("vk обновлён ✅")
        return _result(True, "", post_id=post_id, attachments=list(attachments or []))
    except VkFloodControl as e:
        _vk_start_pause(e)
        return _result(False, "ВК ограничил частоту запросов (Flood control)")
    except Exception as e:
        _log(f"vk edit: {e}")
        return _result(False, str(e)[:200])


def replace_photo_in_vk(post_id, photo_url):
    """Меняет вложения записи на одну новую картинку (/replace).
    Текст берём из самой записи (wall.getById): wall.edit без message стёр бы
    его, а в ВК он уже свой — с тегами @fpsgirls и ссылками в скобках."""
    group_id = os.environ.get("VK_GROUP_ID", "").lstrip("-")
    if not os.environ.get("VK_TOKEN") or not group_id or not post_id:
        return _result(None, "нет токена VK или номера записи")
    left = _vk_pause_left()
    if left:
        return _result(False, f"ВК ограничил частоту запросов, пауза ещё ~{left} мин")
    try:
        resp = _vk("wall.getById", posts=f"-{group_id}_{post_id}")
        items = resp.get("items") if isinstance(resp, dict) else resp
        if not items:
            return _result(False, "запись не нашлась в ВК")
        attachments = _vk_upload_photos(group_id, [photo_url])
        if not attachments:
            return _result(False, "картинка не загрузилась в ВК")
        _vk("wall.edit", owner_id=f"-{group_id}", post_id=post_id,
            message=items[0].get("text") or "", attachments=",".join(attachments))
        _log("vk: картинка заменена ✅")
        return _result(True, "", post_id=post_id, attachments=attachments)
    except VkFloodControl as e:
        _vk_start_pause(e)
        return _result(False, "ВК ограничил частоту запросов (Flood control)")
    except Exception as e:
        _log(f"vk replace: {e}")
        return _result(False, str(e)[:200])


# ── Беседа VK ─────────────────────────────────────────────────────────────────
# Практичные новости (набор в команды, регистрации) владелец хочет давать
# отдельно от стены. Лучше всего подошёл бы канал сообщества в мессенджере, но
# API к каналам у ВК нет (проверено 27.10.2026: на dev.vk.com таких методов нет,
# ключ сообщества канал не видит, только беседы). Поэтому пишем в беседу
# сообщества: messages.send ключом сообщества. Ключ отдельный от VK_TOKEN —
# пользовательскому токену ВК право на сообщения не даёт.
VK_CHAT_PEER_DEFAULT = "2000000001"   # «FPS Girls Chat», 68 участников на 27.10
VK_MESSAGE_LIMIT = 4000               # у ВК 4096 символов, оставляем запас


def _vk_group(method, **params):
    params["access_token"] = os.environ.get("VK_COMMUNITY_TOKEN", "").strip()
    params["v"] = VK_V
    r = requests.post(f"{VK_API}/{method}", data=params, timeout=30)
    data = r.json()
    if "error" in data:
        err = data["error"]
        raise RuntimeError(f"{method}: {err.get('error_msg', err) if isinstance(err, dict) else err}")
    return data["response"]


def _vk_chat_photo(data, upload_url):
    up = requests.post(upload_url, files={"photo": ("photo.jpg", data)}, timeout=60).json()
    if not up.get("photo") or up.get("photo") == "[]":
        raise RuntimeError(f"пустой ответ сервера загрузки: {str(up)[:120]}")
    saved = _vk_group("photos.saveMessagesPhoto", photo=up["photo"],
                      server=up["server"], hash=up["hash"])[0]
    key = f"_{saved['access_key']}" if saved.get("access_key") else ""
    return f"photo{saved['owner_id']}_{saved['id']}{key}"


def _split_message(text, limit=VK_MESSAGE_LIMIT):
    """Длинный текст — на куски по абзацам (строку длиннее лимита режем)."""
    chunks, cur = [], ""
    for line in (text or "").split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        cand = f"{cur}\n{line}" if cur else line
        if len(cand) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = cand
    if cur.strip():
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def send_to_vk_chat(text, photo_urls=(), video_urls=(), entities=(), markdown=False):
    """Отправляет пост сообщением в беседу сообщества. Результат — через _result,
    в extra лежат message_ids и video_dropped (видео не доехало)."""
    if not os.environ.get("VK_COMMUNITY_TOKEN", "").strip():
        return _result(None, "нет ключа сообщества VK_COMMUNITY_TOKEN")
    peer = os.environ.get("VK_CHAT_PEER_ID", "").strip() or VK_CHAT_PEER_DEFAULT
    try:
        photos, upload_url = [], None
        for url in list(photo_urls)[:10]:
            try:
                data = _download(url)
            except Exception as e:
                _log(f"vk-беседа: фото не скачалось: {e}")
                continue
            for attempt in range(2):
                try:
                    if upload_url is None:
                        upload_url = _vk_group("photos.getMessagesUploadServer",
                                               peer_id=peer)["upload_url"]
                    photos.append(_vk_chat_photo(data, upload_url))
                    break
                except Exception as e:
                    upload_url = None  # адрес мог протухнуть
                    if attempt:
                        _log(f"vk-беседа: фото не загрузилось: {e}")
                    else:
                        time.sleep(1.5)
        # видео ключ сообщества загружать не умеет: грузим в видеозаписи группы
        # пользовательским VK_TOKEN, как для стены, и прикладываем к сообщению
        videos, video_dropped = [], False
        group_id = os.environ.get("VK_GROUP_ID", "").lstrip("-")
        clips = list(video_urls)[:3]
        for index, url in enumerate(clips, 1):
            if not (os.environ.get("VK_TOKEN") and group_id) or _vk_pause_left():
                video_dropped = True
                continue
            try:
                videos.append(_vk_upload_video(group_id, url, _vk_video_title(text, index, len(clips))))
            except VkFloodControl as e:
                _vk_start_pause(e)
                video_dropped = True
            except Exception as e:
                _log(f"vk-беседа: видео не загрузилось: {e}")
                video_dropped = True
        plain = article.md_links_to_plain(text) if markdown else \
            apply_text_links(text, entities, "plain")
        message = adapt_text_for_vk(plain)
        chunks = _split_message(message)
        if not (chunks or photos or videos):
            return _result(None, "нечего отправлять")
        chunks = chunks or [""]
        ids = []
        for i, chunk in enumerate(chunks):
            # dont_parse_links — без карточек-превью ссылок, как и в Discord
            params = dict(peer_id=peer, random_id=random.getrandbits(31),
                          message=chunk, dont_parse_links=1)
            attach = (photos + videos) if i == 0 else []
            if attach:
                params["attachment"] = ",".join(attach)
            try:
                ids.append(_vk_group("messages.send", **params))
            except Exception as e:
                if not (i == 0 and videos):
                    raise
                # чужое видео беседа может не принять — шлём без него
                _log(f"vk-беседа: с видео не отправилось ({e}), шлю без видео")
                video_dropped = True
                params["random_id"] = random.getrandbits(31)
                if photos:
                    params["attachment"] = ",".join(photos)
                else:
                    params.pop("attachment", None)
                ids.append(_vk_group("messages.send", **params))
        _log(f"vk-беседа ✅ (сообщений: {len(ids)})")
        return _result(True, "", message_ids=ids, video_dropped=video_dropped)
    except Exception as e:
        _log(f"vk-беседа: {e}")
        return _result(False, str(e)[:200])


# ── Вход ──────────────────────────────────────────────────────────────────────

def crosspost(text, photo_urls=(), video_urls=(), post_url="", videos_skipped=0,
              entities=(), markdown=False):
    """Дублирует пост в Discord и VK. Возвращает {"discord": {...}, "vk": {...}},
    где в каждом — ok (True/False/None), why и адрес копии для будущих правок.

    markdown=True — в тексте markdown-ссылки [текст](url) (так приходят статьи):
    Discord понимает их как есть, для VK разворачиваем в «текст (url)»."""
    if "#nocross" in (text or "").lower():
        _log("пропуск: #nocross")
        return {"discord": _result(None, "#nocross"), "vk": _result(None, "#nocross")}
    # Owner selected per-platform recommendations and approval for VK/Discord too.
    # All legacy callers now record a skipped copy; no automatic network writes.
    return {name: _result(None, "выбери площадку после публикации в Telegram")
            for name in ("discord", "vk")}
