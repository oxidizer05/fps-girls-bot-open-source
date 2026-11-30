"""Тест утреннего брифа «⚡ Женские турниры и регистрации».

15.10.2026 владелец попросил: когда бриф находит новое — сразу готовить статью,
он проверит её в Telegram и опубликует. Бот раз в день сам ищет через Claude
с серверным веб-поиском и кладёт найденное черновиками-статьями. Проверяем:
  - разбор ответа модели: чистый JSON, в ```, с текстом вокруг, мусор;
  - «уже показанное» для подсказки модели: сайты да, соцсети нет;
  - запрос к API: модель, инструмент web_search_20260209 с потолком поисков,
    effort, запасная модель при отказе, продолжение после pause_turn,
    расход в логе; отказ модели;
  - прогон: посты → черновики с фото, «нового нет», ошибка Claude, неразбор,
    второй прогон, пока идёт первый;
  - расписание: первый запуск не гонит бриф, раз в сутки после заданного
    времени, выключатель;
  - команда /brief: сейчас, время, off/on, непонятный аргумент.
Сеть, Claude и Telegram подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_brief.py
"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="brief_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

# Network boundary; event classification is covered in test_news_history.py.
bot.semantic_story_duplicate = lambda item, records: None

OWNER = bot.OWNER_CHAT_ID
DRAFTS = -1001234567890
MSK = timezone(timedelta(hours=3))

sent, rich = [], []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append((chat_id, text)) or [1]
bot.tg_api = lambda method, **p: {"ok": True, "result": {"message_id": 777}}
bot.chat_message_link = lambda chat, mid: f"https://t.me/c/{chat}/{mid}"
bot.draft_chat = lambda: DRAFTS
bot.draft_format = lambda: "rich"
bot.send_rich_article = lambda chat, title, body, footer=None, images=(), reply_markup=None, **kw: \
    (rich.append({"title": title, "body": body, "images": list(images)}), (900 + len(rich), "rich"))[1]
bot.find_source_cover = lambda url: ("", "")
bot.upload_cover = lambda url: "FILE-" + url.rsplit("/", 1)[-1] if "good" in url else ""


def say():
    return " | ".join(t for _, t in sent)


def reset():
    sent.clear(); rich.clear()


# ── разбор ответа модели ─────────────────────────────────────────────────────
post = {"title": "Т", "text": "Абзац. Ещё.", "photo": "", "source_url": "https://official.example/event"}
assert bot.parse_brief_json(json.dumps({"posts": [post]})) == [post]
assert bot.parse_brief_json("```json\n" + json.dumps({"posts": [post]}) + "\n```") == [post]
assert bot.parse_brief_json("Вот бриф:\n" + json.dumps({"posts": []}) + "\nГотово") == []
for bad in ("", "нет json", "{битый", '{"items": []}', '["a"]', '{"posts": "строка"}'):
    assert bot.parse_brief_json(bad) is None, bad
print("✓ ответ модели: JSON в чистом виде, в ``` и с текстом вокруг; мусор — None")

# ── «уже показанное» ─────────────────────────────────────────────────────────
bot.remember_seen(["https://cybermos.ru/tournament/valorant/online/mk26-valorant-turnir-18/",
                   "https://x.com/someone/status/1", "https://www.reddit.com/r/cs2/x",
                   "https://t.me/csforgirls/5", "https://www.predatorleague.ru/"])
known = bot.brief_known_links()
assert "https://cybermos.ru/tournament/valorant/online/mk26-valorant-turnir-18" in known, known
assert "https://predatorleague.ru" in known, known
assert not [u for u in known if "x.com" in u or "reddit" in u or "t.me" in u], known
print("✓ «уже было в канале»: сайты турниров попадают в подсказку, соцсети — нет")

# ── запрос к Claude ──────────────────────────────────────────────────────────
calls = []


def text_msg(*texts, status="completed", refusal=False, searches=4):
    return NS(status=status, model=bot.BRIEF_MODEL, output_text="".join(texts),
              output=[NS(type="web_search_call", status="completed") for _ in range(searches)] +
                     ([NS(type="message", content=[NS(type="refusal")])] if refusal else []),
              usage=NS(input_tokens=20000, output_tokens=3000))


class FakeStream:
    def __init__(self, msg): self.msg = msg
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_response(self): return self.msg


replies = []
def fake_stream(**params):
    calls.append(params)
    return FakeStream(replies.pop(0))


bot.client = NS(responses=NS(stream=fake_stream))
payload = json.dumps({"posts": [post]})
replies[:] = [text_msg(payload)]
posts, report = bot.research_brief()
assert posts == [post], posts
assert len(calls) == 1, "один ограниченный прогон без повторных исследований"
first = calls[0]
assert first["model"] == bot.ai_provider.RESEARCH_MODEL
assert first["tools"] == [{"type": "web_search"}]
assert first["max_tool_calls"] == 8 and first["tool_choice"] == "required"
assert first["reasoning"] == {"effort": "high"}
assert first["text"]["format"]["schema"] == bot.BRIEF_SCHEMA
assert first["store"] is False and first["text"]["format"]["strict"] is True
assert "mk26-valorant-turnir-18" in first["input"] and "x.com" not in first["input"]
now = datetime.now(MSK)
assert f"{now.day} {bot.MONTHS_RU[now.month - 1]} {now.year}" in first["input"]
assert "вызовов веб-поиска 4" in report and "20000/3000" in report and "≈$" not in report, report
print("✓ OpenAI: Responses, обязательный веб-поиск, максимум 8 вызовов, JSON-схема, расход")

replies[:] = [text_msg(refusal=True)]
posts, report = bot.research_brief()
assert posts is None and "отказ" in report, report
for response in (text_msg(payload, status="incomplete"), text_msg(payload, searches=0)):
    replies[:] = [response]
    try:
        bot.research_brief()
        raise AssertionError("незавершённый ответ или ответ без поиска принят")
    except bot.ai_provider.ModelOutputError:
        pass
print("✓ отказ, обрыв и отсутствие поиска не превращаются в публикуемый бриф")

# Regression: real draft #240 had only inline CCT links; footer and cover lookup lost them.
cct = {"title": "CCT Contenders Europe 11: регистрация до 5 ноября",
       "text": '<a href="https://cctour.gg/cct-2026-contenders-europe-11/">CCT</a> — '
               '<a href="https://cctour.gg/register/">Регистрация</a>', "source_url": ""}
fixed = bot.prepare_brief_sources([cct])[0]
assert fixed["source_url"] == "https://cctour.gg/cct-2026-contenders-europe-11"
assert cct["source_url"] == "", "исходные данные не мутируются"
item = bot.json_post_to_item(fixed)
assert "[Источник](https://cctour.gg/cct-2026-contenders-europe-11)" in bot.article.build_footer(item["source_url"])
try:
    bot.prepare_brief_sources([{"title": "No source", "text": "Непроверяемый текст"}])
    raise AssertionError("unsourced post accepted")
except bot.ai_provider.ModelOutputError:
    pass
assert "pattern" in bot.BRIEF_SCHEMA["properties"]["posts"]["items"]["properties"]["source_url"]
print("✓ источник восстановлен из реальной ссылки CCT и попадает в футер; без ссылок пост отклонён")

failed = text_msg(status="failed")
failed.usage = None
replies[:] = [failed]
try:
    bot.research_brief()
    raise AssertionError("failed response accepted")
except bot.ai_provider.ModelOutputError:
    pass


# ── прогон целиком ───────────────────────────────────────────────────────────
roundup = {"title": "Куда заявиться до 5 ноября",
           "text": "Женских турниров почти нет. Горит CS2 №17.\n\n<b>CS2</b>\n"
                   "- <a href=\"https://cybermos.ru/cs2-17\">МК26 CS2 №17</a>: до 17 октября\n"
                   "- <a href=\"https://cybermos.ru/cs2-18\">МК26 CS2 №18</a>: до 31 октября\n\n"
                   "Собираете пятёрку?\n\n#Tournament #CS2",
           "photo": "https://cdn.site/good.jpg", "source_url": ""}
reset()
bot.research_brief = lambda: ([roundup], "тест")
bot.run_daily_brief()
assert len(rich) == 1 and rich[0]["title"] == "Куда заявиться до 5 ноября", rich
assert rich[0]["images"] == [{"type": "photo", "url": "FILE-good.jpg"}], rich[0]
assert "[МК26 CS2 №17](https://cybermos.ru/cs2-17)" in rich[0]["body"], rich[0]["body"]
assert "⚡ Женские турниры и регистрации: постов 1" in say() and "✅ Черновики: #" in say(), say()
assert all(chat == OWNER for chat, _ in sent)
print("✓ прогон: обзор стал черновиком-статьёй с обложкой и ссылками на турниры")

reset()
bot.run_daily_brief()
assert not rich and "уже были черновиками" in say(), say()
print("✓ тот же обзор назавтра: все его ссылки бот помнит — дубля нет")

reset()
bot.research_brief = lambda: ([], "тест")
bot.run_daily_brief()
assert "нового нет" in say() and not rich, say()
reset()
bot.research_brief = lambda: (None, "тест")
bot.run_daily_brief()
assert "не разобрал ответ" in say(), say()


class FakeAPIError(bot.openai.APIStatusError):
    def __init__(self):
        self.status_code, self.message = 400, "private upstream request data"
        self.request_id = "req_test"


def boom():
    raise FakeAPIError()


reset()
bot.research_brief = boom
bot.run_daily_brief(manual=True)
assert "ошибкой 400" in say() and "private upstream request data" not in say(), say()
assert not bot._brief_lock.locked(), "после ошибки замок снят"
print("✓ «нового нет», неразобранный ответ, ошибка Claude — владелец узнаёт, замок снимается")

reset()
bot._brief_lock.acquire()
bot.run_daily_brief(manual=True)
bot._brief_lock.release()
assert "уже собирается" in say(), say()
print("✓ второй прогон, пока идёт первый, не запускается")

# ── расписание ───────────────────────────────────────────────────────────────
runs = []
real_run = bot.run_daily_brief
bot.run_daily_brief = lambda *a, **kw: runs.append(1)


class FakeDT(datetime):
    fixed = None

    @classmethod
    def now(cls, tz=None):
        return cls.fixed.astimezone(tz) if tz else cls.fixed.replace(tzinfo=None)


bot.datetime = FakeDT


def at(day, hh, mm):
    FakeDT.fixed = datetime(2026, 10, day, hh, mm, tzinfo=MSK)
    bot.maybe_run_daily_brief()


s = bot.load_settings(); s.pop("brief_last", None); bot.save_settings(s)
at(15, 12, 0)
assert not runs and bot.load_settings()["brief_last"] == "2026-10-15"
at(15, 23, 0)
at(16, 8, 59)
assert not runs, "в день появления рубрики и до 9:00 — не гоняем"
at(16, 9, 0)
assert runs == [1] and bot.load_settings()["brief_last"] == "2026-10-16"
at(16, 15, 0)
assert runs == [1], "раз в сутки"
s = bot.load_settings(); s["brief_on"] = False; bot.save_settings(s)
at(17, 10, 0)
assert runs == [1], "выключен — не гоняем"
s = bot.load_settings(); s["brief_on"] = True; s["brief_time"] = "10:30"; bot.save_settings(s)
at(17, 10, 0)
assert runs == [1]
at(17, 10, 31)
assert runs == [1, 1]
print("✓ расписание: первый запуск ждёт завтра, раз в сутки после заданного времени, выключатель")

# ── команда /brief ───────────────────────────────────────────────────────────
reset()
bot.handle_brief_command("off", OWNER)
assert bot.load_settings()["brief_on"] is False and "выключен" in say()
reset()
bot.handle_brief_command("7:05", OWNER)
assert bot.load_settings()["brief_time"] == "07:05" and bot.load_settings()["brief_on"] is True
assert "07:05" in say(), say()
reset()
bot.handle_brief_command("25:00", OWNER)
assert "Не понял" in say() and bot.load_settings()["brief_time"] == "07:05"
reset()
bot.handle_brief_command("on", OWNER)
assert "каждый день в 07:05" in say(), say()
runs.clear()
bot.run_daily_brief = lambda chat_id=None, manual=False: runs.append((chat_id, manual))
bot.handle_brief_command("", OWNER)
assert runs == [(OWNER, True)], runs
print("✓ /brief: сейчас, время, off/on, неверное время не сохраняется")

bot.run_daily_brief = real_run
print("\nТЕСТ ПРОЙДЕН")
