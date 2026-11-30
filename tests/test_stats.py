"""Тесты статистики: учёт постов, реакции, подписчики, осторожность выводов.

Сеть не используется. Главное, что здесь проверяется, — не «считает ли»,
а НЕ ВРЁТ ЛИ: на маленькой выборке модуль обязан говорить «мало данных»,
а не выдавать красивый вывод. Пороги MIN_* не ослаблять.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_stats.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

WORK = tempfile.mkdtemp(prefix="stats_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stats  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

MSK = timezone(timedelta(hours=3))
CH = -1007000000003
# настоящий tg_get_updates: ниже его подменяет заглушка для проверки цикла,
# а секции 9 нужен именно оригинал
REAL_GET_UPDATES = bot.tg_get_updates

# ── 1. учёт поста и реакций ──────────────────────────────────────────────────

data = stats.empty()
when = datetime(2026, 8, 18, 19, 0, tzinfo=MSK)
stats.record_post(data, 101, when, title="Athena Cup", category="новости",
                  has_media=True, draft_id=7)
rec = data["posts"]["101"]
assert rec["hour"] == 19 and rec["weekday"] == 1 and rec["total"] == 0
assert rec["category"] == "новости" and rec["draft_id"] == 7

stats.record_reactions(data, 101, {"👍": 3, "🔥": 2, "😐": 0})
rec = data["posts"]["101"]
assert rec["total"] == 5, rec
assert "😐" not in rec["reactions"], rec        # нулевые не храним

# Telegram присылает АБСОЛЮТНЫЙ срез: реакцию убрали — счёт падает,
# а не продолжает расти
stats.record_reactions(data, 101, {"👍": 1})
assert data["posts"]["101"]["total"] == 1

# повторный record_post (пост переучли) не стирает реакции
stats.record_post(data, 101, when, title="Athena Cup", category="новости")
assert data["posts"]["101"]["total"] == 1

# реакция на пост, которого мы не видели, не роняет учёт
stats.record_reactions(data, 999, {"👍": 4})
assert data["posts"]["999"]["total"] == 4
assert len(stats.dated_posts(data)) == 1        # без времени → не в разбивке

# ── 2. подписчики ────────────────────────────────────────────────────────────

d0 = datetime(2026, 8, 11).date()
for i, n in enumerate([100, 104, 109, 114]):
    stats.record_subscribers(data, d0 + timedelta(days=i * 2), n)
now, change = stats.subscriber_change(data, days=7)
assert now == 114, now
assert change == 14, change                     # 114 сегодня против 100 неделю назад
# повторный снимок за тот же день не плодит строк, а обновляет
before = len(data["subs"])
stats.record_subscribers(data, d0, 101)
assert len(data["subs"]) == before and data["subs"][0][1] == 101

# ── 3. ГЛАВНОЕ: осторожность выводов ─────────────────────────────────────────

small = stats.empty()
for i in range(6):                              # постов мало
    stats.record_post(small, i, datetime(2026, 8, 10 + i, 19, 0, tzinfo=MSK))
    stats.record_reactions(small, i, {"👍": 5})
verdict, why = stats.best_hours(small)
assert verdict is None, verdict
assert "мало" in why.lower() or "хотя бы" in why, why

# постов достаточно, но все в один час — сравнивать не с чем
one_hour = stats.empty()
for i in range(14):
    one_hour_when = datetime(2026, 8, 1, 19, 0, tzinfo=MSK) + timedelta(days=i)
    stats.record_post(one_hour, i, one_hour_when)
    stats.record_reactions(one_hour, i, {"👍": 3})
verdict, why = stats.best_hours(one_hour)
assert verdict is None and "двух разных часах" in why, why

# данных хватает, но разница крошечная → это шум, а не вывод
noise = stats.empty()
i = 0
for day in range(6):
    for hour, val in ((19, 3), (13, 3)):        # почти одинаково
        stats.record_post(noise, i, datetime(2026, 8, 1 + day, hour, tzinfo=MSK))
        stats.record_reactions(noise, i, {"👍": val})
        i += 1
verdict, why = stats.best_hours(noise)
assert verdict is None, verdict
assert "случайной" in why, why

# а вот теперь разница настоящая — вывод можно произносить
real = stats.empty()
i = 0
for day in range(6):
    for hour, val in ((19, 8), (13, 2)):
        stats.record_post(real, i, datetime(2026, 8, 1 + day, hour, tzinfo=MSK))
        stats.record_reactions(real, i, {"👍": val})
        i += 1
verdict, why = stats.best_hours(real)
assert verdict and "19:00" in verdict, (verdict, why)
# выборка всё ещё небольшая → вывод обязан быть с оговоркой
assert "предварительно" in verdict, verdict

big = stats.empty()
i = 0
for day in range(20):
    for hour, val in ((19, 8), (13, 2)):
        stats.record_post(big, i, datetime(2026, 8, 1, hour, tzinfo=MSK)
                          + timedelta(days=day))
        stats.record_reactions(big, i, {"👍": val})
        i += 1
verdict, _ = stats.best_hours(big)
assert verdict and "предварительно" not in verdict, verdict

# ── 4. группировки и отчёт ───────────────────────────────────────────────────

hours = stats.group_by(real, "hour")
assert hours[19]["posts"] == 6 and hours[19]["avg"] == 8.0, hours
assert hours[13]["avg"] == 2.0, hours

top = stats.top_posts(real, 3)
assert len(top) == 3 and all(p["total"] == 8 for p in top), top

report = stats.format_report(real, subscribers_now=114)
assert "Статистика канала" in report
assert "114" in report and "По часам выхода" in report
assert "19:00" in report and "Вывод" in report
# просмотры не обещаем
assert "просмотры" in report.lower()

empty_report = stats.format_report(stats.empty())
assert "Постов пока не записано" in empty_report

# слот, где постов меньше порога, помечается «мало данных» —
# чтобы среднее по трём постам не читалось как измеренный факт
thin = stats.empty()
for i in range(3):
    stats.record_post(thin, i, datetime(2026, 8, 1 + i, 9, tzinfo=MSK))
    stats.record_reactions(thin, i, {"👍": 7})
weak = stats.format_report(thin)
assert "мало данных" in weak, weak
# а у набора, где постов в слоте достаточно, такой метки нет
assert "мало данных" not in stats.format_report(big), "лишняя метка"

# ── 5. ретенция ──────────────────────────────────────────────────────────────

many = stats.empty()
for i in range(stats.KEEP_POSTS + 40):
    stats.record_post(many, i, datetime(2026, 1, 1, 12, tzinfo=MSK)
                      + timedelta(hours=i))
assert len(many["posts"]) == stats.KEEP_POSTS, len(many["posts"])
# выкидываются самые старые
assert "0" not in many["posts"] and str(stats.KEEP_POSTS + 39) in many["posts"]

# ── 6. интеграция с ботом: разбор апдейта реакций ────────────────────────────

bot.tg_api = lambda method, **params: {"ok": True, "result": 114}

bot.handle_reaction_count({
    "chat": {"id": CH}, "message_id": 555,
    "reactions": [
        {"type": {"type": "emoji", "emoji": "🔥"}, "total_count": 4},
        {"type": {"type": "custom_emoji", "custom_emoji_id": "x"}, "total_count": 2},
    ],
})
saved = bot.load_stats()["posts"]["555"]
assert saved["total"] == 6, saved
assert saved["reactions"]["🔥"] == 4 and saved["reactions"]["кастом"] == 2, saved

# чужой чат игнорируем
bot.handle_reaction_count({"chat": {"id": -1}, "message_id": 777,
                           "reactions": [{"type": {"type": "emoji", "emoji": "👍"},
                                          "total_count": 9}]})
assert "777" not in bot.load_stats()["posts"]

# пост канала попадает в статистику вместе с рубрикой из черновика
did = bot.add_draft("Подборка артов", "текст", label="арт")
bot.update_draft(did, published={"chat_id": CH, "message_ids": [601], "at": "18.08"})
bot.remember_post({"chat": {"id": CH}, "message_id": 601,
                   "date": int(datetime(2026, 8, 18, 22, 0, tzinfo=MSK).timestamp()),
                   "text": "Подборка артов"})
post = bot.load_stats()["posts"]["601"]
assert post["category"] == "арт" and post["hour"] == 22, post
assert post["draft_id"] == did, post

# пост из чужого чата в статистику не идёт
bot.remember_post({"chat": {"id": -777}, "message_id": 602, "date": 1})
assert "602" not in bot.load_stats()["posts"]

# снимок подписчиков пишется раз в сутки
bot.snapshot_subscribers()
subs = bot.load_stats()["subs"]
assert subs and subs[-1][1] == 114, subs
bot.snapshot_subscribers()
assert len(bot.load_stats()["subs"]) == len(subs), "второй снимок за день лишний"

# ── 7. комментарии под постами ───────────────────────────────────────────────

DISC = -1007000000004
bot._discussion_chat[0] = DISC

# пост канала автоматически пересылается в группу обсуждений — это корень ветки
bot.handle_discussion_message({
    "message_id": 900, "chat": {"id": DISC, "type": "supergroup"},
    "from": {"id": 777, "is_bot": True},
    "is_automatic_forward": True,
    "forward_origin": {"type": "channel", "message_id": 601},
})
assert bot.load_stats()["threads"]["900"] == 601, bot.load_stats()["threads"]

# комментарий в этой ветке засчитывается посту 601
for cid in (901, 902):
    bot.handle_discussion_message({
        "message_id": cid, "chat": {"id": DISC, "type": "supergroup"},
        "from": {"id": 5, "is_bot": False}, "message_thread_id": 900,
        "text": "круто!",
    })
assert bot.load_stats()["posts"]["601"]["comments"] == 2

# ПОВТОРНЫЙ апдейт того же комментария не надувает счётчик
bot.handle_discussion_message({
    "message_id": 902, "chat": {"id": DISC, "type": "supergroup"},
    "from": {"id": 5, "is_bot": False}, "message_thread_id": 900, "text": "круто!",
})
assert bot.load_stats()["posts"]["601"]["comments"] == 2, "дубль посчитан"

# сообщения ботов и неизвестные ветки не считаем
bot.handle_discussion_message({
    "message_id": 903, "chat": {"id": DISC, "type": "supergroup"},
    "from": {"id": 1, "is_bot": True}, "message_thread_id": 900, "text": "я бот",
})
bot.handle_discussion_message({
    "message_id": 904, "chat": {"id": DISC, "type": "supergroup"},
    "from": {"id": 5, "is_bot": False}, "message_thread_id": 555, "text": "?",
})
assert bot.load_stats()["posts"]["601"]["comments"] == 2

# комментарии попадают в отчёт
rep = stats.format_report(bot.load_stats())
assert "комментариев" in rep or "💬" in rep, rep

# ── 8. ГЛАВНОЕ: бот не отвечает в группе комментариев ────────────────────────
# раньше любое чужое сообщение получало «⛔ Доступ только для владельца» —
# в группе это был бы комментарий бота под постом на глазах у подписчиков

said = []
bot.tg_send = lambda chat_id, text, use_html=False: said.append((chat_id, text)) or [1]
bot.handle_discussion_message({
    "message_id": 905, "chat": {"id": DISC, "type": "supergroup"},
    "from": {"id": 5, "is_bot": False}, "message_thread_id": 900, "text": "/start",
})
assert not said, f"бот заговорил в группе: {said}"

# и то же самое через НАСТОЯЩИЙ главный цикл: важна именно маршрутизация,
# потому что до неё сообщение шло в process_message с ответом «⛔ Доступ…»


class _InlinePool:
    """Пул, выполняющий задачу тут же: цикл проверяем без потоков."""

    def submit(self, fn):
        fn()


handled = []
bot.handle_discussion_message = lambda m: handled.append(m["message_id"])
bot.process_message = lambda c, t, *a: said.append((c, t))
bot.snapshot_subscribers = lambda: None
bot.due_scheduled_drafts = lambda now=None: []
bot.vk_plan.tick = lambda *_: None

batch = [[
    {"update_id": 1, "message": {                      # комментарий в группе
        "message_id": 910, "chat": {"id": DISC, "type": "supergroup"},
        "from": {"id": 5, "is_bot": False}, "text": "/start"}},
    {"update_id": 2, "message": {                      # чужая группа
        "message_id": 911, "chat": {"id": -1002222, "type": "group"},
        "from": {"id": 6, "is_bot": False}, "text": "/publish 1"}},
    {"update_id": 3, "message": {                      # личка владельца
        "message_id": 912, "chat": {"id": 123456789, "type": "private"},
        "from": {"id": 123456789, "is_bot": False}, "text": "/drafts"}},
]]


def _fake_updates(offset=None, timeout=30):
    if batch:
        return batch.pop()
    raise KeyboardInterrupt


bot.tg_get_updates = _fake_updates
said.clear()
try:
    bot._run_loop(None, {}, _InlinePool(), _InlinePool())
except KeyboardInterrupt:
    pass

assert handled == [910], f"комментарий должен уйти в счётчик: {handled}"
assert said == [(123456789, "/drafts")], f"ответы не туда: {said}"



# ── 9. подписка на апдейты уходит в Telegram ПРАВИЛЬНО ───────────────────────
# 18.08.2026 кнопки перестали работать именно здесь: список в GET-параметрах
# requests разворачивает в allowed_updates=message&allowed_updates=…, а Telegram
# такой формат молча игнорирует. Нужна JSON-строка.

import json as _json  # noqa: E402
import requests as _requests  # noqa: E402

seen = {}


class _Resp:
    headers = {"content-type": "application/json"}

    def json(self):
        return {"ok": True, "result": []}


def _fake_get(url, params=None, timeout=None):
    seen.update(params or {})
    return _Resp()


_real_get = _requests.get
_requests.get = _fake_get
try:
    REAL_GET_UPDATES(offset=5, timeout=1)
finally:
    _requests.get = _real_get

au = seen.get("allowed_updates")
assert isinstance(au, str), f"allowed_updates должен быть JSON-строкой, а не {type(au)}"
types = _json.loads(au)
# без callback_query не работают ВСЕ кнопки бота
assert "callback_query" in types, types
# без него не придут реакции, и статистика молча осталась бы пустой
assert "message_reaction_count" in types, types
assert "message" in types and "channel_post" in types, types

print("ТЕСТ ПРОЙДЕН")
