"""Owner's custom VK date picker. Selection is durable; only confirmation queues."""
from datetime import datetime, timedelta
import json
import re
import secrets

import social_post
from social_api import SocialAPIError
import vk_plan as plan

ACTIONS = ("vkcustom", "vkday", "vktime", "vkconfirm", "vkback", "vkcancel")


def cancel(bot):
    with plan._lock, plan.database(bot) as db:
        db.execute("DELETE FROM custom_input WHERE owner=?", (bot.OWNER_CHAT_ID,))


def start_session(bot, did, item, now):
    plan.already_sent(bot, did)
    with plan.database(bot) as db:
        if not plan.config(db)[0]:
            raise SocialAPIError("План VK на паузе. Включить: /vkplan on.")
        db.execute("INSERT OR REPLACE INTO custom_input VALUES (?,?,?,?,?,'')",
                   (bot.OWNER_CHAT_ID, secrets.token_hex(6), did, json.dumps(item, ensure_ascii=False), ""))
        row = session(bot, db)
    for name in ("_pending_schedule", "_pending_rewrite", "_pending_photo", "_pending_replace", "_pending_link"):
        getattr(bot, name, {}).pop(bot.OWNER_CHAT_ID, None)
    send_days(bot, row, now)


def reschedule(bot, did, now=None):
    now = (now or datetime.now(plan.MSK)).astimezone(plan.MSK)
    try:
        with plan._lock:
            with plan.database(bot) as db:
                row = db.execute("SELECT * FROM queue WHERE did=? AND state IN ('queued','waiting_telegram')", (did,)).fetchone()
            if not row:
                raise SocialAPIError(f"У #{did} нет записи VK для переноса. Проверь /schedule.")
            item = json.loads(row["snapshot"])
            start_session(bot, did, {**item, "previous_due": row["due"]}, now)
    except (SocialAPIError, social_post.SocialPostError) as exc:
        bot.tg_send(bot.OWNER_CHAT_ID, str(exc))


def session(bot, db, token=None):
    row = db.execute("SELECT * FROM custom_input WHERE owner=?", (bot.OWNER_CHAT_ID,)).fetchone()
    if not row or (token is not None and row["token"] != token):
        raise SocialAPIError("Этот выбор времени уже закрыт. Нажми «Своя дата и время VK» под свежим предпросмотром.")
    plan.current(bot, row["did"], json.loads(row["snapshot"]))
    return row


def send_days(bot, row, now):
    days = []
    for offset in range(7):
        day = now.date() + timedelta(days=offset)
        label = ("Сегодня" if offset == 0 else "Завтра" if offset == 1 else
                 next(k for k, v in plan.DAYS.items() if v == day.weekday()))
        days.append({"text": f"{label} {day:%d.%m}", "callback_data": f"vkday:{row['token']}:{day:%Y%m%d}"})
    buttons = [days[i:i + 2] for i in range(0, len(days), 2)]
    buttons.append([{"text": "Отмена", "callback_data": f"vkcancel:{row['token']}"}])
    bot.tg_api("sendMessage", chat_id=bot.OWNER_CHAT_ID,
        text=(f"VK · #{row['did']}: выбери день или напиши свою дату и время, например "
              f"«{now + timedelta(days=1):%d.%m.%Y} 19:30» или «завтра 19:30». "
              "Всё время московское. Пост попадёт в очередь только после подтверждения. /cancel — отмена."),
        reply_markup={"inline_keyboard": buttons})


def choose_day(bot, row, day, now):
    if day < now.date():
        raise SocialAPIError("Этот день уже прошёл. Выбери будущую дату.")
    with plan.database(bot) as db:
        db.execute("UPDATE custom_input SET day=?,due='' WHERE owner=? AND token=?",
                   (day.isoformat(), bot.OWNER_CHAT_ID, row["token"]))
    times = []
    for hour in (10, 12, 15, 18, 21):
        due = datetime.combine(day, datetime.min.time(), tzinfo=plan.MSK).replace(hour=hour)
        if due > now:
            times.append({"text": f"{hour:02d}:00", "callback_data": f"vktime:{row['token']}:{int(due.timestamp())}"})
    buttons = [times[i:i + 3] for i in range(0, len(times), 3)]
    buttons += [[{"text": "Другой день", "callback_data": f"vkback:{row['token']}"},
                 {"text": "Отмена", "callback_data": f"vkcancel:{row['token']}"}]]
    bot.tg_api("sendMessage", chat_id=bot.OWNER_CHAT_ID,
        text=(f"VK · #{row['did']} · {day:%d.%m.%Y}: выбери время кнопкой или напиши, например, "
              "«19:45». Можно сразу написать другую дату и время. Всё по МСК."),
        reply_markup={"inline_keyboard": buttons})


