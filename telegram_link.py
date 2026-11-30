"""Read the exact public message behind a Telegram post link."""

from html.parser import HTMLParser
import re
from time import monotonic
from typing import NamedTuple
from urllib.parse import parse_qsl, urlsplit

import requests


_POST_HOSTS = ("t.me", "telegram.me", "telegram.dog")
_CDN_HOST = re.compile(r"cdn[0-9]{0,3}\.telesco\.pe")
_ID = r"[1-9][0-9]{0,9}"
_PUBLIC_PATH = re.compile(rf"/(?:s/)?([a-z][a-z0-9_]{{1,31}})/(?:(?P<thread>{_ID})/)?(?P<message>{_ID})/?", re.I | re.ASCII)
_PRIVATE_PATH = re.compile(rf"/c/[1-9][0-9]{{0,18}}/(?:{_ID}/)?{_ID}/?")
_RESERVED = {"addemoji", "addlist", "addstickers", "boost", "call", "contact", "invoice",
             "joinchat", "login", "proxy", "share", "socks", "web"}
_MAX_EMBED = 256_000
_MIME = {"image": {"image/jpeg", "image/png", "image/webp"}, "video": {"video/mp4"}}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "param", "source", "track", "wbr"}
_BLOCK = {"blockquote", "div", "li", "p", "pre"}
_BACKGROUND = re.compile(r"background-image\s*:\s*url\(\s*['\"]?([^\s'\")]+)['\"]?\s*\)", re.I)


class _Reference(NamedTuple):
    host: str
    message: str
    path: str
    single: bool
    accessible: bool


def _reference(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or parsed.hostname not in _POST_HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)):
            return None
        if _PRIVATE_PATH.fullmatch(parsed.path):
            return _Reference(parsed.hostname, "", parsed.path, False, False)
        public = _PUBLIC_PATH.fullmatch(parsed.path)
        if not public or public[1].lower() in _RESERVED:
            return None
        params = dict(parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=32))
        handle, message_id = public[1].lower(), public["message"]
        thread = public["thread"] or params.get("thread", "")
        thread_path = f"{thread}/" if re.fullmatch(_ID, thread) else ""
        return _Reference(parsed.hostname, f"{handle}/{message_id}", f"{handle}/{thread_path}{message_id}",
                          "single" in params, "comment" not in params)
    except ValueError:
        return None


def is_post_url(url):
    """Recognize Telegram message links even when the message needs a client to open."""
    return _reference(url) is not None


def _media_url(url, kind):
    if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or not _CDN_HOST.fullmatch(parts.hostname or "")
                or parts.username is not None or parts.password is not None or parts.port not in (None, 443)
                or parts.fragment or not parts.path.startswith("/file/")):
            return ""
        if kind == "video" and not parts.path.lower().endswith(".mp4"):
            return ""
        return url
    except ValueError:
        return ""


class _PostWidget(HTMLParser):
    def __init__(self, message):
        super().__init__()
        self.message = message
        self.finished = False
        self.stack = []
        self.text = []
        self.author = []
        self.image = ""
        self.video = ""

    def handle_starttag(self, tag, attrs):
        if self.finished:
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if not self.stack:
            if (tag == "div" and "tgme_widget_message" in classes
                    and (attrs.get("data-post") or "").lower() == self.message):
                protected = any(key in attrs and attrs[key] not in ("0", "false")
                                for key in ("data-noforwards", "data-protected"))
                if protected:
                    self.finished = True
                else:
                    self.stack.append((tag, ""))
            return
        field = self.stack[-1][1]
        if (field == "skip" or tag in ("script", "style", "template", "noscript")
                or "data-post" in attrs
                or any(name.startswith(("tgme_widget_message_reply", "tgme_widget_message_link_preview"))
                       for name in classes)):
            field = "skip"
        elif "tgme_widget_message_text" in classes:
            field = "text"
        elif "tgme_widget_message_owner_name" in classes:
            field = "author"
        elif field == "text" and (tag == "br" or tag in _BLOCK):
            self.text.append("\n")
        if field != "skip":
            if not self.image and "tgme_widget_message_photo_wrap" in classes:
                background = _BACKGROUND.search(attrs.get("style") or "")
                if background:
                    self.image = _media_url(background[1], "image")
            if not self.video and tag == "video" and "tgme_widget_message_video" in classes:
                self.video = _media_url(attrs.get("src"), "video")
        if tag not in _VOID:
            self.stack.append((tag, field))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            name, field = self.stack[index]
            if name == tag:
                if field == "text" and tag in _BLOCK:
                    self.text.append("\n")
                del self.stack[index:]
                if not self.stack:
                    self.finished = True
                break

    def handle_data(self, data):
        if self.stack:
            field = self.stack[-1][1]
            if field == "text":
                self.text.append(data)
            elif field == "author":
                self.author.append(data)


def _read(url, limit, mime_types):
    deadline = monotonic() + 25
    try:
        with requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, stream=True,
                          allow_redirects=False, timeout=(4, 9)) as response:
            media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            declared_size = response.headers.get("content-length", "")
            if (response.status_code != 200 or media_type not in mime_types
                    or (declared_size.isdecimal() and (len(declared_size) > 9 or int(declared_size) > limit))):
                return None
            content = bytearray()
            for chunk in response.iter_content(chunk_size=16_384):
                if monotonic() > deadline or len(content) + len(chunk) > limit:
                    return None
                content.extend(chunk)
            return bytes(content), media_type
    except requests.RequestException:
        return None


def fetch(url):
    """Extract only the matching Telegram widget, with no generic page fallback."""
    ref = _reference(url)
    if not ref or not ref.accessible:
        return None
    # Read the canonical message path, including for links copied from /s/ and forum topics.
    suffix = "&single=1" if ref.single else ""
    for host in dict.fromkeys((ref.host, *_POST_HOSTS)):
        result = _read(f"https://{host}/{ref.message}?embed=1&mode=tme{suffix}", _MAX_EMBED, {"text/html"})
        if result:
            break
    else:
        return None
    parser = _PostWidget(ref.message)
    parser.feed(result[0].decode("utf-8", errors="replace"))
    parser.close()
    if not parser.finished or not (parser.text or parser.image or parser.video):
        return None
    text = re.sub(r"[^\S\n]+", " ", "".join(parser.text))
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text)).strip()
    if not (text or parser.image or parser.video):
        return None
    source = f"https://t.me/{ref.path}" + ("?single" if ref.single else "")
    channel = " ".join("".join(parser.author).split()) or f"@{ref.message.split('/')[0]}"
    return {"url": source, "text": text, "channel": channel, "image": parser.image, "video": parser.video}


def download_media(url, kind):
    """Return Telegram CDN media ready for multipart upload, or None."""
    kind = "image" if kind == "photo" else kind
    if kind not in _MIME or not _media_url(url, kind):
        return None
    max_bytes = 20_000_000 if kind == "video" else 10_000_000
    result = _read(url, max_bytes, _MIME[kind] | {"application/octet-stream"})
    if not result:
        return None
    data, mime = result
    signature = ""
    if kind == "video" and data[4:8] == b"ftyp":
        signature = "video/mp4"
    elif kind == "image":
        if data.startswith(b"\xff\xd8\xff"):
            signature = "image/jpeg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            signature = "image/png"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            signature = "image/webp"
    if signature and mime in (signature, "application/octet-stream"):
        return data, signature
    return None
