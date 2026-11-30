"""Durable calendar queue for explicitly approved Threads posts."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from threading import Lock
from urllib.parse import urlsplit

import reddit_post
import selected_publish
import social_post
import threads_discussion_alt
from social_api import SocialAPIError
from threads_api import ContainerPending, ThreadsPublisher, public_video_url
from vk_plan import MSK, stable_source


IMMOVABLE_STATES = ("queued", "sending", "sent", "uncertain", "partial")
_PUBLISHING_STATES = ("pending", "publishing", "unverified", "uncertain")
_PAST_DUE = timedelta(hours=6)
_STALE_CLAIM = timedelta(minutes=10)
_RETRY_DELAY = timedelta(seconds=65)
_MAX_ATTEMPTS = 3
_VIDEO_MAX_ATTEMPTS = 6
_runner = Lock()


def _path(bot):
    return Path(bot.DATA_DIR) / "threads_schedule.sqlite3"


@contextmanager
def _database(bot):
    path = _path(bot)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS queue (
            did INTEGER PRIMARY KEY, due TEXT NOT NULL, snapshot TEXT NOT NULL,
            state TEXT NOT NULL, attempt_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            sent_at TEXT)""")
        yield db


def _ledger(bot, did=None):
    path = Path(bot.DATA_DIR) / "threads_publications.sqlite3"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publications'").fetchone():
            return []
        if did is None:
            return db.execute("SELECT post_key,state,checked_at,url,media_id FROM publications WHERE state='sent'").fetchall()
        return db.execute("SELECT post_key,state,checked_at,url,media_id FROM publications WHERE post_key=?", (str(did),)).fetchall()


def _delivery_state(bot, did):
    rows = _ledger(bot, did)
    return rows[0]["state"] if rows else None


def _reply_key(did):
    return f"threads-video-reply:{did}"


def _video_item(snapshot):
    try:
        item = json.loads(snapshot)
    except (ValueError, TypeError):
        return None
    return item if isinstance(item, dict) and item.get("kind") == "video_discussion" else None


def _reply_receipt(bot, did):
    rows = _ledger(bot, _reply_key(did))
    return rows[0] if rows else None


def _can_retry_reply(receipt):
    return (receipt is None or receipt["state"] in ("ready", "failed") or
            (receipt["state"] == "unverified" and bool(receipt["media_id"])))


def _confirmed_video(publisher, did, item):
    return publisher.confirmed_media(did, text=item["video_caption"], video_url=item["video_url"])


def _confirmed_reply(publisher, did, item, primary):
    return publisher.confirmed_media(_reply_key(did), text=item["poll_text"],
                                     poll_options=item["poll_options"], reply_to_id=primary["media_id"])


def _video_receipts(bot, did, item):
    publisher = ThreadsPublisher(bot.DATA_DIR)
    primary = _confirmed_video(publisher, did, item)
    return primary, _confirmed_reply(publisher, did, item, primary) if primary else None


def active_draft_ids(bot):
    if not _path(bot).exists():
        return set()
    with _database(bot) as db:
        return {row[0] for row in db.execute("SELECT did FROM queue WHERE state NOT IN ('cancelled','sent')")}


def entry(bot, did):
    row = None
    if _path(bot).exists():
        with _database(bot) as db:
            row = db.execute("SELECT state,due,snapshot FROM queue WHERE did=?", (did,)).fetchone()
    delivery = _delivery_state(bot, did)
    if row and (item := _video_item(row["snapshot"])) and delivery == "sent":
        primary, reply = _video_receipts(bot, did, item)
        if not primary:
            return {"status": "review", "scheduled_at": row["due"]}
        if reply:
            return {"status": "sent", "scheduled_at": row["due"],
                    "main_url": primary["url"], "poll_url": reply["url"]}
        status = "sending" if row["state"] in ("queued", "sending") else "partial"
        can_retry = status == "partial" and _can_retry_reply(_reply_receipt(bot, did))
        if can_retry:
            try:
                _current(bot, did, item)
            except (SocialAPIError, social_post.SocialPostError, ValueError, KeyError):
                can_retry = False
        return {"status": status, "scheduled_at": row["due"], "main_url": primary["url"],
                "can_retry_poll": can_retry}
    if delivery == "sent":
        return {"status": "sent", "scheduled_at": row["due"] if row else None}
    if row and row["state"] == "sending":
        return {"status": "sending", "scheduled_at": row["due"]}
    if delivery in _PUBLISHING_STATES:
        return {"status": "uncertain", "scheduled_at": row["due"] if row else None}
    if row and row["state"] != "cancelled":
        return {"status": row["state"], "scheduled_at": row["due"]}
    return None


