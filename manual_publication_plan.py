"""Owner-approved private reminders for manually publishing on Instagram and Reddit."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from urllib.parse import unquote, urlsplit

import distribution
import publication_mini_app
import reddit_post
import social_post
from social_api import SocialAPIError
from vk_plan import MSK, stable_source


PLATFORMS = ("instagram", "reddit")
LABELS = {"instagram": "Instagram", "reddit": "Reddit"}
TARGETS = {"instagram": "https://www.instagram.com/", "reddit": reddit_post.SUBMIT_URL}
REDDIT_VERSION = 1
_LOCKED_STATES = ("queued", "sending", "manual_due", "manual_done", "uncertain")
_STALE_CLAIM = timedelta(minutes=10)
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{8,512}={0,2}")
_runner = Lock()


def _path(bot):
    return Path(bot.DATA_DIR) / "manual_publication_schedule.sqlite3"


@contextmanager
def _database(bot):
    path = _path(bot)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS queue (
            platform TEXT NOT NULL, did INTEGER NOT NULL, due TEXT NOT NULL,
            snapshot TEXT NOT NULL, state TEXT NOT NULL, attempt_at TEXT,
            delivery_text TEXT, sent_at TEXT, PRIMARY KEY(platform,did))""")
        yield db


def _check_platform(platform):
    if platform not in PLATFORMS:
        raise SocialAPIError("Для этой площадки нет ручного напоминания.")


def _source(bot, draft, platform):
    source = bot._network_draft_source(draft, platform)
    url = source.get("source_url") or ""
    if platform == "reddit" and (not url or source.get("awaits_telegram_url")):
        raise SocialAPIError("Для комплекта Reddit добавь в черновик публичный первоисточник.")
    if url:
        try:
            url = reddit_post.source_url(url)
        except reddit_post.RedditPostError as exc:
            raise SocialAPIError(str(exc)) from None
        host = urlsplit(url).hostname.rstrip(".")
        token = getattr(bot, "BOT_TOKEN", "")
        if host == "api.telegram.org" or (token and token in unquote(url)):
            raise SocialAPIError("Добавь публичную ссылку на источник новости.")
        source = {**source, "source_url": url}
    return source


def _cached(draft, platform):
    if platform == "reddit":
        return draft.get("calendar_reddit") or {}, REDDIT_VERSION
    return (draft.get("social_posts") or {}).get(platform) or {}, social_post.VERSION


def prepare_reddit(bot, did):
    """Generate and cache an English preview independently of the chat workflow."""
    if not bot._reddit_post_lock.acquire(blocking=False):
        raise SocialAPIError("Английская версия уже готовится. Попробуй через минуту.")
    try:
        draft = bot.get_draft(did) or {}
        source = _source(bot, draft, "reddit")
        stamp = stable_source(source)
        saved, version = _cached(draft, "reddit")
        if saved.get("version") == version and saved.get("source_hash") == stamp:
            return reddit_post.validate(saved.get("prepared"))
        # A version produced in the chat can be reused if its full source is identical.
        standard = reddit_post.snapshot(source["title"], source["body"], source["source_url"])
        legacy = draft.get("reddit_post") or {}
        prepared = (reddit_post.validate(legacy.get("prepared"))
                    if legacy.get("version") == 1 and legacy.get("source_hash") == reddit_post.source_hash(standard)
                    else reddit_post.prepare(standard, client=bot.client))
        with bot._drafts_lock:
            drafts = bot.load_drafts()
            current = next((item for item in drafts if item["id"] == did), {})
            if stable_source(_source(bot, current, "reddit")) != stamp:
                raise SocialAPIError("Черновик изменился во время подготовки Reddit. Открой предпросмотр заново.")
            current["calendar_reddit"] = {"version": version, "source_hash": stamp, "prepared": prepared}
            bot._save_json(bot.DRAFTS_PATH, drafts)
        return prepared
    except reddit_post.RedditPostError as exc:
        raise SocialAPIError(str(exc)) from None
    finally:
        bot._reddit_post_lock.release()


