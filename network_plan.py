"""Confirmed calendar posts for Discord, Facebook and X."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock

import distribution
import facebook_clip_media
import reddit_post
import selected_publish
import social_post
from social_api import ApifyPending, FacebookVideoPending, SocialAPI, SocialAPIError
from vk_plan import MSK, stable_source


PLATFORMS = ("discord", "facebook", "x")
_BLOCKED = ("queued", "sending", "checking", "sent", "uncertain")
_UNCERTAIN = ("pending", "uncertain")
_LATE = timedelta(hours=6)
_STALE = timedelta(minutes=15)
_CHECK_INTERVAL = timedelta(seconds=30)
_runner = Lock()
_FACEBOOK_POST = re.compile(r"https://www\.facebook\.com/[0-9]+/posts/[0-9]+")
_REPOST_SUFFIX = ":video"


def _path(bot):
    return Path(bot.DATA_DIR) / "network_schedule.sqlite3"


@contextmanager
def _database(bot):
    path = _path(bot)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS queue (
            platform TEXT NOT NULL, did INTEGER NOT NULL, due TEXT NOT NULL,
            snapshot TEXT NOT NULL, state TEXT NOT NULL, attempt_at TEXT,
            check_at TEXT, outgoing TEXT, sent_at TEXT, repost INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(platform,did))""")
        if not any(col["name"] == "repost" for col in db.execute("PRAGMA table_info(queue)")):
            db.execute("BEGIN IMMEDIATE")
            if not any(col["name"] == "repost" for col in db.execute("PRAGMA table_info(queue)")):
                db.execute("ALTER TABLE queue ADD COLUMN repost INTEGER NOT NULL DEFAULT 0")
            db.commit()
        yield db


def _ledger_rows(bot, platform, did=None):
    discord = platform == "discord"
    path = Path(bot.DATA_DIR) / ("selected_publications.sqlite3" if discord else "social_api.sqlite3")
    if not path.exists():
        return []
    table, key = ("sends", "did") if discord else ("publications", "post_key")
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if not columns:
            return []
        timestamp = "sent_at" if "sent_at" in columns else "NULL AS sent_at"
        url = "url" if not discord else "NULL AS url"
        fingerprint = "fingerprint" if not discord else "NULL AS fingerprint"
        query = f"SELECT {key} AS did,state,{timestamp},{url},{fingerprint} FROM {table} WHERE platform=?"
        if did is not None:
            return db.execute(query + f" AND {key}=?", (platform, did if discord else str(did))).fetchall()
        if "sent_at" not in columns:
            return []
        return db.execute(query + " AND state='sent' AND sent_at IS NOT NULL", (platform,)).fetchall()


def _receipt(bot, platform, did):
    rows = _ledger_rows(bot, platform, did)
    return rows[0] if rows else None


def _post_key(did, repost):
    return f"{did}{_REPOST_SUFFIX}" if repost else did


def active_draft_ids(bot):
    if not _path(bot).exists():
        return set()
    with _database(bot) as db:
        return {r[0] for r in db.execute("SELECT DISTINCT did FROM queue WHERE state NOT IN ('cancelled','sent')")}


def _visible_state(state):
    return "sending" if state == "checking" else state


def entry(bot, platform, did):
    row = None
    if _path(bot).exists():
        with _database(bot) as db:
            row = db.execute("SELECT state,due,repost FROM queue WHERE platform=? AND did=?", (platform, did)).fetchone()
    cancelled_repost = row and row["repost"] and row["state"] == "cancelled"
    receipt = _receipt(bot, platform, _post_key(did, row and row["repost"] and not cancelled_repost))
    if receipt and receipt["state"] == "sent":
        state = "sent"
    elif row and row["state"] in ("sending", "checking"):
        state = "sending"
    elif receipt and receipt["state"] in _UNCERTAIN:
        state = "uncertain"
    elif row and row["state"] != "cancelled":
        state = row["state"]
    else:
        return None
    scheduled_at = receipt["sent_at"] if cancelled_repost else row["due"] if row else None
    result = {"status": state, "scheduled_at": scheduled_at}
    if row and row["repost"]:
        original = receipt if cancelled_repost else _receipt(bot, platform, did)
        if original and _FACEBOOK_POST.fullmatch(original["url"] or ""):
            result["previous_url"] = original["url"]
    return result