def calendar_rows(bot):
    rows = {}
    if _path(bot).exists():
        with _database(bot) as db:
            rows = {row["did"]: dict(row) for row in db.execute(
                "SELECT did,state,due,sent_at,snapshot FROM queue WHERE state!='cancelled'")}
    # A confirmed provider receipt survives even if the queue worker stopped before marking it sent.
    deliveries = {delivery["post_key"]: delivery for delivery in _ledger(bot)}
    for key, delivery in deliveries.items():
        if not key.isascii() or not key.isdigit() or len(key) > 16:
            continue
        did = int(key)
        row = rows.setdefault(did, {"did": did, "due": None})
        if item := _video_item(row.get("snapshot")):
            primary, reply = _video_receipts(bot, did, item)
            if not primary:
                row.update(state="review", sent_at=None)
                continue
            if not reply or _reply_key(did) not in deliveries:
                row.update(state="sending" if row["state"] in ("queued", "sending") else "partial", sent_at=None)
                continue
            delivery = deliveries[_reply_key(did)]
        row.update(state="sent", sent_at=datetime.fromtimestamp(delivery["checked_at"], MSK).isoformat())
    for row in rows.values():
        row.pop("snapshot", None)
    return rows.values()


def draft_preview(bot, did):
    draft = bot.get_draft(did) or {}
    source = bot._threads_draft_source(draft)
    cached = (draft.get("social_posts") or {}).get("threads") or {}
    if (not cached.get("from_draft") or cached.get("version") != social_post.VERSION
            or cached.get("source_hash") != reddit_post.source_hash(source)):
        raise SocialAPIError("Предпросмотр Threads устарел. Подготовь его заново.")
    prepared = social_post.validate(cached.get("prepared"), "threads", source)
    item = {"source": stable_source(source), "text": social_post.publishable_text(prepared, "threads", source), "prepared": prepared,
            "version": social_post.VERSION, "region": source.get("region", "unclear"),
            "awaits_telegram_url": bool(source.get("awaits_telegram_url"))}
    return draft, source, prepared, item


def _discussion_snapshot(draft, source):
    cached = draft.get("threads_discussion_alt") or {}
    stamp = stable_source(source)
    if cached.get("version") != threads_discussion_alt.VERSION or cached.get("source") != stamp:
        raise SocialAPIError("Предпросмотр дискуссии устарел. Подготовь его заново.")
    source = {**source, "region": cached.get("region", "unclear")}
    prepared = threads_discussion_alt.validate(cached.get("prepared"), source)
    item = {"kind": "discussion", "source": stamp, "text": threads_discussion_alt.render(prepared, source),
            "prepared": prepared, "version": threads_discussion_alt.VERSION, "region": source["region"],
            "awaits_telegram_url": bool(source.get("awaits_telegram_url")), "poll_options": prepared["options"]}
    return source, prepared, item


def discussion_preview(bot, did):
    draft = bot.get_draft(did) or {}
    source, prepared, item = _discussion_snapshot(draft, bot._threads_draft_source(draft))
    return draft, source, prepared, item


def _video_discussion_snapshot(draft, source):
    source, prepared, item = _discussion_snapshot(draft, source)
    if source.get("awaits_telegram_url") or not source.get("source_url"):
        raise SocialAPIError("Для обсуждения с видео нужна публичная ссылка на оригинал.")
    try:
        original = reddit_post.source_url(source["source_url"])
        if urlsplit(original).hostname.rstrip(".") == "api.telegram.org":
            raise reddit_post.RedditPostError("Telegram file link")
    except reddit_post.RedditPostError:
        raise SocialAPIError("Для обсуждения с видео нужна публичная ссылка на оригинал.") from None
    for ref in selected_publish.videos(draft):
        try:
            video_url = public_video_url(ref)
            break
        except SocialAPIError:
            continue
    else:
        raise SocialAPIError("У этого поста нет публичного файла MP4 или MOV для Threads.")
    cue = ("Poll in the first reply." if social_post.target_language("threads", source) == "en"
           else "Опрос — в первом ответе.")
    caption = f"{prepared['lead']}\n\n{cue}" + social_post.source_footer(source, "threads")
    if social_post.measured_text("threads", caption) > social_post.TEXT_LIMITS["threads"]:
        raise SocialAPIError("Подпись с оригиналом превышает лимит Threads. Подготовь более короткий текст.")
    return source, prepared, {**item, "kind": "video_discussion", "text": caption,
                              "videos": [video_url], "video_url": video_url, "video_caption": caption,
                              "poll_text": prepared["question"]}


