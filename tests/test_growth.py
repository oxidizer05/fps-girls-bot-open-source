"""Тесты петли роста: учёт подписок по именным ссылкам и выгрузка сводки.

Сеть не используется. Главное здесь:
  • вход по ссылке записывается на её имя, повтор апдейта не удваивает счёт;
  • отписка записывается на ту ссылку, по которой человек пришёл;
  • удержание не выдумывается раньше срока (None, пока не прошло 7 дней);
  • в сводку для GitHub не попадают отпечатки людей;
  • chat_member доходит из главного цикла до обработчика.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_growth.py
"""
import base64
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

WORK = tempfile.mkdtemp(prefix="growth_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ.pop("GROWTH_GITHUB_TOKEN", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stats  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

MSK = timezone(timedelta(hours=3))
CH = -1007000000003
NOW = datetime.now(MSK)

# ── 1. имена источников ──────────────────────────────────────────────────────

assert stats.link_label(None) == stats.NO_LINK
assert stats.link_label({"invite_link": "https://t.me/+abc", "name": "vk-pin-1"}) == "vk-pin-1"
assert stats.link_label({"invite_link": "x", "is_primary": True}) == "основная ссылка"
assert stats.link_label({"invite_link": "x"}) == "ссылка без имени"
assert stats.link_label({"name": "vk-pin-1"}, via_folder=True) == "папка"
assert stats.member_key(123) == stats.member_key(123) != stats.member_key(124)
assert "123" not in stats.member_key(123)

# ── 2. вход, повтор апдейта, выход, повторный вход ──────────────────────────

data = stats.empty()
t0 = NOW - timedelta(days=10)
a, b, c = stats.member_key(1), stats.member_key(2), stats.member_key(3)
stats.record_join(data, a, "vk-pin-1", t0)
stats.record_join(data, a, "vk-pin-1", t0)            # повтор того же апдейта
stats.record_join(data, b, "vk-pin-1", t0)
stats.record_join(data, c, stats.NO_LINK, NOW - timedelta(days=1))
s = stats.link_summary(data, NOW)
assert s["vk-pin-1"]["joined"] == 2, s                 # повтор не удвоил
assert s[stats.NO_LINK]["joined"] == 1

# b ушла через 2 дня — на ту ссылку, по которой пришла
stats.record_leave(data, b, t0 + timedelta(days=2))
stats.record_leave(data, b, t0 + timedelta(days=2))   # повтор не удвоил
s = stats.link_summary(data, NOW)["vk-pin-1"]
assert (s["joined"], s["left"], s["stayed"]) == (2, 1, 1), s
# обе пришли 10 дней назад → можно судить об удержании: одна из двух
assert s["mature"] == 2 and s["retention"] == 0.5, s
assert s["joined_7d"] == 0

# свежий подписчик: об удержании судить рано — None, а не 100%
s = stats.link_summary(data, NOW)[stats.NO_LINK]
assert s["retention"] is None and s["joined_7d"] == 1, s

# ушёл тот, кто подписался до учёта
stats.record_leave(data, stats.member_key(99), NOW)
assert stats.link_summary(data, NOW)[stats.BEFORE]["left"] == 1

# вернулась по другой ссылке — новый вход на новое имя
stats.record_join(data, b, "site-rating", NOW)
s = stats.link_summary(data, NOW)
assert s["site-rating"]["joined"] == 1

# по дням: [пришли, ушли], выход после повторного входа не потерян
day0 = t0.date().isoformat()
assert data["link_days"][day0]["vk-pin-1"] == [2, 0], data["link_days"]
day2 = (t0 + timedelta(days=2)).date().isoformat()
assert data["link_days"][day2]["vk-pin-1"] == [0, 1]
assert data["tracking_since"] == day0

# ушла в первые 7 дней, но позже 7-го дня — считается оставшейся на срок
d2 = stats.empty()
k = stats.member_key(7)
stats.record_join(d2, k, "dc-news-1", NOW - timedelta(days=20))
stats.record_leave(d2, k, NOW - timedelta(days=5))
assert stats.link_summary(d2, NOW)["dc-news-1"]["retention"] == 1.0

# ── 3. сводка для GitHub: только суммы ──────────────────────────────────────

stats.record_subscribers(data, NOW.date(), 121)
stats.record_invite_link(data, "vk-pin-1", "https://t.me/+abc", NOW)
out = stats.growth_export(data, NOW)
text = json.dumps(out, ensure_ascii=False)
for key in data["members"]:
    assert key not in text, "в выгрузку попал отпечаток человека"
assert "members" not in out
assert out["subscribers"][-1][1] == 121
assert out["invite_links"]["vk-pin-1"]["url"] == "https://t.me/+abc"
# b вернулась по site-rating — в сводке по людям она теперь там, а её первый
# приход по vk-pin-1 остаётся в разбивке по дням
assert out["links"]["vk-pin-1"]["joined"] == 1
assert out["days"][day0]["vk-pin-1"] == [2, 0]

# отчёт /links собирается и называет ссылки
report = stats.format_links_report(data, NOW)
assert "vk-pin-1" in report and "удержание 100%" in report, report
assert "до учёта — ушли 1" in report, report
assert "никто не подписывался" in stats.format_links_report(stats.empty(), NOW)

# ── 4. обработчик chat_member в боте ────────────────────────────────────────


def member(status, uid=555, is_member=None):
    m = {"status": status, "user": {"id": uid, "is_bot": False, "first_name": "A"}}
    if is_member is not None:
        m["is_member"] = is_member
    return m


ts = int(NOW.timestamp())
bot.handle_channel_member({
    "chat": {"id": CH, "type": "channel"}, "date": ts,
    "old_chat_member": member("left"), "new_chat_member": member("member"),
    "invite_link": {"invite_link": "https://t.me/+xyz", "name": "dc-verify"}})
saved = bot.load_stats()
assert stats.link_summary(saved, NOW)["dc-verify"]["joined"] == 1, saved

# смена прав админа — не вход и не выход
bot.handle_channel_member({
    "chat": {"id": CH, "type": "channel"}, "date": ts,
    "old_chat_member": member("member"), "new_chat_member": member("administrator")})
# чужой чат (группа комментариев) — не считаем
bot.handle_channel_member({
    "chat": {"id": -100777, "type": "supergroup"}, "date": ts,
    "old_chat_member": member("left", 9), "new_chat_member": member("member", 9)})
# бот — не подписчик
bot.handle_channel_member({
    "chat": {"id": CH, "type": "channel"}, "date": ts,
    "old_chat_member": {"status": "left", "user": {"id": 8, "is_bot": True}},
    "new_chat_member": {"status": "member", "user": {"id": 8, "is_bot": True}}})
saved = bot.load_stats()
assert len(saved["members"]) == 1, saved["members"]

# отписка (kicked тоже выход)
bot.handle_channel_member({
    "chat": {"id": CH, "type": "channel"}, "date": ts,
    "old_chat_member": member("member"), "new_chat_member": member("kicked")})
assert stats.link_summary(bot.load_stats(), NOW)["dc-verify"]["left"] == 1

# ── 5. команда /link: имя проверяется, ссылка запоминается ──────────────────

said, calls = [], []
bot.tg_send = lambda chat_id, text, use_html=False: said.append(text) or [1]
bot.tg_api = lambda method, **kw: calls.append((method, kw)) or {
    "ok": True, "result": {"invite_link": "https://t.me/+new", "name": kw.get("name")}}
bot.handle_link_command("Плохое имя!", 1)
assert not calls and "латиницей" in said[-1]
bot.handle_link_command("VK-Pin-2", 1)
assert calls == [("createChatInviteLink", {"chat_id": CH, "name": "vk-pin-2"})], calls
assert "https://t.me/+new" in said[-1]
bot.handle_link_command("vk-pin-2", 1)                 # второй раз — без нового вызова
assert len(calls) == 1 and "уже есть" in said[-1]
assert bot.load_stats()["invite_links"]["vk-pin-2"]["url"] == "https://t.me/+new"

# ── 6. выгрузка в GitHub ────────────────────────────────────────────────────

import requests as _requests  # noqa: E402

bot._growth_next[0] = 0
sent = []
_requests.get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("без токена — ни запроса"))
bot.maybe_export_growth()                             # токена нет — тишина
assert not sent