def calendar_rows(bot):
    rows = {}
    reposts = set()
    if _path(bot).exists():
        with _database(bot) as db:
            for row in db.execute("SELECT platform,did,state,due,sent_at,repost FROM queue WHERE state!='cancelled'"):
                item = dict(row)
                if item.pop("repost"):
                    reposts.add(row["did"])
                item["state"] = _visible_state(item["state"])
                rows[row["platform"], row["did"]] = item
    for platform in PLATFORMS:
        for receipt in _ledger_rows(bot, platform):
            key = str(receipt["did"])
            repost = platform == "facebook" and key.endswith(_REPOST_SUFFIX)
            if repost:
                key = key.removesuffix(_REPOST_SUFFIX)
            if not key.isascii() or not key.isdigit() or len(key) > 16:
                continue
            did = int(key)
            if platform == "facebook" and repost != (did in reposts):
                continue
            row = rows.setdefault((platform, did), {"platform": platform, "did": did, "due": None})
            row.update(state="sent", sent_at=receipt["sent_at"])
    return rows.values()


def budget(bot):
    try:
        return SocialAPI(bot.DATA_DIR).x_publication_budget()
    except SocialAPIError as exc:
        return {"message": str(exc)}


def _check_budget(bot, approved_max):
    quote = SocialAPI(bot.DATA_DIR).x_publication_budget()
    if quote["max_cost"] > approved_max:
        raise SocialAPIError("Расчётный резерв X вырос. Проверь бюджет и заново подтверди расписание.")
    if quote["remaining"] < quote["max_cost"]:
        raise SocialAPIError("Остатка бюджета X сейчас не хватает. Проверь бюджет.")


def preview_images(bot, platform, draft):
    if platform != "discord":
        return []
    try:
        return selected_publish.media(bot, draft, platform)
    except (reddit_post.RedditPostError, distribution.DistributionError):
        return []


def draft_preview(bot, platform, did, mode="text"):
    if platform not in PLATFORMS or mode not in ("text", "image", "video"):
        raise SocialAPIError("Неизвестная площадка или формат.")
    draft = bot.get_draft(did) or {}
    source = bot._network_draft_source(draft, platform)
    cached = (draft.get("social_posts") or {}).get(platform) or {}
    if (not cached.get("from_draft") or cached.get("version") != social_post.VERSION
            or cached.get("source_hash") != reddit_post.source_hash(source)):
        raise SocialAPIError("Предпросмотр устарел. Подготовь его заново.")
    prepared = social_post.validate(cached.get("prepared"), platform, source)
    images = preview_images(bot, platform, draft) if mode == "image" else []
    if mode == "image" and not images:
        raise SocialAPIError("Проверенная картинка для Discord недоступна. Выбери текст.")
    videos = _preview_videos(platform, draft, cached, mode)
    item = {"platform": platform, "source": stable_source(source), "prepared": prepared,
            "version": social_post.VERSION, "text": social_post.publishable_text(prepared, platform, source),
            "images": images, "videos": videos, "mode": mode,
            "awaits_telegram_url": bool(source.get("awaits_telegram_url"))}
    if platform == "x":
        item["max_cost"] = budget(bot).get("max_cost")
    return draft, source, prepared, item


def _preview_videos(platform, draft, cached, mode):
    if mode == "video":
        if platform == "facebook" and (ref := facebook_clip_media.video_ref(draft)):
            return [ref]
        raise SocialAPIError("Клип для Facebook недоступен.")
    if platform == "facebook" and cached.get("clip_revision"):
        raise SocialAPIError("Пост собран из кадров клипа. Для публикации выбери «Видео и текст».")
    return []


def facebook_repost_preview(bot, did):
    """Reuse the confirmed text and offer one video publication for that receipt."""
    original = _receipt(bot, "facebook", did)
    if (not original or original["state"] != "sent"
            or not _FACEBOOK_POST.fullmatch(original["url"] or "") or not _path(bot).exists()):
        return None
    replacement = _receipt(bot, "facebook", _post_key(did, True))
    if replacement and replacement["state"] in ("sent", *_UNCERTAIN):
        return None
    with _database(bot) as db:
        row = db.execute("SELECT state,snapshot,repost FROM queue WHERE platform='facebook' AND did=?", (did,)).fetchone()
    if not row or (row["state"] in _BLOCKED if row["repost"] else row["state"] != "sent"):
        return None
    item = json.loads(row["snapshot"])
    if not row["repost"] and item["mode"] != "text":
        return None
    draft = bot.get_draft(did) or {}
    source = bot._network_draft_source(draft, "facebook")
    if stable_source(source) != item["source"] or not (clip := facebook_clip_media.video_ref(draft)):
        return None
    text = _with_source(bot, "facebook", draft, source, item)
    if not text or not _receipt_matches_text(original, text):
        return None
    return {**item, "mode": "video", "videos": [clip], "text": text,
            "awaits_telegram_url": False, "repost_of": original["url"]}


