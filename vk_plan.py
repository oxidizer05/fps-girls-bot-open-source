"""VK calendar: only explicitly approved previews, durable claims, no AI calls."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading

import reddit_post
import selected_publish
import social_post
from social_api import SocialAPIError

MSK = timezone(timedelta(hours=3))
_lock = threading.RLock()
DAYS = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}
VISUAL_NOTE = ("Проверь показанное изображение: надписи должны занимать не более 15% "
               "его площади, остальной текст — в посте. Кнопка «визуал проверен» "
               "подтверждает твою проверку. Если текста слишком много, выбери «без картинки».")
IMMOVABLE_STATES = ("queued", "sending", "sent", "uncertain")


class TelegramSourcePending(SocialAPIError):
    """The VK slot is due, but its approved Telegram source is unavailable."""


@contextmanager
def database(bot):
    path = Path(bot.DATA_DIR) / "vk_plan.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS queue (did INTEGER PRIMARY KEY, due TEXT, "
                   "snapshot TEXT, state TEXT, detail TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS notices (key TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS custom_input (owner INTEGER PRIMARY KEY, token TEXT, "
                   "did INTEGER, snapshot TEXT, day TEXT, due TEXT)")
        yield db


def config(db):
    values = dict(db.execute("SELECT key,value FROM settings"))
    return (values.get("enabled", "on") == "on", values.get("time", "18:00"),
            json.loads(values.get("days", "[0,2,4]")))


def stable_source(source):
    # Calendar date and daily editorial advice change without changing the news.
    return reddit_post.source_hash({k: v for k, v in source.items()
                                   if k not in ("current_date_msk", "routing_advice", "region")})


def preview(bot, did, prefix):
    draft = bot.get_draft(did) or {}
    saved = (draft.get("social_posts") or {}).get("vk") or {}
    source = bot._vk_draft_source(draft) if saved.get("from_draft") else bot._single_social_source(draft)
    stamp = reddit_post.source_hash(source)
    if (len(prefix) != 16 or not stamp.startswith(prefix)
            or saved.get("source_hash") != stamp or saved.get("version") != social_post.VERSION):
        raise SocialAPIError(f"Предпросмотр устарел. Заново подготовь /vkpost {did}.")
    text = social_post.publishable_text(saved.get("prepared"), "vk", source)
    if not text:
        raise SocialAPIError("Адаптация рекомендует пропустить эту новость.")
    return draft, source, saved, text


def snapshot(bot, did, prefix, mode):
    if mode not in ("image", "text", "video"):
        raise SocialAPIError("Неизвестный вариант публикации VK.")
    draft, source, saved, text = preview(bot, did, prefix)
    images = selected_publish.media(bot, draft, "vk") if mode == "image" else []
    if mode == "image" and not images:
        raise SocialAPIError("Картинка недоступна. Повтори /vkpost или выбери отправку без картинки.")
    videos = selected_publish.videos(draft) if mode == "video" else []
    if mode == "video" and (not videos or len(videos) > 3 or any(v.startswith('attach://') for v in videos)):
        raise SocialAPIError("Для отправки нужны от 1 до 3 сохранённых видео. Проверь ролик и повтори /vkpost.")
    item = {"source": stable_source(source), "text": text, "images": images, "videos": videos,
            "prepared": saved["prepared"], "version": social_post.VERSION, "mode": mode}
    if saved.get("from_draft"):
        item.update(from_draft=True, awaits_telegram_url=source["awaits_telegram_url"])
    return item


def current(bot, did, item):
    draft = bot.get_draft(did) or {}
    source = bot._vk_draft_source(draft) if item.get("from_draft") else bot._single_social_source(draft)
    saved = (draft.get("social_posts") or {}).get("vk") or {}
    images = selected_publish.media(bot, draft, "vk") if item["mode"] == "image" else []
    videos = selected_publish.videos(draft) if item["mode"] == "video" else []
    if (item["version"] != social_post.VERSION or saved.get("version") != social_post.VERSION
            or bool(saved.get("from_draft")) != bool(item.get("from_draft"))
            or saved.get("prepared") != item["prepared"] or stable_source(source) != item["source"]
            or images != item["images"] or videos != item.get("videos", [])
            or ("video_files" in item and selected_publish.vk_calendar_files(draft, videos) != item["video_files"])
            or social_post.publishable_text(saved.get("prepared"), "vk", source) != item["text"]):
        raise SocialAPIError(f"Пост #{did} изменился. Нужны новый /vkpost {did} и подтверждение.")
    return reddit_post.source_hash(source)


def publish_snapshot(bot, did, item, stamp):
    text = item["text"]
    options = {"image_ids": item["images"], "video_ids": item.get("videos", [])}
    if "video_files" in item:
        options["video_files"] = item["video_files"]
    if item.get("from_draft"):
        options["source_reader"] = bot._vk_draft_source
    if item.get("awaits_telegram_url"):
        draft = bot.get_draft(did) or {}
        pub = draft.get("published") or {}
        if not pub.get("message_ids") or pub.get("chat_id") != bot.CHANNEL_ID:
            raise TelegramSourcePending()
        try:
            source = bot._vk_draft_source(draft)
            if reddit_post.source_hash(source) != stamp:
                raise selected_publish.PublicationNotSent("Черновик изменился. Нужен новый предпросмотр VK.")
            url = reddit_post.source_url(bot.channel_post_url(pub["message_ids"][0]))
            text = social_post.publishable_text(item["prepared"], "vk", {
                **source, "source_url": url, "awaits_telegram_url": False,
            })
        except (reddit_post.RedditPostError, social_post.SocialPostError):
            raise selected_publish.PublicationNotSent("Не удалось подтвердить публичную ссылку Telegram. Проверь источник и снова подготовь VK.") from None
    return selected_publish.publish(bot, "vk", did, text, stamp, **options)


def next_slot(db, now):
    _, clock, days = config(db)
    hour, minute = map(int, clock.split(":"))
    occupied = {r[0] for r in db.execute("SELECT due FROM queue WHERE state IN ('queued','sending')")}
    # No stale backlog: owner reviews the date, and approves at most a week ahead.
    for offset in range(8):
        candidate = (now + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate.weekday() in days and now < candidate <= now + timedelta(days=7):
            if candidate.isoformat() not in occupied:
                return candidate
    raise SocialAPIError("Слоты VK на ближайшие 7 дней заняты. Публикуй срочную новость сейчас или освободи слот через /vkplan отменить N.")


def sent_rows(bot):
    path = Path(bot.DATA_DIR) / "selected_publications.sqlite3"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path, timeout=15)) as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sends'").fetchone():
            return []
        if "sent_at" not in {r[1] for r in db.execute("PRAGMA table_info(sends)")}:
            return []
        return db.execute("SELECT did,sent_at FROM sends WHERE platform='vk' AND state='sent' AND sent_at IS NOT NULL").fetchall()


def active_draft_ids(bot):
    if not (Path(bot.DATA_DIR) / "vk_plan.sqlite3").is_file():
        return set()
    with database(bot) as db:
        return {row[0] for row in db.execute("SELECT did FROM queue WHERE state NOT IN ('cancelled','sent')")}


def entry(bot, did):
    with database(bot) as db:
        return db.execute("SELECT due,state FROM queue WHERE did=?", (did,)).fetchone()


def delivery_state(bot, did):
    path = Path(bot.DATA_DIR) / "selected_publications.sqlite3"
    if path.exists():
        with closing(sqlite3.connect(path, timeout=15)) as db:
            if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sends'").fetchone():
                row = db.execute("SELECT state FROM sends WHERE platform='vk' AND did=?", (did,)).fetchone()
                if row:
                    return row[0]
    return None


def already_sent(bot, did):
    if delivery_state(bot, did):
        raise SocialAPIError("Этот пост уже отправлялся в VK. Проверь ленту и /vkplan; повтор заблокирован.")


def store_slot(db, did, due, item, *, previous_due=None):
    """Write an approved slot inside the caller's immediate transaction."""
    if not config(db)[0]:
        raise SocialAPIError("План VK на паузе. Включить: /vkplan on.")
    when = due.isoformat()
    if db.execute("SELECT 1 FROM queue WHERE due=? AND state IN ('queued','sending') AND did<>?",
                  (when, did)).fetchone():
        raise SocialAPIError("Это время уже занято другим постом VK. Выбери другое.")
    payload = json.dumps(item, ensure_ascii=False)
    if previous_due:
        changed = db.execute("UPDATE queue SET due=?,snapshot=?,state='queued',detail='' WHERE did=? AND due=? "
                             "AND state IN ('queued','waiting_telegram')", (when, payload, did, previous_due)).rowcount
        if not changed:
            raise SocialAPIError("Старая запись VK изменилась. Открой /schedule и начни перенос заново.")
        return
    old = db.execute("SELECT state FROM queue WHERE did=?", (did,)).fetchone()
    if old and old["state"] in IMMOVABLE_STATES:
        raise SocialAPIError(f"Пост уже есть в плане VK. Перенос: /vkplan перенести {did}.")
    db.execute("INSERT OR REPLACE INTO queue VALUES (?,?,?,'queued','')", (did, when, payload))


