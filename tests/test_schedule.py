"""Тесты отложенной публикации: разбор времени, хранение, срабатывание.

Telegram не вызывается — проверяется только логика.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_schedule.py
"""
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta

WORK = tempfile.mkdtemp(prefix="schedule_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

sent = []
markups = []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append(text) or [1]
bot.tg_api = lambda method, **params: (
    markups.append((method, params.get("reply_markup"))) or
    {"ok": True, "result": {"message_id": 1}})

MSK = bot.MSK
NOW = datetime(2026, 7, 30, 15, 0, tzinfo=MSK)   # четверг, день


def when(text, now=NOW):
    got, err = bot.parse_schedule_time(text, now)
    assert err is None, f"{text!r} → ошибка {err!r}"
    return got


def fails(text, now=NOW):
    got, err = bot.parse_schedule_time(text, now)
    assert got is None and err, f"{text!r} разобралось как {got}"
    return err


# ── 1. разбор времени ────────────────────────────────────────────────────────

# время без даты: сегодня, если ещё не прошло
assert when("18:00") == datetime(2026, 7, 30, 18, 0, tzinfo=MSK)
# уже прошло сегодня → значит завтра (владелец пишет «в 9 утра», а сейчас день)
assert when("9:00") == datetime(2026, 7, 31, 9, 0, tzinfo=MSK)

# ключевые слова
assert when("завтра 10:00") == datetime(2026, 7, 31, 10, 0, tzinfo=MSK)
assert when("завтра в 10:00") == datetime(2026, 7, 31, 10, 0, tzinfo=MSK)
assert when("послезавтра 8:30") == datetime(2026, 8, 1, 8, 30, tzinfo=MSK)
assert when("сегодня 23:59") == datetime(2026, 7, 30, 23, 59, tzinfo=MSK)
assert when("Завтра В 10:00") == datetime(2026, 7, 31, 10, 0, tzinfo=MSK)
# «завтра в 18» — без минут
assert when("завтра в 18") == datetime(2026, 7, 31, 18, 0, tzinfo=MSK)

# ГЛАВНАЯ ЛОВУШКА: точка — разделитель и в дате, и во времени.
# «25.12 18:00» не должно прочитаться как время 25:12
assert when("25.12 18:00") == datetime(2026, 12, 25, 18, 0, tzinfo=MSK)
assert when("25.12.2027 18:00") == datetime(2027, 12, 25, 18, 0, tzinfo=MSK)
assert when("25.12.27 9:05") == datetime(2027, 12, 25, 9, 5, tzinfo=MSK)
assert when("1.8 12:00") == datetime(2026, 8, 1, 12, 0, tzinfo=MSK)
# время через точку тоже принимаем
assert when("завтра 18.30") == datetime(2026, 7, 31, 18, 30, tzinfo=MSK)
# дата без года, которая уже прошла → следующий год
assert when("5.01 12:00") == datetime(2027, 1, 5, 12, 0, tzinfo=MSK)

# «через …»
assert when("через 2 часа") == NOW + timedelta(hours=2)
assert when("через час") == NOW + timedelta(hours=1)
assert when("через 30 минут") == NOW + timedelta(minutes=30)
assert when("через 3 дня") == NOW + timedelta(days=3)

# ── 2. понятные отказы вместо молчания ───────────────────────────────────────

assert "время" in fails("завтра").lower()          # день есть, времени нет
assert "время" in fails("25.12").lower()
assert "не бывает" in fails("завтра 99:99")
assert "прошло" in fails("сегодня 10:00")          # сегодня, но уже 15:00
assert "нет в календаре" in fails("31.02 10:00")
fails("когда-нибудь потом")
fails("")

# ── 3. хранение и снятие ─────────────────────────────────────────────────────

did = bot.add_draft("новость", "Текст про VCT Game Changers")
assert bot.scheduled_at(bot.get_draft(did)) is None

sent.clear()
assert bot.schedule_draft(did, "завтра 10:00", 123456789) is True
stored = bot.scheduled_at(bot.get_draft(did))
assert stored == datetime(2026, 7, 31, 10, 0, tzinfo=MSK) or stored.hour == 10, stored
assert any("выйдет в канал" in t for t in sent), sent

# кнопки отложенного черновика: публикация сейчас + отмена, а не «Отложить»
kb = bot.draft_keyboard(did)
flat = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
assert f"unsch:{did}" in flat and f"sch:{did}" not in flat, flat
assert f"pub:{did}" in flat and f"rm:{did}" in flat, flat

# отмена возвращает обычные кнопки
sent.clear()
bot.unschedule_draft(did, 123456789)
assert bot.scheduled_at(bot.get_draft(did)) is None
flat = [b["callback_data"] for row in bot.draft_keyboard(did)["inline_keyboard"]
        for b in row]
assert f"sch:{did}" in flat and f"unsch:{did}" not in flat, flat
assert any("отменил" in t.lower() for t in sent), sent

# отмена, когда откладывать нечего — честный ответ, а не тишина
sent.clear()
bot.unschedule_draft(did, 123456789)
assert any("нет отложенной" in t for t in sent), sent

# опубликованный черновик откладывать поздно
bot.update_draft(did, published={"chat_id": -100, "message_ids": [7], "at": "30.07"})
sent.clear()
assert bot.schedule_draft(did, "завтра 10:00", 123456789) is False
assert any("уже опубликован" in t for t in sent), sent
assert bot.scheduled_at(bot.get_draft(did)) is None

# несуществующий черновик
sent.clear()
assert bot.schedule_draft(999, "завтра 10:00", 123456789) is False
assert any("не найден" in t for t in sent), sent

# ── 4. срабатывание по времени ───────────────────────────────────────────────

past = bot.add_draft("пора", "Этот выходит сейчас")
future = bot.add_draft("рано", "Этот ещё ждёт")
bot.update_draft(past, scheduled_at=(datetime.now(MSK) - timedelta(minutes=1)).isoformat())
bot.update_draft(future, scheduled_at=(datetime.now(MSK) + timedelta(days=1)).isoformat())

due = bot.due_scheduled_drafts()
assert [d for d, _ in due] == [past], due
# время снимается СРАЗУ: иначе при ошибке публикации бот дёргал бы её
# бесконечно, каждые полминуты (и мог бы задвоить пост)
assert bot.scheduled_at(bot.get_draft(past)) is None
assert bot.due_scheduled_drafts() == []
# будущий черновик не тронут
assert bot.scheduled_at(bot.get_draft(future)) is not None

# удалённые, публикуемые и уже опубликованные не выходят по расписанию
for flag in ("deleted", "publishing"):
    tmp = bot.add_draft("пропуск", "не должен выйти")
    bot.update_draft(tmp, scheduled_at=(datetime.now(MSK) - timedelta(minutes=1)).isoformat(),
                     **{flag: True})
    assert bot.due_scheduled_drafts() == [], flag
    bot.update_draft(tmp, deleted=True, publishing=False, scheduled_at=None)

# битое время не роняет цикл и снимается, чтобы не мешать каждый опрос
broken = bot.add_draft("битый", "время испорчено")
bot.update_draft(broken, scheduled_at="не время")
assert bot.due_scheduled_drafts() == []
assert bot.get_draft(broken).get("scheduled_at") is None

# наивное время без зоны (например, из ранней версии) считаем московским
naive = bot.add_draft("без зоны", "старая запись")
bot.update_draft(naive, scheduled_at=(datetime.now(MSK) - timedelta(minutes=5))
                 .replace(tzinfo=None).isoformat())
assert [d for d, _ in bot.due_scheduled_drafts()] == [naive]

# ── 5. ручная публикация снимает отложку ─────────────────────────────────────

manual = bot.add_draft("вручную", "Опубликован кнопкой раньше срока")
bot.update_draft(manual, scheduled_at=(datetime.now(MSK) + timedelta(hours=5)).isoformat())
bot.tg_send_media_group = lambda chat_id, photos, caption="": []
bot._run_crosspost = lambda fn, *a: None
bot.publish_draft(manual, 123456789)
assert bot.get_draft(manual).get("published"), "черновик должен опубликоваться"
assert bot.scheduled_at(bot.get_draft(manual)) is None, \
    "после ручной публикации расписание должно сниматься"

# ── 6. план постинга и свободные слоты ───────────────────────────────────────

for d in bot.load_drafts():          # чистое расписание
    bot.update_draft(d["id"], scheduled_at=None)

# будни и выходные живут по разным сеткам
assert bot.day_slots(datetime(2026, 7, 30).date()) is bot.WEEKDAY_SLOTS   # четверг
assert bot.day_slots(datetime(2026, 8, 1).date()) is bot.WEEKEND_SLOTS    # суббота

# предложения: только будущее, по порядку, без дублей
slots = bot.suggest_slots(3, now=NOW)
assert len(slots) == 3, slots
times = [w for w, _, _ in slots]
assert all(t > NOW for t in times), times
assert times == sorted(times), times
# 30 июля 15:00 → ближайшие будние слоты 19:00 и 22:00, дальше утро 31-го
assert times[0] == datetime(2026, 7, 30, 19, 0, tzinfo=MSK), times
assert times[1] == datetime(2026, 7, 30, 22, 0, tzinfo=MSK), times
assert times[2].date() == datetime(2026, 7, 31).date(), times

# занятый слот в предложениях не повторяется
busy = bot.add_draft("занял вечер", "пост на 19:00")
bot.update_draft(busy, scheduled_at=datetime(2026, 7, 30, 19, 0, tzinfo=MSK).isoformat())
free = [w for w, _, _ in bot.suggest_slots(3, now=NOW)]
assert datetime(2026, 7, 30, 19, 0, tzinfo=MSK) not in free, free
# и слишком близкие к нему тоже (минимум 1,5 часа между постами)
assert all(abs(w - datetime(2026, 7, 30, 19, 0, tzinfo=MSK)) >= bot.MIN_POST_GAP
           for w in free), free
# а для САМОГО этого черновика его же время не считается занятым (перенос)
own = [w for w, _, _ in bot.suggest_slots(3, now=NOW, skip_did=busy)]
assert datetime(2026, 7, 30, 19, 0, tzinfo=MSK) in own, own

# ── 7. защита от двух постов на одно время ───────────────────────────────────
# ВАЖНО: schedule_draft разбирает время относительно НАСТОЯЩЕГО «сейчас»
# (фиксированный NOW принимает только parse_schedule_time), поэтому здесь
# берём даты от реального времени, иначе тест ломается на следующий день.

for d in bot.load_drafts():
    bot.update_draft(d["id"], scheduled_at=None)

REAL = datetime.now(MSK)
evening = (REAL + timedelta(days=1)).replace(hour=19, minute=0,
                                             second=0, microsecond=0)

busy2 = bot.add_draft("занял вечер", "пост на вечер")
bot.update_draft(busy2, scheduled_at=evening.isoformat())

second = bot.add_draft("второй", "тоже хочет вечер")
sent.clear(); markups.clear()
res = bot.schedule_draft(second, evening.strftime("%d.%m.%Y %H:%M"), 123456789)
assert res == "clash", res                       # не False: это не «не понял»
assert bot.scheduled_at(bot.get_draft(second)) is None, "не должен встать"

buttons = [b["callback_data"] for _, kb in markups if kb
           for row in kb.get("inline_keyboard", []) for b in row]
# предложены «всё равно» и запасные слоты
assert any(c.startswith(f"sf:{second}:") for c in buttons), buttons
assert any(c.startswith(f"sd:{second}:") for c in buttons), buttons

# получасом позже — всё ещё накладка (окно 1,5 часа)
assert bot.schedule_draft(second, (evening + timedelta(minutes=30))
                          .strftime("%d.%m.%Y %H:%M"), 123456789) == "clash"

# «всё равно поставить» действительно ставит
assert bot.schedule_draft(second, evening.strftime("%d.%m.%Y %H:%M"),
                          123456789, force=True) is True
assert bot.scheduled_at(bot.get_draft(second)) is not None

# далёкое время конфликтом не считается
third = bot.add_draft("третий", "утро следующего дня")
morning = (REAL + timedelta(days=2)).replace(hour=9, minute=0,
                                             second=0, microsecond=0)
assert bot.schedule_draft(third, morning.strftime("%d.%m.%Y %H:%M"),
                          123456789) is True

# перенос САМОГО поста на его же время — не накладка сам с собой
assert bot.schedule_draft(third, morning.strftime("%d.%m.%Y %H:%M"),
                          123456789) is True

# ── 8. вид расписания и план ─────────────────────────────────────────────────

view = bot.format_schedule_view()
assert "Расписание постов" in view
assert f"#{busy2}" in view and f"#{third}" in view, view
assert "19:00" in view and "09:00" in view, view
assert "Свободные слоты" in view, view
assert any(m in view for m in bot.MONTHS_RU), view      # человеческие даты
assert "Всего в очереди: 3" in view, view

# просроченный помечается, а не теряется
overdue = bot.add_draft("просрочен", "должен был выйти")
bot.update_draft(overdue, scheduled_at=(REAL - timedelta(hours=3)).isoformat())
assert "просрочен" in bot.format_schedule_view()

plan = bot.format_posting_plan()
assert "План постинга" in plan and "Будни" in plan and "Выходные" in plan
for hh, _, _, _ in bot.WEEKDAY_SLOTS:
    assert f"{hh:02d}:" in plan, (hh, plan)

# пустое расписание не падает
for d in bot.load_drafts():
    bot.update_draft(d["id"], scheduled_at=None)
assert "Пока ничего не запланировано" in bot.format_schedule_view()

# ── 9. общий календарь Telegram и VK ─────────────────────────────────────────

both = bot.add_draft("**Команды < R6**", "Две площадки")
other = bot.add_draft("проверка", "Публикация ждёт Telegram")
confirmed = bot.add_draft("готово", "Подтверждено в Telegram и VK")
tg_due = NOW.replace(hour=16)
vk_due = NOW.replace(hour=18)
bot.update_draft(both, scheduled_at=tg_due.isoformat())
bot.update_draft(confirmed, published={"chat_id": bot.CHANNEL_ID, "message_ids": [5500], "at": "30.07 14:01"})
with bot.vk_plan.database(bot) as db:
    db.executemany("INSERT INTO queue VALUES (?,?,'{}',?, '')", [
        (both, vk_due.isoformat(), "queued"),
        (other, NOW.replace(hour=14).isoformat(), "waiting_telegram"),
        (confirmed, NOW.replace(hour=14).isoformat(), "sending"),
        (9999, vk_due.isoformat(), "cancelled"),
    ])
with closing(sqlite3.connect(os.path.join(WORK, "selected_publications.sqlite3"))) as db, db:
    db.execute("CREATE TABLE sends (platform TEXT, did INTEGER, state TEXT, sent_at TEXT)")
    db.execute("INSERT INTO sends VALUES ('vk',?,'sent','2026-07-30T11:40:00+00:00')", (confirmed,))

calendar = bot.publication_calendar.snapshot(bot, NOW)
rows = calendar["rows"]
assert calendar["timezone"] == "Europe/Moscow", calendar
assert [(r["platform"], r["status"], r["draft_id"]) for r in rows] == [
    ("vk", "waiting_telegram", other), ("telegram", "queued", both), ("vk", "queued", both),
    ("vk", "published", confirmed), ("telegram", "published", confirmed),
], rows
assert rows[3]["published_at"] == "2026-07-30T14:40:00+03:00", rows[3]
assert rows[1]["title"] == "Команды < R6" and rows[1]["scheduled_at"] == tg_due.isoformat(), rows[1]

view = bot.format_schedule_view(NOW)
assert view.index(f"16:00 — Telegram · #{both}") < view.index(f"18:00 — VK · #{both}"), view
assert "Команды &lt; R6" in view and "Требуют внимания" in view and "ждёт Telegram" in view, view
assert "Опубликовано за 7 дней" in view and f"14:40 — VK · #{confirmed}" in view, view
with bot.vk_plan.database(bot) as db:
    db.execute("INSERT INTO settings VALUES ('enabled', 'off')")
assert "план VK на паузе" in bot.format_schedule_view(NOW)

# У длинного календаря отдельные сообщения сохраняют полные строки и HTML-теги.
for index in range(22):
    did = bot.add_draft("&" * 60, "Длинный для Telegram заголовок")
    bot.update_draft(did, scheduled_at=(vk_due + timedelta(minutes=index)).isoformat())
sent.clear()
bot.process_message(bot.OWNER_CHAT_ID, "/schedule")
assert len(sent) > 1, sent
assert all(len(part.encode("utf-16-le")) // 2 <= 3800 for part in sent)
assert all(part.count("<b>") == part.count("</b>") and part.count("<code>") == part.count("</code>")
           for part in sent), sent
assert "".join(sent) == bot.format_schedule_view(), sent

# ── 10. метки времени в кнопках ──────────────────────────────────────────────

t = datetime(2026, 12, 25, 18, 30, tzinfo=MSK)
assert bot._unstamp(bot._stamp(t)) == t
assert bot._unstamp("мусор") is None
assert bot._unstamp("") is None
# callback_data ограничен 64 байтами
assert len(f"sd:999:{bot._stamp(t)}") < 64

print("ТЕСТ ПРОЙДЕН")