def approved_image(bot, draft, platform):
    """Only offer an existing English or language-neutral cover supplied by the bot."""
    try:
        ref = distribution.image_id(bot, draft, platform)
    except (distribution.DistributionError, reddit_post.RedditPostError):
        return None
    return ref if isinstance(ref, str) and _FILE_ID.fullmatch(ref) else None


def _render(platform, prepared, source, images):
    if platform == "reddit":
        text = prepared["title"] + "\n\n" + reddit_post.body_markdown(prepared, source)
        notes = "Текст для обложки (EN):\n" + "\n".join(
            prepared[name] for name in ("cover_headline", "cover_subline") if prepared[name])
        if not images:
            notes += "\n\nДля поста с изображением понадобится английская обложка."
        return text, notes
    text = social_post.publishable_text(prepared, platform, source)
    if not text:
        return "", ""
    notes = social_post.visual_plan(prepared)
    if prepared["format"] in ("carousel", "reels"):
        notes += "\n\nКарточки или ролик нужно подготовить перед публикацией."
    elif not images:
        notes += "\n\nДля публикации в Instagram понадобится готовое изображение или видео."
    return text, notes


def draft_preview(bot, platform, did, mode="text"):
    _check_platform(platform)
    if mode not in ("text", "image"):
        raise SocialAPIError("Выбери текстовый комплект или комплект с готовой обложкой.")
    draft = bot.get_draft(did) or {}
    source = _source(bot, draft, platform)
    saved, version = _cached(draft, platform)
    stamp = stable_source(source) if platform == "reddit" else reddit_post.source_hash(source)
    if (saved.get("version") != version or saved.get("source_hash") != stamp
            or (platform == "instagram" and not saved.get("from_draft"))):
        raise SocialAPIError(f"Предпросмотр {LABELS[platform]} ещё не готов или устарел.")
    prepared = (reddit_post.validate(saved.get("prepared")) if platform == "reddit"
                else social_post.validate(saved.get("prepared"), platform, source))
    images = []
    if mode == "image":
        ref = approved_image(bot, draft, platform)
        if not ref:
            raise SocialAPIError("Готовая проверенная обложка недоступна. Выбери комплект с текстом.")
        images.append(ref)
    text, notes = _render(platform, prepared, source, images)
    item = {"source": stable_source(source), "text": text, "notes": notes, "prepared": prepared,
            "version": version, "awaits_telegram_url": bool(source.get("awaits_telegram_url")),
            "target_url": TARGETS[platform], "images": images, "mode": mode}
    return draft, source, prepared, item


def active_draft_ids(bot):
    if not _path(bot).exists():
        return set()
    with _database(bot) as db:
        return {row[0] for row in db.execute("SELECT did FROM queue WHERE state NOT IN ('cancelled','manual_done')")}


def entry(bot, platform, did):
    if not _path(bot).exists():
        return None
    with _database(bot) as db:
        row = db.execute("SELECT state,due FROM queue WHERE platform=? AND did=? AND state!='cancelled'",
                         (platform, did)).fetchone()
    return {"status": row["state"], "scheduled_at": row["due"]} if row else None


def calendar_rows(bot):
    if not _path(bot).exists():
        return []
    with _database(bot) as db:
        return [dict(row) for row in db.execute(
            "SELECT platform,did,state,due,sent_at FROM queue WHERE state!='cancelled'")]


def delivered_material(bot, platform, did):
    """Read the exact text delivered at the chosen time, including the resolved link."""
    if not _path(bot).exists():
        return None
    with _database(bot) as db:
        row = db.execute("SELECT snapshot,delivery_text FROM queue WHERE platform=? AND did=? "
                         "AND state IN ('manual_due','manual_done')", (platform, did)).fetchone()
    if row:
        return {**json.loads(row["snapshot"]), "text": row["delivery_text"], "awaits_telegram_url": False}
    return None


