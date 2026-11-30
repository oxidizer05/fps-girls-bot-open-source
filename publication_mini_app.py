"""Telegram Mini App for the owner's publication calendar."""

from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import re
from threading import Thread
import time
from urllib.parse import parse_qsl, urlsplit


_ASSETS = Path(__file__).resolve().parent / "assets"
_PAGE = ("publication-calendar.html", "text/html; charset=utf-8")
_ROUTES = {
    "/": _PAGE,
    "/calendar": _PAGE,
    "/calendar/": _PAGE,
    "/publication-calendar.css": ("publication-calendar.css", "text/css; charset=utf-8"),
    "/publication-calendar.js": ("publication-calendar.js", "text/javascript; charset=utf-8"),
}
_DATA_PATH = "/api/publication-calendar"
_VK_PATH = _DATA_PATH + "/vk"
_THREADS_PATH = _DATA_PATH + "/threads"
_ROW_FIELDS = ("platform", "draft_id", "title", "status", "scheduled_at", "published_at")
_MAX_BODY = 16_384
_MAX_AUTH_AGE = 3600
_AUTH_CLOCK_SKEW = 30
_ACTIVE_URL = None


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


def authorized(init_data, bot_token, owner_id, *, now=None):
    """Use the signed Telegram user, with a bounded authentication lifetime."""
    if (not isinstance(init_data, str) or not 0 < len(init_data) <= _MAX_BODY
            or not bot_token or type(owner_id) is not int or owner_id <= 0):
        return False
    if re.search(r"%(?![0-9a-fA-F]{2})", init_data):
        return False
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=32)
        fields = _unique_fields(pairs)
        if any(
                not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", field)
                or "\n" in value or "\r" in value for field, value in pairs):
            return False
        received = fields.pop("hash", "")
        if not re.fullmatch(r"[0-9a-f]{64}", received):
            return False
        check_string = "\n".join(f"{field}={fields[field]}" for field in sorted(fields))
        secret = hmac.digest(b"WebAppData", bot_token.encode(), "sha256")
        expected = hmac.digest(secret, check_string.encode(), "sha256").hex()
        if not hmac.compare_digest(received, expected):
            return False
        if not re.fullmatch(r"[0-9]{1,12}", fields.get("auth_date", "")):
            return False
        age = (time.time() if now is None else now) - int(fields["auth_date"])
        if not -_AUTH_CLOCK_SKEW <= age <= _MAX_AUTH_AGE:
            return False
        user = json.loads(fields.get("user", "null"), object_pairs_hook=_unique_fields)
        return isinstance(user, dict) and type(user.get("id")) is int and user["id"] == owner_id
    except (ValueError, RecursionError):
        return False


def _public_url():
    value = os.environ.get("PUBLICATION_MINI_APP_URL", "").strip()
    if not value:
        return None
    url = urlsplit(value)
    if (not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", url.netloc)
            or url.scheme != "https" or not url.hostname or url.query or url.fragment
            or url.path not in ("", "/", "/calendar", "/calendar/")):
        raise ValueError("PUBLICATION_MINI_APP_URL должен быть HTTPS-адресом /calendar")
    origin = f"https://{url.hostname}"
    if url.port and url.port != 443:
        origin += f":{url.port}"
    return origin + (url.path or "/"), origin


def button():
    """Return an inline button for the owner's private Telegram chat."""
    if _ACTIVE_URL:
        return {"text": "🗓 Открыть календарь", "web_app": {"url": _ACTIVE_URL}}
    return None