def _receipt_matches_text(receipt, text):
    return hashlib.sha256(text.encode()).hexdigest() == receipt["fingerprint"]


def _current(bot, platform, did, item):
    draft = bot.get_draft(did) or {}
    source = bot._network_draft_source(draft, platform)
    cached = (draft.get("social_posts") or {}).get(platform) or {}
    if platform == "facebook" and item.get("repost_of"):
        receipt = _receipt(bot, platform, did)
        page_id = bot.os.environ.get("FACEBOOK_PAGE_ID")
        if (item["platform"] != platform or item["mode"] != "video" or not item["text"]
                or not receipt or receipt["state"] != "sent" or receipt["url"] != item["repost_of"]
                or not receipt["url"].startswith(f"https://www.facebook.com/{page_id}/posts/")
                or not _receipt_matches_text(receipt, item["text"]) or stable_source(source) != item["source"]
                or _preview_videos(platform, draft, cached, "video") != item["videos"]):
            raise SocialAPIError("Текст или клип изменились. Открой предпросмотр перезалива заново.")
        return draft, source
    if (item["platform"] != platform or item["version"] != social_post.VERSION
            or not cached.get("from_draft") or cached.get("version") != item["version"]
            or cached.get("prepared") != item["prepared"] or stable_source(source) != item["source"]
            or bool(source.get("awaits_telegram_url")) != item["awaits_telegram_url"]
            or not item["text"] or social_post.publishable_text(item["prepared"], platform, source) != item["text"]):
        raise SocialAPIError("Пост изменился. Подготовь новый предпросмотр.")
    if item["mode"] == "image":
        # The editorial review can expire by date even when the approved bytes
        # have not changed. The stable source also binds both media references.
        valid = (draft.get("photo"), (draft.get("localized_image") or {}).get("photo_en"))
        if platform != "discord" or len(item["images"]) != 1 or item["images"][0] not in valid:
            raise SocialAPIError("Утверждённая картинка изменилась. Проверь предпросмотр.")
    if _preview_videos(platform, draft, cached, item["mode"]) != item["videos"]:
        raise SocialAPIError("Утверждённое видео изменилось. Проверь предпросмотр.")
    return draft, source


def schedule_preview(bot, platform, did, item, due):
    if due.tzinfo is None:
        raise SocialAPIError("Укажи дату и время по Москве.")
    due = due.astimezone(MSK)
    repost = platform == "facebook" and bool(item.get("repost_of"))
    if platform == "facebook":
        if due <= datetime.now(MSK):
            raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
        _current(bot, platform, did, item)
        facebook = SocialAPI(bot.DATA_DIR)
        facebook._configured(platform)
        facebook._identity(platform)
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        if due <= datetime.now(MSK):
            raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
        draft, _ = _current(bot, platform, did, item)
        if item["mode"] == "image" and preview_images(bot, platform, draft) != item["images"]:
            raise SocialAPIError("Проверь картинку Discord перед подтверждением.")
        old = db.execute("SELECT state,repost FROM queue WHERE platform=? AND did=?", (platform, did)).fetchone()
        if repost and not old:
            raise SocialAPIError("Исходная публикация Facebook отсутствует в календаре.")
        if old and old["state"] in _BLOCKED and not (repost and not old["repost"] and old["state"] == "sent"):
            raise SocialAPIError("У поста уже есть запись на этой площадке. Проверь календарь.")
        receipt = _receipt(bot, platform, _post_key(did, repost))
        if receipt and receipt["state"] in ("sent", *_UNCERTAIN):
            raise SocialAPIError("Пост уже отправлялся на эту площадку. Проверь публикацию.")
        if platform == "x":
            _check_budget(bot, item.get("max_cost") or 0)
        if platform == "discord" and not bot.os.environ.get("DISCORD_WEBHOOK_URL"):
            raise SocialAPIError("Доступ к каналу Discord не настроен.")
        if db.execute("SELECT 1 FROM queue WHERE platform=? AND due=? AND state IN ('queued','sending','checking')",
                      (platform, due.isoformat())).fetchone():
            raise SocialAPIError("В это время уже стоит другая публикация на этой площадке.")
        db.execute("INSERT OR REPLACE INTO queue (platform,did,due,snapshot,state,repost) VALUES (?,?,?,?,'queued',?)",
                   (platform, did, due.isoformat(), json.dumps(item, ensure_ascii=False), repost))