def schedule_preview(bot, platform, did, item, due):
    _check_platform(platform)
    if due.tzinfo is None:
        raise SocialAPIError("Укажи дату и время по Москве.")
    due = due.astimezone(MSK)
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        if due <= datetime.now(MSK):
            raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
        if draft_preview(bot, platform, did, item["mode"])[3] != item or not item["text"]:
            raise SocialAPIError("Предпросмотр изменился. Открой его заново.")
        existing = db.execute("SELECT state FROM queue WHERE platform=? AND did=?", (platform, did)).fetchone()
        if existing and existing["state"] in _LOCKED_STATES:
            raise SocialAPIError(f"У этого поста уже есть запись {LABELS[platform]}. Проверь календарь.")
        db.execute("INSERT OR REPLACE INTO queue (platform,did,due,snapshot,state) VALUES(?,?,?,?,'queued')",
                   (platform, did, due.isoformat(), json.dumps(item, ensure_ascii=False)))


def cancel(bot, platform, did):
    _check_platform(platform)
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("UPDATE queue SET state='cancelled' WHERE platform=? AND did=? "
                             "AND state IN ('queued','review','waiting_telegram','manual_due','uncertain')",
                             (platform, did)).rowcount
        if not changed:
            raise SocialAPIError("У этого поста нет напоминания, которое можно снять.")


def mark_published(bot, platform, did, now=None):
    _check_platform(platform)
    now = (now or datetime.now(MSK)).astimezone(MSK)
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("UPDATE queue SET state='manual_done',sent_at=? WHERE platform=? AND did=? "
                             "AND due<=? AND state='manual_due'", (now.isoformat(), platform, did, now.isoformat())).rowcount
        if not changed:
            raise SocialAPIError("После времени напоминания можно отметить, что пост опубликован вручную.")


def _current(bot, platform, did, item):
    draft = bot.get_draft(did) or {}
    source = _source(bot, draft, platform)
    saved, version = _cached(draft, platform)
    if (item["version"] != version or saved.get("version") != version
            or stable_source(source) != item["source"] or saved.get("prepared") != item["prepared"]
            or bool(source.get("awaits_telegram_url")) != item["awaits_telegram_url"]
            or (platform == "instagram" and not saved.get("from_draft"))):
        raise SocialAPIError("Черновик или его адаптация изменились. Подготовь новый предпросмотр.")
    current_media = [draft.get("photo"), (draft.get("localized_image") or {}).get("photo_en")]
    if any(ref not in current_media for ref in item["images"]):
        raise SocialAPIError("Обложка изменилась. Подготовь новый предпросмотр.")
    if _render(platform, item["prepared"], source, item["images"]) != (item["text"], item["notes"]):
        raise SocialAPIError("Комплект изменился. Подготовь новый предпросмотр.")
    if not item["awaits_telegram_url"]:
        return item["text"]
    published = draft.get("published") or {}
    ids = published.get("message_ids") or []
    if not ids or published.get("chat_id") != bot.CHANNEL_ID:
        return None
    url = reddit_post.source_url(bot.channel_post_url(ids[0]))
    return _render(platform, item["prepared"], {**source, "source_url": url, "awaits_telegram_url": False}, item["images"])[0]


def _finish(bot, job, status, *, text=None):
    with _database(bot) as db:
        return db.execute("UPDATE queue SET state=?,delivery_text=? WHERE platform=? AND did=? "
                          "AND state='sending' AND attempt_at=?",
                          (status, text, job["platform"], job["did"], job["attempt_at"])).rowcount


def _notify(bot, platform, did, message):
    bot.tg_send(bot.OWNER_CHAT_ID, f"{LABELS[platform]} · #{did}: {message}")