def video_discussion_preview(bot, did):
    draft = bot.get_draft(did) or {}
    source, prepared, item = _video_discussion_snapshot(draft, bot._threads_draft_source(draft))
    return draft, source, prepared, item


def _current(bot, did, item):
    draft = bot.get_draft(did) or {}
    source = bot._threads_draft_source(draft)
    if item.get("kind") in ("discussion", "video_discussion"):
        snapshot = _video_discussion_snapshot if item["kind"] == "video_discussion" else _discussion_snapshot
        source, _, expected = snapshot(draft, source)
        if item != expected:
            raise SocialAPIError("Дискуссия Threads изменилась. Подготовь новый предпросмотр.")
        return draft, source
    cached = (draft.get("social_posts") or {}).get("threads") or {}
    if (item["version"] != social_post.VERSION or not cached.get("from_draft")
            or cached.get("version") != item["version"] or cached.get("prepared") != item["prepared"]
            or stable_source(source) != item["source"]
            or bool(source.get("awaits_telegram_url")) != item["awaits_telegram_url"]):
        raise SocialAPIError("Пост изменился. Подготовь новый предпросмотр Threads.")
    source = {**source, "region": item["region"]}
    if not item["text"] or social_post.publishable_text(item["prepared"], "threads", source) != item["text"]:
        raise SocialAPIError("Текст Threads изменился. Подготовь новый предпросмотр.")
    return draft, source


def schedule_preview(bot, did, item, due):
    if due.tzinfo is None:
        raise SocialAPIError("Укажи дату и время по Москве.")
    due = due.astimezone(MSK)
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        if due <= datetime.now(MSK):
            raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
        _current(bot, did, item)
        old = db.execute("SELECT state FROM queue WHERE did=?", (did,)).fetchone()
        if old and old["state"] in IMMOVABLE_STATES:
            raise SocialAPIError("Пост уже есть в плане Threads. Проверь расписание.")
        if _delivery_state(bot, did) in ("sent", *_PUBLISHING_STATES):
            raise SocialAPIError("Пост уже отправлялся в Threads. Проверь публикацию перед повтором.")
        if db.execute("SELECT 1 FROM queue WHERE due=? AND state IN ('queued','sending') AND did<>?",
                      (due.isoformat(), did)).fetchone():
            raise SocialAPIError("В это время уже запланирован другой пост Threads. Выбери другой слот.")
        db.execute("INSERT OR REPLACE INTO queue (did,due,snapshot,state) VALUES(?,?,?,'queued')",
                   (did, due.isoformat(), json.dumps(item, ensure_ascii=False)))


def cancel(bot, did):
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        if _delivery_state(bot, did) in ("sent", *_PUBLISHING_STATES):
            raise SocialAPIError("Отправка Threads уже началась. Проверь публикацию.")
        if not db.execute("UPDATE queue SET state='cancelled' WHERE did=? AND state IN ('queued','review','waiting_telegram')",
                          (did,)).rowcount:
            raise SocialAPIError("У этого поста нет ожидающей публикации Threads.")


def retry_poll(bot, did):
    """Requeue only the reply of a confirmed video with a safe ledger state."""
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT snapshot,state FROM queue WHERE did=?", (did,)).fetchone()
        item = _video_item(row["snapshot"]) if row else None
        if (not item or row["state"] != "partial" or not _can_retry_reply(_reply_receipt(bot, did))
                or not _confirmed_video(ThreadsPublisher(bot.DATA_DIR), did, item)):
            raise SocialAPIError("Повтор для опроса Threads недоступен. Проверь ветку вручную.")
        _current(bot, did, item)
        db.execute("UPDATE queue SET state='queued',due=?,attempt_at=NULL,attempts=0 WHERE did=?",
                   (datetime.now(MSK).isoformat(), did))