def schedule_preview(bot, did, item, due):
    """Validate and queue the same approved preview as the Telegram date picker."""
    with _lock:
        if due <= datetime.now(MSK):
            raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
        already_sent(bot, did)
        current(bot, did, item)
        with database(bot) as db:
            db.execute("BEGIN IMMEDIATE")
            store_slot(db, did, due, item)


def approve(bot, action, arg, now=None):
    fields = arg.split(":")
    if (action not in ("vknow", "vkqueue") or len(fields) != (4 if action == "vkqueue" else 3)
            or not fields[0].isdigit() or (action == "vkqueue" and not fields[3].isdigit())):
        return
    did, prefix, mode = int(fields[0]), fields[1], fields[2]
    now = (now or datetime.now(MSK)).astimezone(MSK)
    try:
        with _lock:
            item = snapshot(bot, did, prefix, mode)
            already_sent(bot, did)
            if action == "vknow":
                if item.get("from_draft") and not (bot.get_draft(did) or {}).get("published"):
                    raise SocialAPIError("Для черновика выбери дату и время VK.")
                stamp = current(bot, did, item)
                receipt = publish_snapshot(bot, did, item, stamp)
                with database(bot) as db:
                    db.execute("UPDATE queue SET state='sent',detail=? WHERE did=?", (receipt, did))
                message = f"VK: публикация подтверждена.\n{receipt}"
            else:
                with database(bot) as db:
                    db.execute("BEGIN IMMEDIATE")
                    enabled, _, _ = config(db)
                    if not enabled:
                        raise SocialAPIError("План VK на паузе. Включить: /vkplan on.")
                    old = db.execute("SELECT state,due FROM queue WHERE did=?", (did,)).fetchone()
                    if old and old["state"] in IMMOVABLE_STATES:
                        raise SocialAPIError(f"Пост уже есть в плане VK. Перенос: /vkplan перенести {did}.")
                    due = next_slot(db, now)
                    if fields[3] != str(int(due.timestamp())):
                        raise SocialAPIError(f"Показанный слот уже недоступен или график изменился. Повтори /vkpost {did}, чтобы выбрать новую дату.")
                    store_slot(db, did, due, item)
                message = (f"VK · #{did}: согласованный пост выйдет {due:%d.%m в %H:%M} МСК. "
                           f"Если срок участия заканчивается раньше, отмени /vkplan отменить {did} "
                           "и опубликуй сейчас. Изменённые посты потребуют нового подтверждения.")
                if item.get("awaits_telegram_url"):
                    message += " К этому времени пост должен выйти в Telegram, чтобы добавить его ссылку."
        bot.tg_send(bot.OWNER_CHAT_ID, message)
    except selected_publish.PublicationNotSent as exc:
        with database(bot) as db:
            db.execute("UPDATE queue SET state='review' WHERE did=? AND state='queued'", (did,))
        bot.tg_send(bot.OWNER_CHAT_ID, str(exc))
    except (SocialAPIError, social_post.SocialPostError) as exc:
        bot.tg_send(bot.OWNER_CHAT_ID, str(exc))