def _claim(bot, now):
    stamp = now.isoformat()
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        stale = db.execute("SELECT platform,did FROM queue WHERE state='sending' AND attempt_at<=?",
                           ((now - _STALE_CLAIM).isoformat(),)).fetchall()
        db.execute("UPDATE queue SET state='uncertain' WHERE state='sending' AND attempt_at<=?",
                   ((now - _STALE_CLAIM).isoformat(),))
        row = db.execute("SELECT * FROM queue WHERE state='queued' AND due<=? ORDER BY due,platform,did LIMIT 1",
                         (stamp,)).fetchone()
        if row:
            db.execute("UPDATE queue SET state='sending',attempt_at=? WHERE platform=? AND did=?",
                       (stamp, row["platform"], row["did"]))
    return ({**dict(row), "attempt_at": stamp} if row else None), stale


def _deliver(bot, job, item, text):
    platform, did = job["platform"], job["did"]
    with _database(bot) as db:
        if not db.execute("SELECT 1 FROM queue WHERE platform=? AND did=? AND state='sending' AND attempt_at=?",
                          (platform, did, job["attempt_at"])).fetchone():
            return
    rows = [[{"text": f"Открыть {LABELS[platform]}", "url": TARGETS[platform]}]]
    if button := publication_mini_app.button():
        rows.append([button])
    # One file keeps the full approved material together without Telegram message truncation.
    content = f"{text}\n\n-----\n{item['notes']}".encode("utf-8")
    name = f"fpsgirls_{platform}_{did}." + ("md" if platform == "reddit" else "txt")
    result = bot.tg_api_multipart("sendDocument", {
        "chat_id": str(bot.OWNER_CHAT_ID), "caption": f"{LABELS[platform]} · #{did}: время ручной публикации. Текст и материалы в файле.",
        "reply_markup": json.dumps({"inline_keyboard": rows}, ensure_ascii=False),
    }, {"document": (name, content, "text/plain")}) or {}
    if not result.get("ok") or not (result.get("result") or {}).get("message_id"):
        state = "review" if result.get("ok") is False else "uncertain"
        if _finish(bot, job, state):
            _notify(bot, platform, did, "доставка комплекта не подтверждена. Открой запись в календаре.")
        return
    if _finish(bot, job, "manual_due", text=text) and item["images"]:
        photo = bot.tg_api("sendPhoto", chat_id=bot.OWNER_CHAT_ID, photo=item["images"][0],
                           caption=f"{LABELS[platform]} · #{did}: обложка из предпросмотра.") or {}
        if not photo.get("ok"):
            _notify(bot, platform, did, "текст доставлен. Обложку можно посмотреть в календаре.")


def tick(bot, now=None):
    if not _path(bot).exists() or not _runner.acquire(blocking=False):
        return
    try:
        job, stale = _claim(bot, (now or datetime.now(MSK)).astimezone(MSK))
        for row in stale:
            _notify(bot, row["platform"], row["did"], "проверь доставку напоминания в чате и запись в календаре.")
        if not job:
            return
        platform, did = job["platform"], job["did"]
        try:
            item = json.loads(job["snapshot"])
            text = _current(bot, platform, did, item)
        except (SocialAPIError, social_post.SocialPostError, reddit_post.RedditPostError, ValueError, KeyError):
            if _finish(bot, job, "review"):
                _notify(bot, platform, did, "текст, источник или обложка изменились. Проверь комплект в календаре.")
            return
        if text is None:
            if _finish(bot, job, "waiting_telegram"):
                _notify(bot, platform, did, "к назначенному времени ссылки Telegram ещё не было. Выбери новую дату в календаре.")
            return
        try:
            _deliver(bot, job, item, text)
        except Exception:
            if _finish(bot, job, "uncertain"):
                _notify(bot, platform, did, "доставка комплекта не подтверждена. Открой запись в календаре.")
    finally:
        _runner.release()