def _outgoing(bot, did, item):
    draft, source = _current(bot, did, item)
    if not item["awaits_telegram_url"]:
        return item["text"]
    published = draft.get("published") or {}
    ids = published.get("message_ids") or []
    if not ids or published.get("chat_id") != bot.CHANNEL_ID:
        return None
    try:
        url = reddit_post.source_url(bot.channel_post_url(ids[0]))
    except reddit_post.RedditPostError:
        raise SocialAPIError("Публичная ссылка на пост Telegram недоступна.") from None
    source = {**source, "source_url": url, "awaits_telegram_url": False}
    if item.get("kind") == "discussion":
        return threads_discussion_alt.render(item["prepared"], source)
    return social_post.publishable_text(item["prepared"], "threads", source)


def _finish(bot, did, attempt, state, *, retry_at=None, sent_at=None, message=None):
    with _database(bot) as db:
        changed = db.execute("UPDATE queue SET state=?,attempt_at=?,sent_at=? "
                             "WHERE did=? AND state='sending' AND attempt_at=?",
                             (state, retry_at.isoformat() if retry_at else None,
                              sent_at.isoformat() if sent_at else None, did, attempt)).rowcount
    if changed and message:
        _notify(bot, did, message)


def _notify(bot, did, message):
    bot.tg_send(bot.OWNER_CHAT_ID, f"Threads · #{did}: {message}")


def _recovered_state(bot, row, now):
    did = row["did"]
    delivery = _delivery_state(bot, did)
    if delivery != "sent":
        return "uncertain" if delivery in _PUBLISHING_STATES else "review"
    item = _video_item(row["snapshot"])
    if not item:
        return "sent"
    primary, reply = _video_receipts(bot, did, item)
    if not primary:
        return "review"
    if reply:
        return "sent"
    if (now - datetime.fromisoformat(row["due"]) <= _PAST_DUE
            and row["attempts"] < _VIDEO_MAX_ATTEMPTS and _can_retry_reply(_reply_receipt(bot, did))):
        return "queued"
    return "partial"


def _claim(bot, now):
    stale = []
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT did,due,snapshot,attempts FROM queue WHERE state='sending' AND attempt_at<=?",
                              ((now - _STALE_CLAIM).isoformat(),)).fetchall():
            did = row["did"]
            state = _recovered_state(bot, row, now)
            db.execute("UPDATE queue SET state=?,attempt_at=NULL WHERE did=?", (state, did))
            if state not in ("sent", "queued"):
                stale.append((did, state))
        job = db.execute("SELECT * FROM queue WHERE state='queued' AND due<=? "
                         "AND (attempt_at IS NULL OR attempt_at<=?) ORDER BY due LIMIT 1",
                         (now.isoformat(), now.isoformat())).fetchone()
        if job:
            db.execute("UPDATE queue SET state='sending',attempt_at=?,attempts=attempts+1 WHERE did=?",
                       (now.isoformat(), job["did"]))
    return job, stale


def tick(bot, now=None):
    if not _path(bot).exists() or not _runner.acquire(blocking=False):
        return
    try:
        _tick(bot, (now or datetime.now(MSK)).astimezone(MSK))
    finally:
        _runner.release()


def _publish_video_thread(publisher, did, item, before_publish):
    primary = _confirmed_video(publisher, did, item)
    if not primary:
        if publisher.confirmed_media(did):
            raise SocialAPIError("Для этой новости уже опубликован другой вариант Threads.")
        publisher.publish(did, item["video_caption"], video_url=item["video_url"], before_publish=before_publish)
        primary = _confirmed_video(publisher, did, item)
    if not primary:
        raise SocialAPIError("Публикация видео Threads пока не подтверждена.")

    def before_reply():
        before_publish()
        if _confirmed_video(publisher, did, item) != primary:
            raise SocialAPIError("Не удалось заново подтвердить видео для ответа Threads.")

    before_reply()
    reply = _confirmed_reply(publisher, did, item, primary)
    if not reply:
        publisher.publish(_reply_key(did), item["poll_text"], poll_options=item["poll_options"],
                          reply_to_id=primary["media_id"], before_publish=before_reply)
        reply = _confirmed_reply(publisher, did, item, primary)
    if not reply:
        raise SocialAPIError("Публикация опроса Threads пока не подтверждена.")
    return f"Видео: {primary['url']}\nОпрос: {reply['url']}"