def status(bot, now=None):
    now = (now or datetime.now(MSK)).astimezone(MSK)
    start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=7)
    actual = sum(start <= datetime.fromisoformat(at).astimezone(MSK) < end for _, at in sent_rows(bot))
    with database(bot) as db:
        enabled, clock, days = config(db)
        rows = db.execute("SELECT did,due,state,detail FROM queue ORDER BY due").fetchall()
    planned = sum(r["state"] == "queued" and now < datetime.fromisoformat(r["due"]) < end for r in rows)
    lines = ["VK · план публикаций (МСК)",
             "График: " + ", ".join(k for k, v in DAYS.items() if v in days) + " в " + clock,
             "Состояние: " + ("включён" if enabled else "пауза"),
             f"На этой неделе подтверждено ботом: {actual}; цель — от 3.",
             f"Впереди согласовано на эту неделю: {planned}. "
             f"До цели не хватает: {max(0, 3 - actual - planned)}.",
             "Учёт — с этого обновления; ручные посты и старую историю VK сюда не включаем."]
    active = [r for r in rows if r["state"] not in ("sent", "cancelled")]
    for row in active[:15]:
        when = datetime.fromisoformat(row["due"])
        label = {"queued": "в очереди", "sending": "отправка начата, проверь ленту",
                 "waiting_telegram": "ждёт Telegram и новую дату",
                 "review": "нужно новое подтверждение", "uncertain": "проверь ленту, повтор заблокирован"}.get(row["state"], row["state"])
        lines.append(f"#{row['did']} · {when:%d.%m %H:%M} · {label}")
    if len(active) > 15:
        lines.append(f"Ещё записей, требующих внимания: {len(active) - 15}.")
    return "\n".join(lines) + ("\n\n/vkpost N — подготовить; затем «В план по умолчанию» или «Своя дата и время VK»."
        "\n/vkplan перенести N · /vkplan отменить N · /vkplan off · /vkplan on"
        "\n/vkplan время 18:00 · /vkplan дни пн ср пт"
        "\nВремя — рабочая настройка, не оценка активности подписчиков. "
        "Регулярность не гарантирует рекомендации VK.")


