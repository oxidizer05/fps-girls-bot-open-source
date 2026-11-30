"""Память о том, что бот уже ПРЕДЛАГАЛ владельцу — чтобы не повторяться.

Зачем: источники отдают материалы за последние 14 дней, поэтому запуск /news
два дня подряд приносил почти одно и то же — владелец видел одни и те же
посты изо дня в день (жалоба 19.08.2026).

Почему обычный JSON-файл, а не настоящая БД: хранить надо только «видел или
нет» по ссылке. Это несколько тысяч коротких строк — файл на том же волюме
Railway, где уже живут черновики и статистика. Postgres ради канала на 114
подписчиков — лишняя движущаяся часть, которую надо поднимать, бэкапить и
чинить. Если когда-нибудь понадобится полнотекстовый поиск по архиву или
несколько процессов разом — вот тогда и переезжать.

Функции чистые: ни сети, ни файлов — на вход и выход обычные словари.
"""

import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlsplit, urlunsplit

# Источники смотрят на 14 дней назад, поэтому материал старше месяца физически
# не может вернуться. Держим с запасом и ограничиваем размер файла.
KEEP_DAYS = 60
KEEP_MAX = 5000

# Один и тот же пост приходит под разными доменами — иначе он считался бы
# РАЗНЫМ и повторялся бы. У Telegram бот сам перебирает зеркала (TG_WEB_DOMAINS),
# у твиттера половина ссылок ещё старые.
DOMAIN_ALIASES = {
    "twitter.com": "x.com",
    "mobile.twitter.com": "x.com",
    "telegram.me": "t.me",
    "telegram.dog": "t.me",
    "m.youtube.com": "youtube.com",
    "www.youtube.com": "youtube.com",
    "vm.tiktok.com": "tiktok.com",
    "www.tiktok.com": "tiktok.com",
    "old.reddit.com": "reddit.com",
    "www.reddit.com": "reddit.com",
}

# Метки переходов: не часть адреса, но делают ссылку «уникальной»
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "igshid", "igsh", "fbclid", "gclid", "yclid", "ref", "ref_src", "ref_url",
    "si", "feature", "share_id", "share_app_id", "is_from_webapp",
    "sender_device", "_r", "_t", "t", "s",
}

URL_RE = re.compile(r"https?://[^\s<>\"'\\]+")
# хвостовая пунктуация и закрывающая скобка markdown-ссылки
URL_TAIL = ".,;:!?)»\"'*"


def normalize(url):
    """Ссылка → канонический вид для сравнения. Пустая строка = не запоминаем."""
    raw = (url or "").strip().strip(URL_TAIL)
    if not raw:
        return ""
    if "://" not in raw:
        if not raw.startswith(("t.me/", "x.com/", "www.")):
            return ""
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    host = (parts.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    host = DOMAIN_ALIASES.get(host, host)
    if not host:
        return ""
    query = "&".join(
        f"{k}={v}" for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS)
    path = parts.path.rstrip("/")
    # фрагмент (#...) выбрасываем: это место на странице, а не другой материал
    return urlunsplit(("https", host, path, query, ""))


def extract_urls(text):
    """Все ссылки из текста поста — в том числе из markdown [текст](url)."""
    found = []
    for raw in URL_RE.findall(text or ""):
        key = normalize(raw)
        if key and key not in found:
            found.append(key)
    return found


def is_seen(data, url):
    key = normalize(url)
    return bool(key) and key in (data or {}).get("urls", {})


def remember(data, urls, now=None):
    """Помечает ссылки как показанные. now — время (для тестов)."""
    now = now or datetime.now()
    stamp = now.isoformat()
    store = data.setdefault("urls", {})
    added = 0
    for url in urls or []:
        key = normalize(url)
        if key and key not in store:
            store[key] = stamp
            added += 1
    prune(data, now)
    return added


def prune(data, now=None):
    """Чистит старое: материал старше KEEP_DAYS из источников уже не придёт."""
    now = now or datetime.now()
    store = data.get("urls") or {}
    edge = now - timedelta(days=KEEP_DAYS)
    for key, stamp in list(store.items()):
        try:
            when = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            store.pop(key, None)          # битая запись — не держим
            continue
        if when < edge:
            store.pop(key, None)
    if len(store) > KEEP_MAX:
        # оставляем самые свежие
        keep = sorted(store.items(), key=lambda kv: kv[1])[-KEEP_MAX:]
        data["urls"] = dict(keep)
    return data


def empty():
    return {"urls": {}}