def propose(bot, row, due, now):
    if due <= now:
        raise SocialAPIError("Это время уже прошло. Выбери будущие дату и время.")
    item = json.loads(row["snapshot"])
    with plan.database(bot) as db:
        if not plan.config(db)[0]:
            raise SocialAPIError("План VK на паузе. Включить: /vkplan on.")
        if db.execute("SELECT 1 FROM queue WHERE due=? AND state IN ('queued','sending') AND did<>?",
                      (due.isoformat(), row["did"] if item.get("previous_due") else -1)).fetchone():
            raise SocialAPIError("На это время уже запланирован пост VK. Выбери другое время.")
        db.execute("UPDATE custom_input SET due=? WHERE owner=? AND token=?",
                   (due.isoformat(), bot.OWNER_CHAT_ID, row["token"]))
    media = ("с видео и текстом" if item.get("videos") else
             "с проверенной картинкой" if item["images"] else "только текст")
    bot.tg_api("sendMessage", chat_id=bot.OWNER_CHAT_ID,
        text=(f"VK · #{row['did']}: опубликовать {due:%d.%m.%Y в %H:%M} МСК, {media}? "
              "Будет использован показанный текст с источником. Проверь актуальность новости к этой дате."
              + (" Ссылка Telegram должна быть доступна к выбранному времени."
                 if item.get("awaits_telegram_url") else "")),
        reply_markup={"inline_keyboard": [
            [{"text": "Подтвердить дату и время", "callback_data": f"vkconfirm:{row['token']}:{int(due.timestamp())}"}],
            [{"text": "Выбрать другое время", "callback_data": f"vkback:{row['token']}"},
             {"text": "Отмена", "callback_data": f"vkcancel:{row['token']}"}]]})


def callback(bot, action, arg, now=None):
    now = (now or datetime.now(plan.MSK)).astimezone(plan.MSK)
    try:
        with plan._lock:
            if action == "vkcustom":
                fields = arg.split(":")
                if len(fields) != 3 or not fields[0].isdigit():
                    return
                did = int(fields[0])
                item = plan.snapshot(bot, did, fields[1], fields[2])
                start_session(bot, did, item, now)
                return
            token, _, value = arg.partition(":")
            if action == "vkcancel":
                with plan.database(bot) as db:
                    changed = db.execute("DELETE FROM custom_input WHERE owner=? AND token=?", (bot.OWNER_CHAT_ID, token)).rowcount
                if changed:
                    bot.tg_send(bot.OWNER_CHAT_ID, "Выбор своего времени VK отменён; пост не добавлен в очередь.")
                return
            with plan.database(bot) as db:
                row = session(bot, db, token)
            if action == "vkback":
                with plan.database(bot) as db:
                    db.execute("UPDATE custom_input SET day='',due='' WHERE owner=?", (bot.OWNER_CHAT_ID,))
                send_days(bot, row, now)
            elif action == "vkday":
                choose_day(bot, row, datetime.strptime(value, "%Y%m%d").date(), now)
            elif action == "vktime":
                if not value.isdigit():
                    return
                due = datetime.fromtimestamp(int(value), plan.MSK)
                if due.date().isoformat() != row["day"]:
                    raise SocialAPIError("Выбранный день изменился. Нажми время под актуальной датой.")
                propose(bot, row, due, now)
            elif action == "vkconfirm":
                if not row["due"]:
                    raise SocialAPIError("Сначала выбери дату и время.")
                due = datetime.fromisoformat(row["due"])
                if value != str(int(due.timestamp())) or due <= now:
                    raise SocialAPIError("Время изменилось или уже прошло. Выбери дату и время заново.")
                plan.already_sent(bot, row["did"])
                with plan.database(bot) as db:
                    db.execute("BEGIN IMMEDIATE")
                    fresh = session(bot, db, token)
                    if fresh["due"] != row["due"]:
                        raise SocialAPIError("Дата изменилась. Подтверди время из последнего сообщения.")
                    item = json.loads(row["snapshot"])
                    previous_due = item.pop("previous_due", None)
                    plan.store_slot(db, row["did"], due, item, previous_due=previous_due)
                    db.execute("DELETE FROM custom_input WHERE owner=? AND token=?", (bot.OWNER_CHAT_ID, token))
                action_label = "перенесён" if previous_due else "добавлен в план"
                bot.tg_send(bot.OWNER_CHAT_ID, f"VK · #{row['did']}: {action_label} на {due:%d.%m.%Y в %H:%M} МСК. Отмена: /vkplan отменить {row['did']}.")
    except (SocialAPIError, social_post.SocialPostError) as exc:
        bot.tg_send(bot.OWNER_CHAT_ID, str(exc))
    except (ValueError, OverflowError, OSError):
        bot.tg_send(bot.OWNER_CHAT_ID, "Не удалось разобрать дату или время. Выбери их заново.")


def input_message(bot, chat_id, text, now=None):
    if chat_id != bot.OWNER_CHAT_ID:
        return False
    with plan._lock:
        if text.lstrip().startswith("/"):
            cancel(bot)
            return False
        with plan.database(bot) as db:
            if not db.execute("SELECT 1 FROM custom_input WHERE owner=?", (chat_id,)).fetchone():
                return False
            try:
                row = session(bot, db)
            except (SocialAPIError, social_post.SocialPostError) as exc:
                bot.tg_send(chat_id, str(exc))
                return True
        now = (now or datetime.now(plan.MSK)).astimezone(plan.MSK)
        raw = text.strip()
        if row["day"] and re.fullmatch(r"(?:в\s*)?\d{1,2}(?:[:.]\d{1,2})?", raw, re.I):
            raw = datetime.fromisoformat(row["day"]).strftime("%d.%m.%Y") + " " + raw
        try:
            due, error = bot.parse_schedule_time(raw, now)
            if error:
                raise SocialAPIError(error)
            propose(bot, row, due, now)
        except (SocialAPIError, ValueError, OverflowError) as exc:
            bot.tg_send(chat_id, str(exc) if isinstance(exc, SocialAPIError) else "Не удалось разобрать дату. Напиши, например, «завтра 19:30».")
        return True
