"""Owner-confirmed Threads publishing with durable duplicate protection."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

import requests
from social_api import SocialAPIError, Rejected, Uncertain

BASE = "https://graph.threads.com/v1.0"
USERNAME = "fps_girls_"
_MEDIA_ID = re.compile(r"[1-9][0-9]*")
_PUBLIC_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_VIDEO_SECRET_KEYS = {"token", "access_token", "bot_token", "auth_token", "api_key", "apikey",
                      "secret", "password", "authorization"}


class ContainerPending(SocialAPIError):
    """The existing container has not finished processing yet."""


def text_units(text):
    # Meta documents emoji as UTF-8 bytes; ordinary characters count as one.
    return sum(len(c.encode("utf-8")) if ord(c) > 0xffff or unicodedata.category(c) == "So"
               or c in "\ufe0f\u200d" else 1 for c in text)


def public_video_url(value):
    """Validate the direct public clip reference sent to Meta, preserving its query string."""
    error = "Для видео Threads нужна прямая публичная HTTPS-ссылка на MP4 или MOV."
    if not isinstance(value, str) or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise SocialAPIError(error)
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".")
        path = unquote(parsed.path)
        has_secret = (re.search(r"(?:^|/)bot[0-9]+:[A-Za-z0-9_-]", unquote(value), re.I)
                      or any(key.casefold() in _VIDEO_SECRET_KEYS
                             for key, _ in parse_qsl(parsed.query, keep_blank_values=True)))
        valid = (parsed.scheme == "https" and parsed.username is None and parsed.password is None
                 and parsed.port in (None, 443) and not parsed.fragment
                 and _PUBLIC_HOST.fullmatch(host) and not host.startswith("localhost.")
                 and not host.endswith((".local", ".internal", ".localhost", ".localdomain",
                                        ".test", ".invalid", ".onion"))
                 and host != "telegram.org" and not host.endswith(".telegram.org")
                 and not has_secret and path.lower().endswith((".mp4", ".mov")))
    except ValueError:
        valid = False
    if not valid:
        raise SocialAPIError(error)
    return value


def _poll_attachment(options):
    if (not isinstance(options, (tuple, list)) or len(options) != 2
            or any(not isinstance(option, str) or not option.strip()
                   or option != option.strip() or "\n" in option or "\r" in option
                   or text_units(option) > 25 for option in options)
            or options[0].casefold() == options[1].casefold()):
        raise SocialAPIError("Нужны два разных варианта опроса Threads, до 25 символов каждый.")
    return json.dumps({"option_a": options[0], "option_b": options[1]}, ensure_ascii=False)


def _publication_payload(text, poll_options, video_url, reply_to_id):
    if not isinstance(text, str) or not text.strip() or text_units(text) > 500:
        raise SocialAPIError("Текст Threads вместе с источником должен укладываться в 500 символов с учётом эмодзи.")
    if video_url is not None:
        if poll_options is not None:
            raise SocialAPIError("Опрос Threads публикуется в отдельном текстовом ответе.")
        video_url = public_video_url(video_url)
    if reply_to_id is not None:
        reply_to_id = str(reply_to_id)
        if not _MEDIA_ID.fullmatch(reply_to_id):
            raise SocialAPIError("Нужен подтверждённый ID поста Threads для ответа.")
    attachment = _poll_attachment(poll_options) if poll_options is not None else None
    payload = {"media_type": "VIDEO" if video_url else "TEXT", "text": text}
    if video_url:
        payload["video_url"] = video_url
    else:
        payload["auto_publish_text"] = "false"
    if attachment is not None:
        payload["poll_attachment"] = attachment
    if reply_to_id:
        payload["reply_to_id"] = reply_to_id

    # Keep old fingerprints readable; a reply binds the parent as part of the exact preview.
    if video_url:
        fingerprint = "video:" + hashlib.sha256(json.dumps([text, video_url, reply_to_id]).encode()).hexdigest()
    elif reply_to_id:
        kind = "reply-poll:" if attachment is not None else "reply:"
        fingerprint = kind + hashlib.sha256(json.dumps([text, attachment, reply_to_id]).encode()).hexdigest()
    elif attachment is not None:
        fingerprint = "poll:" + hashlib.sha256(json.dumps([text, attachment]).encode()).hexdigest()
    else:
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
    return payload, fingerprint


class ThreadsPublisher:
    def __init__(self, data_dir, env=None, session=None, sleep=time.sleep, clock=time.time):
        self.path = Path(data_dir) / "threads_publications.sqlite3"
        self.env = os.environ if env is None else env
        self.session = session or requests.Session()
        self.sleep, self.clock = sleep, clock

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS publications (
            post_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
            account_id TEXT, container_id TEXT, media_id TEXT, url TEXT, checked_at REAL NOT NULL)""")
        db.commit()
        return db

    def _configured(self):
        missing = [k for k in ("THREADS_ACCESS_TOKEN", "THREADS_USER_ID") if not self.env.get(k, "").strip()]
        if missing:
            raise SocialAPIError("Не настроены переменные Threads: " + ", ".join(missing))
        if not re.fullmatch(r"[0-9]+", self.env["THREADS_USER_ID"].strip()):
            raise SocialAPIError("THREADS_USER_ID должен быть числовым ID аккаунта.")

    def status(self):
        try:
            self._configured()
            return "Threads: переменные заданы; /threadspost N — предпросмотр, отправка отдельной кнопкой."
        except SocialAPIError as exc:
            return "Threads: " + str(exc)

    def _request(self, method, path, **kwargs):
        try:
            result = self.session.request(method, BASE + path,
                headers={"Authorization": "Bearer " + self.env["THREADS_ACCESS_TOKEN"].strip()},
                timeout=(10, 30), allow_redirects=False, **kwargs)
            if result.status_code in (400, 401, 403, 404, 422, 429):
                raise Rejected(f"Threads отклонил запрос (HTTP {result.status_code}). "
                    "Проверь срок токена, права threads_basic и threads_content_publish "
                    "в приложении Meta. После изменения прав заново создай токен в Railway.")
            if not 200 <= result.status_code < 300:
                raise Uncertain("Threads не вернул надёжное подтверждение запроса.")
            data = result.json()
            if not isinstance(data, dict) or data.get("error") or data.get("errors"):
                raise Uncertain("Ответ Threads не подтверждает результат запроса.")
            return data
        except (requests.RequestException, ValueError):
            # Never expose exception URLs or platform bodies: they may contain secrets.
            raise Uncertain("Не удалось получить подтверждённый ответ Threads.") from None

    def check_access(self):
        """Read-only identity and publishing quota check; creates no container."""
        self._configured()
        profile = self._request("GET", "/me", params={"fields": "id,username"})
        uid = str(profile.get("id", ""))
        if uid != self.env["THREADS_USER_ID"].strip() or str(profile.get("username", "")).lower() != USERNAME:
            raise SocialAPIError("Токен Threads не соответствует @fps_girls_ и сохранённому ID. Отправка остановлена.")
        quota = self._request("GET", "/" + uid + "/threads_publishing_limit", params={"fields": "quota_usage,config"})
        for row in quota.get("data", []):
            used, total = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
            if isinstance(used, (int, float)) and isinstance(total, (int, float)) and used >= total:
                raise SocialAPIError("Суточный лимит публикаций Threads исчерпан. Повтори позже.")
        return profile

    def _save(self, key, state, **fields):
        allowed = {"account_id", "container_id", "media_id", "url"}
        if not set(fields) <= allowed:
            raise ValueError("Unexpected ledger fields")
        columns = ["state=?", "checked_at=?"] + [name + "=?" for name in fields]
        with closing(self._db()) as db, db:
            db.execute("UPDATE publications SET " + ",".join(columns) + " WHERE post_key=?",
                       [state, self.clock(), *fields.values(), str(key)])

    def confirmed_media(self, post_key, *, text=None, video_url=None, poll_options=None, reply_to_id=None):
        """Return the stored identity of an already verified publication without a network request."""
        expected = _publication_payload(text, poll_options, video_url, reply_to_id)[1] if (
            any(value is not None for value in (text, video_url, poll_options, reply_to_id))) else None
        if not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publications'").fetchone():
                return None
            row = db.execute("SELECT media_id,url,fingerprint FROM publications WHERE post_key=? AND state='sent'",
                             (str(post_key),)).fetchone()
        if row and _MEDIA_ID.fullmatch(str(row[0])) and row[1] and (expected is None or row[2] == expected):
            return {"media_id": str(row[0]), "url": row[1]}
        return None

    def _receipt(self, key, media_id, *, poll=False, video=False):
        fields = "id,username,permalink"
        if poll:
            fields += ",poll_attachment"
        if video:
            fields += ",media_type"
        data = self._request("GET", "/" + media_id, params={"fields": fields})
        url = data.get("permalink")
        try:
            parsed = urlsplit(url if isinstance(url, str) else "")
            valid = (parsed.scheme == "https" and parsed.hostname in
                     ("threads.com", "www.threads.com", "threads.net", "www.threads.net")
                     and not parsed.username and not parsed.password and parsed.port in (None, 443)
                     and re.fullmatch(r"/@fps_girls_/post/[A-Za-z0-9_-]+/?", parsed.path, re.I))
        except ValueError:
            valid = False
        if str(data.get("id", "")) != media_id or str(data.get("username", "")).lower() != USERNAME or not valid:
            raise Uncertain("Threads вернул ID поста, но подтвердить его ссылку и аккаунт не удалось.")
        if poll and not data.get("poll_attachment"):
            raise Uncertain("Threads вернул ID поста, но наличие опроса пока не подтверждено.")
        if video and data.get("media_type") != "VIDEO":
            raise Uncertain("Threads вернул ID поста, но наличие видео пока не подтверждено.")
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        self._save(key, "sent", url=url)
        return url

    def publish(self, post_key, text, *, before_publish=None, poll_options=None, video_url=None, reply_to_id=None):
        payload, fingerprint = _publication_payload(text, poll_options, video_url, reply_to_id)
        key = str(post_key)
        receipt_only = False
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM publications WHERE post_key=?", (key,)).fetchone()
            if row and row["state"] == "sent":
                if row["fingerprint"] != fingerprint:
                    raise SocialAPIError("Эта новость уже опубликована в Threads. Текст повторно не отправлен:\n" + row["url"])
                return row["url"]
            if row and row["state"] in ("pending", "publishing", "uncertain") and not row["media_id"]:
                raise SocialAPIError("Отправка Threads уже начата или её результат неизвестен. "
                                     "Проверь ленту @fps_girls_; повтор заблокирован во избежание дубля.")
            if row and row["media_id"]:
                receipt_only = True
            if row and row["state"] == "ready" and self.clock() - row["checked_at"] < 60:
                raise ContainerPending("Threads ещё готовит пост. Нажми эту же кнопку через минуту.")
            container = row["container_id"] if row and row["fingerprint"] == fingerprint else None
            if receipt_only:
                media_id, previous_hash = row["media_id"], row["fingerprint"]
                db.execute("UPDATE publications SET state='publishing',checked_at=? WHERE post_key=?", (self.clock(), key))
            else:
                db.execute("INSERT OR REPLACE INTO publications VALUES(?,?,?,NULL,?,NULL,NULL,?)",
                           (key, fingerprint, "pending", container, self.clock()))
        if receipt_only:
            try:
                self._configured()
                url = self._receipt(key, media_id, poll=previous_hash.startswith(("poll:", "reply-poll:")),
                                    video=previous_hash.startswith("video:"))
            except Exception:
                self._save(key, "unverified")
                raise SocialAPIError("Пост уже получил ID в Threads. Публикация пока не подтверждена; "
                                     "повторное нажатие проверит её без новой отправки.") from None
            if previous_hash != fingerprint:
                raise SocialAPIError("Подтверждён ранее отправленный вариант этой новости. Новый текст не отправлялся:\n" + url)
            return url
        state = "failed"
        try:
            profile = self.check_access()
            uid = str(profile["id"])
            self._save(key, "pending", account_id=uid)
            if not container:
                result = self._request("POST", "/" + uid + "/threads", data=payload)
                container = str(result.get("id", ""))
                if not re.fullmatch(r"[0-9]+", container):
                    raise Uncertain("Threads не вернул ID подготовленного поста.")
                self._save(key, "pending", container_id=container)
                self.sleep(30)
            state = "ready"
            try:
                status = self._request("GET", "/" + container, params={"fields": "id,status"})
            except Rejected:
                state = "failed"
                self._save(key, state, container_id=None)
                raise
            if str(status.get("id", "")) != container:
                raise Uncertain("Не удалось подтвердить подготовку поста Threads.")
            phase = status.get("status")
            if phase == "PUBLISHED":
                state = "uncertain"
                raise Uncertain("Контейнер уже опубликован. Проверь ленту Threads; повторная отправка остановлена.")
            if phase in ("ERROR", "EXPIRED"):
                state = "failed"
                self._save(key, state, container_id=None)
                raise Rejected("Threads не смог подготовить пост или срок подготовки истёк. Повтори подготовку.")
            if phase != "FINISHED":
                raise ContainerPending("Threads ещё готовит пост. Нажми эту же кнопку через минуту.")
            if before_publish is not None:
                before_publish()
            # Commit before the only call capable of publishing. Unknown outcomes stay blocked.
            state = "uncertain"
            self._save(key, "publishing")
            result = self._request("POST", "/" + uid + "/threads_publish", data={"creation_id": container})
            media_id = str(result.get("id", ""))
            if not re.fullmatch(r"[0-9]+", media_id):
                raise Uncertain("Threads не вернул ID опубликованного поста.")
            self._save(key, "unverified", media_id=media_id)
            state = "unverified"
            return self._receipt(key, media_id, poll=poll_options is not None, video=video_url is not None)
        except Exception as exc:
            if isinstance(exc, Rejected) and state == "uncertain":
                state = "failed"  # An explicit rejection permits a new owner-triggered attempt.
            self._save(key, state)
            if state == "unverified":
                raise SocialAPIError("Threads вернул ID поста. Публикация пока не подтверждена; повторное нажатие "
                                     "только проверит публикацию, без новой отправки.") from None
            if state == "uncertain":
                raise SocialAPIError("Не удалось подтвердить публикацию Threads. Проверь ленту @fps_girls_; "
                                     "повторная отправка заблокирована во избежание дубля.") from None
            if isinstance(exc, SocialAPIError):
                raise
            raise SocialAPIError("Не удалось подготовить отправку Threads. Проверь /social и повтори позже.") from None