def cancel(bot, platform, did):
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT repost FROM queue WHERE platform=? AND did=?", (platform, did)).fetchone()
        receipt = _receipt(bot, platform, _post_key(did, row and row["repost"]))
        if receipt and receipt["state"] in ("sent", *_UNCERTAIN):
            raise SocialAPIError("Отправка уже началась. Проверь публикацию.")
        if not db.execute("UPDATE queue SET state='cancelled' WHERE platform=? AND did=? "
                          "AND state IN ('queued','review','waiting_telegram')", (platform, did)).rowcount:
            raise SocialAPIError("У этого поста нет ожидающей публикации на площадке.")


def _outgoing(bot, platform, did, item):
    draft, source = _current(bot, platform, did, item)
    return _with_source(bot, platform, draft, source, item), source


def _with_source(bot, platform, draft, source, item):
    if not item["awaits_telegram_url"]:
        return item["text"]
    published = draft.get("published") or {}
    ids = published.get("message_ids") or []
    if not ids or published.get("chat_id") != bot.CHANNEL_ID:
        return None
    try:
        url = reddit_post.source_url(bot.channel_post_url(ids[0]))
    except reddit_post.RedditPostError:
        raise SocialAPIError("Публичная ссылка на пост Telegram пока недоступна.") from None
    return social_post.publishable_text(item["prepared"], platform, {
        **source, "source_url": url, "awaits_telegram_url": False,
    })


def _notify(bot, platform, did, message):
    bot.tg_send(bot.OWNER_CHAT_ID, f"{social_post.PLATFORMS[platform]} · #{did}: {message}")


def _finish(bot, row, attempt, state, *, check_at=None, sent_at=None, message=None):
    with _database(bot) as db:
        changed = db.execute("UPDATE queue SET state=?,check_at=?,sent_at=? "
                             "WHERE platform=? AND did=? AND state='sending' AND attempt_at=?",
                             (state, check_at.isoformat() if check_at else None,
                              sent_at, row["platform"], row["did"], attempt)).rowcount
    if changed and message:
        _notify(bot, row["platform"], row["did"], message)


def _claimed(db, row, attempt):
    return db.execute("SELECT 1 FROM queue WHERE platform=? AND did=? AND state='sending' AND attempt_at=?",
                      (row["platform"], row["did"], attempt)).fetchone() is not None


def _claim(bot, now):
    stale = []
    with _database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT platform,did,repost FROM queue WHERE state='sending' AND attempt_at<=?",
                              ((now - _STALE).isoformat(),)).fetchall():
            receipt = _receipt(bot, row["platform"], _post_key(row["did"], row["repost"]))
            if row["platform"] == "facebook" and receipt and receipt["state"] == "pending" and receipt["url"]:
                db.execute("UPDATE queue SET state='checking',check_at=? WHERE platform=? AND did=?",
                           (now.isoformat(), row["platform"], row["did"]))
                continue
            state = ("sent" if receipt and receipt["state"] == "sent" else
                     "uncertain" if receipt and receipt["state"] in _UNCERTAIN else "review")
            db.execute("UPDATE queue SET state=?,sent_at=? WHERE platform=? AND did=?",
                       (state, receipt["sent_at"] if state == "sent" else None, row["platform"], row["did"]))
            if state != "sent":
                stale.append((row["platform"], row["did"], state))
        job = db.execute("SELECT * FROM queue WHERE (state='queued' AND due<=?) "
                         "OR (state='checking' AND check_at<=?) ORDER BY coalesce(check_at,due),platform LIMIT 1",
                         (now.isoformat(), now.isoformat())).fetchone()
        if job:
            db.execute("UPDATE queue SET state='sending',attempt_at=? WHERE platform=? AND did=?",
                       (now.isoformat(), job["platform"], job["did"]))
    return job, stale


def tick(bot, now=None):
    if not _path(bot).exists() or not _runner.acquire(blocking=False):
        return
    try:
        _tick(bot, (now or datetime.now(MSK)).astimezone(MSK))
    finally:
        _runner.release()