def _handler(bot, origin):
    from publication_social_web import MAX_UPLOAD_BYTES, PLATFORMS, SocialCalendar
    from reddit_post import RedditPostError
    from social_api import SocialAPIError
    from social_post import SocialPostError

    editors = {f"{_DATA_PATH}/{platform}": SocialCalendar(bot, platform) for platform in PLATFORMS}

    class CalendarHandler(BaseHTTPRequestHandler):
        server_version = "PublicationCalendar"
        sys_version = ""
        timeout = 8

        def log_message(self, *args):
            # Request paths and bodies can contain private session data.
            pass

        def _send(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self' https://telegram.org; "
                             "style-src 'self'; connect-src 'self'; img-src https: blob:; media-src https: blob:; "
                             "base-uri 'none'; form-action 'none'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, data):
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self):
            asset = _ROUTES.get(self.path.partition("?")[0])
            if not asset:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            filename, content_type = asset
            try:
                body = (_ASSETS / filename).read_bytes()
            except OSError:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "unavailable"})
                return
            self._send(HTTPStatus.OK, body, content_type)

        do_HEAD = do_GET

        def do_POST(self):
            upload = self.path == _VK_PATH + "/clip"
            if self.path != _DATA_PATH and self.path not in editors and not upload:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            if self.headers.get_all("Origin") != [origin]:
                self._json(HTTPStatus.FORBIDDEN, {"error": "unauthorized"})
                return
            lengths = self.headers.get_all("Content-Length", [])
            if upload:
                self.close_connection = True
                auth = self.headers.get_all("X-Telegram-Init-Data", [])
                if len(auth) != 1 or not authorized(auth[0], bot.BOT_TOKEN, bot.OWNER_CHAT_ID):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "unauthorized"})
                    return
                did = self.headers.get("X-Draft-Id", "")
                approval = self.headers.get("X-Approval", "")
                index = self.headers.get("X-Clip-Index", "")
                if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                        or not re.fullmatch(r"[1-9][0-9]{0,8}", lengths[0]) or int(lengths[0]) > MAX_UPLOAD_BYTES
                        or self.headers.get_content_type() != "application/octet-stream"
                        or not re.fullmatch(r"[1-9][0-9]{0,15}", did) or int(did) >= 2**53
                        or not re.fullmatch(r"[0-9a-f]{64}", approval) or index not in ("0", "1", "2")):
                    self._json(HTTPStatus.BAD_REQUEST, {"message": "Выбери файл до 256 МБ в открытой карточке VK."})
                    return
                try:
                    result = editors[_VK_PATH].compress_upload(int(did), approval, int(index), self.rfile, int(lengths[0]))
                    self._json(HTTPStatus.OK, result)
                except (SocialAPIError, SocialPostError, RedditPostError) as exc:
                    self._json(HTTPStatus.CONFLICT, {"message": str(exc)})
                except Exception:
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "Обработка видео прервалась. Обнови карточку VK."})
                return
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or not re.fullmatch(r"[0-9]{1,5}", lengths[0])
                    or not 0 < int(lengths[0]) <= _MAX_BODY
                    or self.headers.get_content_type() != "application/json"):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
                return
            try:
                body = self.rfile.read(int(lengths[0]))
                data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
                if not isinstance(data, dict) or "initData" not in data:
                    raise ValueError
            except (ValueError, RecursionError, TimeoutError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
                return
            if not authorized(data.pop("initData"), bot.BOT_TOKEN, bot.OWNER_CHAT_ID):
                self._json(HTTPStatus.FORBIDDEN, {"error": "unauthorized"})
                return
            if self.path in editors:
                self._social(data, editors[self.path])
                return
            if data:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
                return
            try:
                import publication_calendar

                calendar = publication_calendar.snapshot(bot, now=datetime.now(timezone.utc))
                rows = [{key: row[key] for key in _ROW_FIELDS} for row in calendar["rows"]]
            except Exception:
                print("  ⚠️ Не удалось прочитать события календаря Mini App.")
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "unavailable"})
                return
            self._json(HTTPStatus.OK, {"timezone": calendar["timezone"], "rows": rows})

        def _social(self, data, editor):
            action = data.get("action")
            did = data.get("draftId")
            common = {"draftId", "action"}
            mode = data.get("mode")
            approval = data.get("approval")
            if type(did) is not int or not 0 < did < 2**53:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
                return
            try:
                if action in ("read", "prepare") and data.keys() == common:
                    result = editor.detail(did) if action == "read" else editor.prepare(did)
                    self._json(HTTPStatus.OK, result)
                    return
                if action == "prepare_discussion" and editor.platform == "threads" and data.keys() == common:
                    self._json(HTTPStatus.OK, editor.prepare(did, discussion=True))
                    return
                if editor.platform == "facebook":
                    if action == "prepare_repost" and data.keys() == common:
                        self._json(HTTPStatus.OK, editor.detail(did, open_repost=True))
                        return
                    if action == "prepare_clip_review" and data.keys() == common:
                        self._json(HTTPStatus.OK, editor.prepare_clip_review(did))
                        return
                    if action == "confirm_clip_facts" and data.keys() == common | {"revision", "factIds"}:
                        revision, ids = data["revision"], data["factIds"]
                        if (isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{64}", revision)
                                and isinstance(ids, list) and 1 <= len(ids) <= 6
                                and all(type(i) is int and 1 <= i <= 6 for i in ids) and len(ids) == len(set(ids))):
                            self._json(HTTPStatus.OK, editor.confirm_clip_facts(did, revision, ids))
                            return
                if action == "retry_poll" and editor.platform == "threads" and data.keys() == common:
                    self._json(HTTPStatus.OK, editor.retry_poll(did))
                    return
                if action == "cancel" and editor.platform != "vk" and data.keys() == common:
                    self._json(HTTPStatus.OK, editor.cancel(did))
                    return
                if action == "mark_published" and editor.manual and data.keys() == common:
                    self._json(HTTPStatus.OK, editor.mark_published(did))
                    return
                if mode in ("text", "image", "video") and isinstance(approval, str) and re.fullmatch(r"[0-9a-f]{64}", approval):
                    if action == "schedule" and data.keys() == common | {"mode", "approval", "date", "time"}:
                        day, clock = data["date"], data["time"]
                        if (isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                                and isinstance(clock, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)):
                            self._json(HTTPStatus.OK, editor.schedule(did, mode, approval, day, clock))
                            return
                    if (action == "media" and mode in ("image", "video") and data.keys() == common | {"mode", "approval", "index"}
                            and (editor.platform == "vk" or (mode == "image" and (editor.manual or editor.platform == "discord"))
                                 or (mode == "video" and editor.platform == "facebook"))
                            and type(data["index"]) is int and 0 <= data["index"] < 3):
                        media, mime = editor.media(did, mode, approval, data["index"])
                        self._send(HTTPStatus.OK, media, mime)
                        return
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request", "message": "Проверь выбранные дату, время и формат."})
            except (SocialAPIError, SocialPostError, RedditPostError) as exc:
                self._json(HTTPStatus.CONFLICT, {"error": "publication_unavailable", "message": str(exc)})
            except Exception as exc:
                print(f"  ⚠️ {editor.label} в календаре: {type(exc).__name__}")
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "unavailable", "message": "Не удалось выполнить действие. Попробуй ещё раз."})

    return CalendarHandler


def start(bot):
    """Optionally start the app alongside the bot's own polling loop."""
    global _ACTIVE_URL
    try:
        configured = _public_url()
        if configured is None:
            return None
        url, origin = configured
        port = int(os.environ.get("PORT", "8080"))
        if not 1 <= port <= 65535 or not bot.BOT_TOKEN or bot.OWNER_CHAT_ID <= 0:
            raise ValueError
        server = ThreadingHTTPServer(("0.0.0.0", port), _handler(bot, origin))
    except (OSError, ValueError):
        print("  ⚠️ Календарь Mini App не запустился. Проверь PUBLICATION_MINI_APP_URL и PORT.")
        return None
    Thread(target=server.serve_forever, name="publication-calendar", daemon=True).start()
    _ACTIVE_URL = url
    print("  🗓 Календарь Mini App: готов.")
    return server