class _R:
    def __init__(self, code, body=None):
        self.status_code, self._body, self.text = code, body or {}, ""

    def json(self):
        return self._body


remote = {}


def fake_get(url, headers=None, timeout=None):
    assert "fps-girls-growth/contents/data/telegram.json" in url, url
    if not remote:
        return _R(404)
    return _R(200, {"sha": "abc", "content": base64.b64encode(
        remote["text"].encode()).decode()})


def fake_put(url, headers=None, json=None, timeout=None):
    sent.append(json)
    remote["text"] = base64.b64decode(json["content"]).decode()
    return _R(201)


_requests.get, _requests.put = fake_get, fake_put
os.environ["GROWTH_GITHUB_TOKEN"] = "test-token"
bot.GROWTH_REPO = "example-org/fps-girls-growth"
bot.maybe_export_growth()
assert len(sent) == 1 and "sha" not in sent[0], sent  # файла не было — создаём
exported = json.loads(remote["text"])
assert "links" in exported and "members" not in exported
assert sent[0]["message"].startswith("chore: ")

bot.maybe_export_growth()                             # рано — 6 часов не прошло
assert len(sent) == 1
bot._growth_next[0] = 0
bot.maybe_export_growth()                             # цифры те же — коммит не нужен
assert len(sent) == 1, "одинаковая сводка не должна плодить коммиты"

bot.handle_channel_member({
    "chat": {"id": CH, "type": "channel"}, "date": ts,
    "old_chat_member": member("left", 600), "new_chat_member": member("member", 600)})
bot._growth_next[0] = 0
bot.maybe_export_growth()                             # цифры изменились
assert len(sent) == 2 and sent[1]["sha"] == "abc", sent
os.environ.pop("GROWTH_GITHUB_TOKEN")

# ── 7. chat_member просится у Telegram и доходит до обработчика ─────────────

assert "chat_member" in bot.ALLOWED_UPDATES
assert "callback_query" in bot.ALLOWED_UPDATES       # кнопки не потеряли


class _InlinePool:
    def submit(self, fn):
        fn()


got = []
bot.handle_channel_member = lambda u: got.append(u)
bot.handle_my_chat_member = lambda u: got.append(("my", u))
bot.snapshot_subscribers = lambda: None
bot.maybe_export_growth = lambda: None
bot.maybe_run_daily_brief = lambda: None
bot.maybe_run_weekly_rating = lambda: None
bot.due_scheduled_drafts = lambda now=None: []
batch = [[{"update_id": 1, "chat_member": {"chat": {"id": CH}, "marker": 1}}]]


def _fake_updates(offset=None, timeout=30):
    if batch:
        return batch.pop()
    raise KeyboardInterrupt


bot.tg_get_updates = _fake_updates
try:
    bot._run_loop(None, {}, _InlinePool(), _InlinePool())
except KeyboardInterrupt:
    pass
assert got == [{"chat": {"id": CH}, "marker": 1}], got

print("ТЕСТ ПРОЙДЕН")