def _tick(bot, now):
    row, stale = _claim(bot, now)
    for platform, did, state in stale:
        _notify(bot, platform, did, "проверь публикацию." if state == "uncertain" else "проверь пост в календаре после перезапуска.")
    if not row:
        return
    platform, did, attempt = row["platform"], row["did"], now.isoformat()
    post_key = _post_key(did, row["repost"])
    due = datetime.fromisoformat(row["due"])
    receipt = _receipt(bot, platform, post_key)
    if receipt and receipt["state"] == "sent":
        _finish(bot, row, attempt, "sent", sent_at=receipt["sent_at"] or now.isoformat())
        return
    checking = row["state"] == "checking"
    if checking and platform == "x" and now - due > _STALE:
        _finish(bot, row, attempt, "uncertain", message="проверь результат в ленте X. Повторная отправка заблокирована.")
        return
    if not checking and receipt and receipt["state"] in _UNCERTAIN:
        _finish(bot, row, attempt, "uncertain", message="проверь предыдущую отправку. Повторная отправка заблокирована.")
        return
    if not checking and now - due > _LATE:
        _finish(bot, row, attempt, "review", message="назначенное время давно прошло. Выбери новое время в календаре.")
        return

    try:
        if checking:
            api = SocialAPI(bot.DATA_DIR)
            result = (api.confirm_scheduled_facebook(post_key) if platform == "facebook"
                      else api.confirm_scheduled_x(did, row["outgoing"]))
        else:
            item = json.loads(row["snapshot"])
            text, source = _outgoing(bot, platform, did, item)
            if text is None:
                _finish(bot, row, attempt, "waiting_telegram", message="ждёт ссылки Telegram. Выбери новое время в календаре.")
                return
            if platform == "x":
                _check_budget(bot, item.get("max_cost") or 0)
                # Store the exact resolved text before calling the publisher:
                # a later edit must not change what we verify in the X feed.
                with _database(bot) as db:
                    db.execute("UPDATE queue SET outgoing=? WHERE platform=? AND did=? AND state='sending' AND attempt_at=?",
                               (text, platform, did, attempt))

            def before_publish():
                with _database(bot) as db:
                    active = _claimed(db, row, attempt)
                if not active or _outgoing(bot, platform, did, item)[0] != text:
                    raise SocialAPIError("Пост или расписание изменились во время подготовки.")

            if platform == "discord":
                def source_reader(draft):
                    return bot._network_draft_source(draft, platform)

                result = selected_publish.publish(bot, platform, did, text, reddit_post.source_hash(source),
                                                  image_ids=item["images"], source_reader=source_reader,
                                                  before_publish=before_publish)
            elif platform == "facebook" and item["mode"] == "video":
                with facebook_clip_media.downloaded_clip(bot, item["videos"][0]) as path, path.open("rb") as clip:
                    with _database(bot) as db:
                        db.execute("UPDATE queue SET outgoing=? WHERE platform=? AND did=? AND state='sending' AND attempt_at=?",
                                   (attempt, platform, did, attempt))
                    result = SocialAPI(bot.DATA_DIR).publish(platform, post_key, text, video_file=clip,
                                                            before_publish=before_publish)
            else:
                result = SocialAPI(bot.DATA_DIR).publish(platform, did, text, before_publish=before_publish)
    except (ApifyPending, FacebookVideoPending):
        if checking and platform == "facebook" and now - datetime.fromisoformat(row["outgoing"] or row["due"]) > _STALE:
            message = "Facebook пока не подтвердил готовность видео. Проверь ролик на странице."
            if receipt and receipt["url"]:
                message += "\n" + receipt["url"]
            _finish(bot, row, attempt, "uncertain", message=message)
        else:
            _finish(bot, row, attempt, "checking", check_at=max(now, datetime.now(MSK)) + _CHECK_INTERVAL)
        return
    except Exception as exc:
        receipt = _receipt(bot, platform, post_key)
        if receipt and receipt["state"] == "sent":
            _finish(bot, row, attempt, "sent", sent_at=receipt["sent_at"] or now.isoformat())
        elif checking or (receipt and receipt["state"] in _UNCERTAIN):
            message = "проверь результат на площадке. Повторная отправка заблокирована."
            if checking and platform == "facebook" and isinstance(exc, SocialAPIError):
                message = str(exc) + ("\n" + receipt["url"] if receipt and receipt["url"] else "")
            _finish(bot, row, attempt, "uncertain", message=message)
        else:
            message = str(exc) if isinstance(exc, (SocialAPIError, social_post.SocialPostError)) else "проверь пост в календаре."
            _finish(bot, row, attempt, "review", message=message)
        return
    _finish(bot, row, attempt, "sent", sent_at=max(now, datetime.now(MSK)).isoformat(),
            message=f"публикация подтверждена.\n{result}")