def _review_or_partial(bot, did, attempt, item, message):
    primary, reply = _video_receipts(bot, did, item) if item else (None, None)
    if primary and reply:
        _finish(bot, did, attempt, "sent", sent_at=datetime.now(MSK))
    elif primary:
        _finish(bot, did, attempt, "partial",
                message=f"видео опубликовано. Опрос требует проверки.\n{primary['url']}\n{message}")
    else:
        _finish(bot, did, attempt, "review", message=message)


def _tick(bot, now):
    row, stale = _claim(bot, now)
    for did, state in stale:
        if state == "partial":
            _notify(bot, did, "видео опубликовано. Проверь опрос в календаре после перезапуска.")
        else:
            _notify(bot, did, "проверь результат в Threads." if state == "uncertain" else "после перезапуска требуется новый просмотр.")
    if not row:
        return
    did = row["did"]
    attempt = now.isoformat()
    video = _video_item(row["snapshot"])
    if now - datetime.fromisoformat(row["due"]) > _PAST_DUE:
        _review_or_partial(bot, did, attempt, video,
                           "назначенное время прошло больше шести часов назад. Проверь календарь.")
        return
    try:
        item = json.loads(row["snapshot"])
        text = _outgoing(bot, did, item)
    except (SocialAPIError, social_post.SocialPostError, ValueError, KeyError):
        _review_or_partial(bot, did, attempt, video,
                           "текст или источник изменился либо недоступен. Проверь заново в календаре.")
        return
    if text is None:
        _finish(bot, did, attempt, "waiting_telegram",
                message="ждёт Telegram. В назначенное время ссылки ещё не было. Выбери новую дату в календаре.")
        return

    def before_publish():
        with _database(bot) as db:
            valid_claim = db.execute("SELECT 1 FROM queue WHERE did=? AND state='sending' AND attempt_at=?",
                                     (did, attempt)).fetchone()
        if not valid_claim:
            raise SocialAPIError("Это задание Threads уже закрыто или перенесено.")
        if _outgoing(bot, did, item) != text:
            raise SocialAPIError("Пост или ссылка изменились во время отправки Threads.")

    try:
        publisher = ThreadsPublisher(bot.DATA_DIR)
        if video:
            receipt = _publish_video_thread(publisher, did, item, before_publish)
        else:
            poll = {"poll_options": item["poll_options"]} if item.get("kind") == "discussion" else {}
            receipt = publisher.publish(did, text, before_publish=before_publish, **poll)
    except ContainerPending:
        # The provider has created a container only. Its saved ID and duplicate guard are reused.
        max_attempts = _VIDEO_MAX_ATTEMPTS if video else _MAX_ATTEMPTS
        if row["attempts"] + 1 < max_attempts:
            retry_at = max(now, datetime.now(MSK)) + _RETRY_DELAY
            _finish(bot, did, attempt, "queued", retry_at=retry_at)
            return
        _review_or_partial(bot, did, attempt, video, "Threads не завершил подготовку. Проверь пост в календаре.")
    except Exception as exc:
        delivery = _delivery_state(bot, did)
        if delivery == "sent":
            if video:
                _review_or_partial(bot, did, attempt, video, "Проверь ответ с опросом в календаре и в самой ветке.")
            else:
                _finish(bot, did, attempt, "sent", sent_at=max(now, datetime.now(MSK)))
        elif delivery in _PUBLISHING_STATES or not isinstance(exc, SocialAPIError):
            _finish(bot, did, attempt, "uncertain",
                    message="результат не подтверждён. Проверь ленту Threads перед повтором.")
        else:
            _finish(bot, did, attempt, "review", message=str(exc))
    else:
        _finish(bot, did, attempt, "sent", sent_at=max(now, datetime.now(MSK)),
                message=f"публикация подтверждена.\n{receipt}")
