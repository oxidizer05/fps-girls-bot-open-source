"""Private, durable editorial examples. Collection only; no model or publishing."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl, urlsplit

import seen


def now():
    return datetime.now(timezone.utc).isoformat()


def safe_url(url):
    if not isinstance(url, str) or re.search(r"[\s<>\\]", url):
        raise ValueError("A public source URL is required")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("A public source URL is required")
    if parsed.hostname.lower() == "api.telegram.org" or any(
            re.search(r"token|secret|api.?key|password|authorization|^code$", key, re.I)
            for key, _ in parse_qsl(parsed.query)):
        raise ValueError("Credential-bearing URLs are not editorial examples")
    return seen.normalize(url)


def clean_text(text):
    def link(match):
        value = match.group(0)
        try:
            safe_url(value)
            return value
        except ValueError:
            return "[служебная ссылка удалена]"
    return re.sub(r"https?://[^\s<>]+", link, text or "")


def identity(url):
    return hashlib.sha256(safe_url(url).encode()).hexdigest()


def source_info(url):
    parsed = urlsplit(url)
    host = parsed.hostname.lower()
    parts = [part for part in parsed.path.split("/") if part]
    platform = {"x.com": "X", "twitter.com": "X", "instagram.com": "Instagram",
                "threads.com": "Threads", "threads.net": "Threads", "t.me": "Telegram"}.get(host, host)
    author = ""
    if parts and platform in ("X", "Threads", "Telegram") and parts[0] not in ("c", "s", "i"):
        author = parts[0].lstrip("@")
    elif len(parts) > 1 and parts[0] == "s" and platform == "Telegram":
        author = parts[1]
    return platform, author


@contextmanager
def database(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS examples (
                id TEXT PRIMARY KEY, source_url TEXT NOT NULL,
                platform TEXT NOT NULL, author TEXT NOT NULL, selected_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                example_id TEXT NOT NULL REFERENCES examples(id),
                kind TEXT NOT NULL, draft_id INTEGER, at TEXT NOT NULL,
                payload TEXT NOT NULL, fingerprint TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS example_events ON events(example_id,id);
            CREATE TABLE IF NOT EXISTS publications (
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                example_id TEXT NOT NULL REFERENCES examples(id),
                PRIMARY KEY(chat_id,message_id)
            );
        """)
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def _event(conn, example_id, kind, payload, draft_id=None, at=None):
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    stamp = hashlib.sha256(json.dumps([example_id, kind, draft_id, payload],
                            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    latest = conn.execute("SELECT fingerprint FROM events WHERE example_id=? ORDER BY id DESC LIMIT 1",
                          (example_id,)).fetchone()
    if latest and latest[0] == stamp:
        return
    conn.execute("INSERT INTO events(example_id,kind,draft_id,at,payload,fingerprint) VALUES(?,?,?,?,?,?)",
                 (example_id, kind, draft_id, at or now(), encoded, stamp))


def select(path, url):
    url = safe_url(url)
    key = identity(url)
    platform, author = source_info(url)
    at = now()
    with database(path) as conn:
        conn.execute("INSERT OR IGNORE INTO examples(id,source_url,platform,author,selected_at) VALUES(?,?,?,?,?)",
                     (key, url, platform, author, at))
        _event(conn, key, "link_selected", {"source_url": url}, at=at)
    return key


def record_source(path, key, text, method):
    with database(path) as conn:
        if not conn.execute("SELECT 1 FROM examples WHERE id=?", (key,)).fetchone():
            return False
        value = clean_text(text)
        _event(conn, key, "source_read", {"text": value[:16000], "truncated": len(value) > 16000,
                                          "method": method})
    return True


def snapshot(draft):
    value = {"title": clean_text(draft.get("title")), "body": clean_text(draft.get("body")),
             "format": draft.get("format"), "source_url": clean_text(draft.get("source_url")),
             "footer": clean_text(draft.get("footer")), "tags": draft.get("tags") or [],
             "media": {"has_photo": bool(draft.get("photo") or draft.get("photos")),
                       "has_video": bool(draft.get("video") or draft.get("video_clips")),
                       "cover_origin": draft.get("cover_origin")}}
    return value


def record_draft(path, draft, kind, instructions="", previous_body=None):
    key = draft.get("editorial_example_id")
    if not key:
        return False
    payload = snapshot(draft)
    if instructions:
        payload["instructions"] = clean_text(instructions)
    if previous_body is not None:
        payload["previous_body"] = clean_text(previous_body)
    published = draft.get("published") or {}
    if kind == "published":
        if not published.get("chat_id") or not published.get("message_ids"):
            return False
        payload["publication"] = {"chat_id": published["chat_id"], "message_ids": published["message_ids"],
                                  "at": published.get("at")}
        if draft.get("editorial_published_text"):
            payload["text_representation"] = clean_text(draft["editorial_published_text"])
    with database(path) as conn:
        if not conn.execute("SELECT 1 FROM examples WHERE id=?", (key,)).fetchone():
            return False
        _event(conn, key, kind, payload, draft.get("id"))
        if kind == "published":
            for mid in published["message_ids"]:
                conn.execute("INSERT OR IGNORE INTO publications(chat_id,message_id,example_id) VALUES(?,?,?)",
                             (int(published["chat_id"]), int(mid), key))
    return True


def record_publication_edit(path, chat_id, message_id, text):
    if not text or not text.strip() or not Path(path).exists():
        return False
    with database(path) as conn:
        row = conn.execute("SELECT example_id FROM publications WHERE chat_id=? AND message_id=?",
                           (chat_id, message_id)).fetchone()
        if not row:
            return False
        _event(conn, row[0], "published_edit", {"text": clean_text(text), "chat_id": chat_id,
                                               "message_id": message_id, "format": "markdown"})
    return True


def summary(path):
    with database(path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM examples").fetchone()[0]
        drafted = conn.execute("SELECT COUNT(DISTINCT example_id) FROM events WHERE kind='draft_created'").fetchone()[0]
        published = conn.execute("SELECT COUNT(DISTINCT example_id) FROM events WHERE kind='published'").fetchone()[0]
        revisions = conn.execute("SELECT COUNT(*) FROM events WHERE kind IN ('owner_edit','model_rewrite','published_edit')").fetchone()[0]
    return {"selected": total, "drafted": drafted, "published": published, "revisions": revisions}


def export(path):
    with database(path) as conn:
        examples = [dict(row) for row in conn.execute("SELECT * FROM examples ORDER BY selected_at,id")]
        events = [dict(row) for row in conn.execute("SELECT id,example_id,kind,draft_id,at,payload FROM events ORDER BY id")]
    for event in events:
        event["payload"] = json.loads(event["payload"])
    return {"version": 1, "exported_at": now(),
            "interpretation": {"link_selected": "Owner selected the topic; copy is not yet approved.",
                               "published": "Successfully published to the owner's Telegram channel.",
                               "unpublished_or_deleted": "Not evidence of rejection.",
                               "selection_reason": "Unknown unless explicitly supplied by the owner."},
            "examples": examples, "events": events}