def command(bot, args, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    parts = args.strip().lower().split()
    try:
        with _lock, database(bot) as db:
            db.execute("BEGIN IMMEDIATE")
            if not parts:
                pass
            elif parts in (["on"], ["off"]):
                db.execute("INSERT OR REPLACE INTO settings VALUES ('enabled',?)", (parts[0],))
            elif len(parts) == 2 and parts[0] in ("отменить", "cancel") and parts[1].isdigit():
                changed = db.execute("UPDATE queue SET state='cancelled' WHERE did=? AND state IN ('queued','review','waiting_telegram')", (int(parts[1]),)).rowcount
                if not changed:
                    raise SocialAPIError("Нет такого ожидающего поста. Начатую отправку отменить нельзя; проверь /vkplan.")
            elif len(parts) == 2 and parts[0] == "время" and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", parts[1]):
                db.execute("INSERT OR REPLACE INTO settings VALUES ('time',?)", (parts[1],))
            elif parts[0] == "дни" and len(set(parts[1:])) >= 3 and all(p in DAYS for p in parts[1:]):
                db.execute("INSERT OR REPLACE INTO settings VALUES ('days',?)", (json.dumps(sorted({DAYS[p] for p in parts[1:]})),))
            else:
                raise SocialAPIError("Настройки: /vkplan время 18:00; /vkplan дни пн ср пт (от 3 разных дней); /vkplan отменить N; /vkplan on или off.")
        bot.tg_send(chat_id, status(bot) + ("\nУже согласованные даты сохранены; новые настройки действуют для следующих постов." if parts and parts[0] in ("время", "дни") else ""))
    except SocialAPIError as exc:
        bot.tg_send(chat_id, str(exc))


def tick(bot, now=None):
    if not _lock.acquire(blocking=False):
        return
    try:
        _tick(bot, (now or datetime.now(MSK)).astimezone(MSK))
    finally:
        _lock.release()


def _tick(bot, now):
    with database(bot) as db:
        db.execute("BEGIN IMMEDIATE")
        if not config(db)[0]:
            return
        row = db.execute("SELECT * FROM queue WHERE state='queued' AND due<=? ORDER BY due LIMIT 1", (now.isoformat(),)).fetchone()
        if row:
            # Never publish a stale backlog after prolonged downtime.
            late = now - datetime.fromisoformat(row["due"]) > timedelta(hours=6)
            db.execute("UPDATE queue SET state=? WHERE did=?", ("review" if late else "sending", row["did"]))
    if row:
        did = row["did"]
        if late:
            bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: время пропущено больше чем на 6 часов. Проверь актуальность и повтори /vkpost {did}; автоматической отправки нет.")
            return
        try:
            item = json.loads(row["snapshot"])
            stamp = current(bot, did, item)
        except Exception:
            with database(bot) as db:
                db.execute("UPDATE queue SET state='review' WHERE did=?", (did,))
            bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: текст, картинка или подготовленная версия изменились. Повтори /vkpost {did} и подтверждение.")
            return
        try:
            receipt = publish_snapshot(bot, did, item, stamp)
        except TelegramSourcePending:
            with database(bot) as db:
                db.execute("UPDATE queue SET state='waiting_telegram' WHERE did=?", (did,))
            bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: ждёт Telegram. В назначенное время ссылки ещё не было. "
                        f"Выбери новую дату: /vkplan перенести {did}.")
            return
        except selected_publish.PublicationNotSent as exc:
            with database(bot) as db:
                db.execute("UPDATE queue SET state='review' WHERE did=?", (did,))
            bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: {exc}")
            return
        except Exception:
            with database(bot) as db:
                db.execute("UPDATE queue SET state='uncertain' WHERE did=?", (did,))
            bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: публикация не подтверждена. Проверь ленту; повтор заблокирован.")
            return
        with database(bot) as db:
            db.execute("UPDATE queue SET state='sent',detail=? WHERE did=?", (receipt, did))
        bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{did}: публикация по плану подтверждена.\n{receipt}")
    # Two quiet editorial checks per week; no generation, scraping or public posts.
    if now.weekday() in (0, 3) and now.hour >= 10:
        key = now.date().isoformat()
        with database(bot) as db:
            fresh = db.execute("INSERT OR IGNORE INTO notices VALUES (?)", (key,)).rowcount
        if fresh:
            report = status(bot, now)
            if "До цели не хватает: 0." not in report:
                bot.tg_send(bot.OWNER_CHAT_ID, "Проверь запас постов для регулярности VK.\n\n" + report)
