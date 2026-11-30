"""Тесты кнопки «🟠 Дайджест для Reddit» в /news.

Сеть не используется: Bot API и Claude подменяются заглушками.
Главное здесь:
  • в дайджест идут только посты канала за последние 7 дней — и из статистики,
    и опубликованные ботом черновики (channel_post на свои посты не приходит);
  • текст берётся из черновика, ссылка — источник новости, иначе пост в канале;
  • ссылки ставит код, а не модель: выдуманный номер поста и повтор отбрасываются;
  • строки модели не ломают разметку Reddit, в Telegram текст экранирован;
  • длинный дайджест уходит несколькими целыми блоками <pre>;
  • пост поправили в канале — в дайджест идёт исправленный текст, и после /sync тоже;
  • без постов Claude не зовётся (не тратим деньги), ошибка и отказ — понятное сообщение;
  • кнопка есть на первом экране /news и запускает дайджест.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_reddit_digest.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

WORK = tempfile.mkdtemp(prefix="reddit_digest_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

OWNER = bot.OWNER_CHAT_ID
api, sent = [], []


def fake_tg_api(method, **p):
    api.append((method, p))
    if method == "getChat":
        return {"ok": True, "result": {"username": "fpsgirlschannel"}}
    return {"ok": True, "result": {"message_id": 1}}


bot.tg_api = fake_tg_api
bot.tg_send = lambda chat_id, text, use_html=False: sent.append((text, use_html)) or [1]

claude_calls, answers = [], []


def fake_create(**params):
    claude_calls.append(params)
    a = answers.pop(0)
    if a == "boom":
        raise RuntimeError("сеть")
    if a == "refusal":
        return NS(status="completed", output=[NS(type="message", content=[NS(type="refusal")])], output_text="")
    return NS(status="completed", output=[], output_text=json.dumps(a))


bot.client = NS(responses=NS(create=fake_create))

now = datetime.now(bot.MSK)


def at(days):
    return (now - timedelta(days=days)).isoformat()


def setup_week(posts):
    bot._save_json(bot.STATS_PATH, {"posts": posts})


bot._save_json(bot.DRAFTS_PATH, [
    {"id": 1, "title": "NAVI Javelins выиграли финал",
     "body": "<b>Финал</b> ESL Impact: NAVI Javelins &amp; Imperial 2:1",
     "source_url": "https://www.hltv.org/news/1/final (eu)"},
    {"id": 2, "title": "Анонс турнира FPS Girls по R6", "body": "Регистрация до 5 ноября"},
])
setup_week({
    "4000": {"at": at(10), "title": "старый пост", "draft_id": 1},  # вне недели
    "3000": {"reactions": {"👍": 2}, "total": 2},                   # без даты
    "5003": {"at": at(3), "title": "Анонс турнира", "draft_id": 2},
    "5001": {"at": at(2), "title": "NAVI Javelins", "draft_id": 1},
    "5002": {"at": at(1), "title": "Репин и Caveira"},             # руками, без черновика
})

# ── 1. посты недели ───────────────────────────────────────────────────────────
posts = bot.reddit_week_posts()
assert [p["mid"] for p in posts] == [5003, 5001, 5002], posts
navi = posts[1]
assert navi["title"] == "NAVI Javelins выиграли финал"
assert navi["text"] == "Финал ESL Impact: NAVI Javelins & Imperial 2:1", navi["text"]
assert navi["url"] == "https://www.hltv.org/news/1/final (eu)"
assert posts[0]["url"] == "https://t.me/fpsgirlschannel/5003", "без источника — ссылка на пост"
assert posts[2]["title"] == "Репин и Caveira" and posts[2]["text"] == ""
print("✓ посты недели: старые и без даты отброшены, текст и ссылка из черновика")

# ── 2. дайджест: ссылки из кода, выдумки модели отброшены ─────────────────────
answers[:] = [{"items": [
    {"n": 2, "line": "CS2: NAVI Javelins beat *Imperial* 2:1 in the [ESL] final."},
    {"n": 99, "line": "Made-up story"},
    {"n": 2, "line": "Duplicate"},
    {"n": 1, "line": "  R6:   FPS Girls opens   sign-ups for its tournament. "},
    {"n": 3, "line": ""},
]}]
sent.clear()
bot.reddit_weekly_digest(OWNER)
call = claude_calls[-1]
assert call["model"] == bot.ai_provider.DIGEST_MODEL and call["reasoning"]["effort"] == "medium"
assert call["text"]["format"]["schema"] == bot.REDDIT_DIGEST_SCHEMA
assert call["store"] is False and call["text"]["format"]["strict"] is True
listing = call["input"]
assert listing.startswith("#1. Анонс турнира FPS Girls по R6\nРегистрация до 5 ноября"), listing
assert "#2. NAVI Javelins выиграли финал" in listing and "#3. Репин и Caveira" in listing
assert "hltv" not in listing, "ссылки модели не показываем — ей нечего переписать"

(head, use_html), (text, pre_html) = sent
assert use_html and pre_html and "Дайджест для Reddit" in head and "2 новости из 3 постов" in head, head
assert "Скопируй блок ниже" in head and "<pre>" not in head, head
assert text.startswith("<pre>") and text.endswith("</pre>"), text
md = text[len("<pre>"):-len("</pre>")]
md = md.replace("&amp;", "&").replace("&quot;", '"').replace("&#x27;", "'")
expected = (
    "**This week in women's FPS esports**\n\n"
    "- CS2: NAVI Javelins beat \\*Imperial\\* 2:1 in the \\[ESL\\] final. "
    "[Source](https://www.hltv.org/news/1/final%20%28eu%29)\n"
    "- R6: FPS Girls opens sign-ups for its tournament. "
    "[Source](https://t.me/fpsgirlschannel/5003)\n\n"
    "More news every day: [FPS Girls on Telegram](https://t.me/fpsgirlschannel)"
)
assert md == expected, md
assert "Made-up" not in md and "Duplicate" not in md
print("✓ дайджест: ссылки ставит код, чужой номер и повтор отброшены, разметка экранирована")

# ── 3. HTML в Telegram экранирован ────────────────────────────────────────────
answers[:] = [{"items": [{"n": 2, "line": "CS2: <b>tag</b> & co"}]}]
sent.clear()
bot.reddit_weekly_digest(OWNER)
assert "&lt;b&gt;tag&lt;/b&gt; &amp; co" in sent[1][0], sent
print("✓ строки модели в Telegram экранированы")

# ── 3б. длинный дайджест: несколько целых блоков, текст не теряется ───────────
long_md = "\n".join(f"- line {i} " + "&" * 300 for i in range(40))
blocks = bot._pre_chunks(long_md)
assert len(blocks) > 1, len(blocks)
assert all(b.startswith("<pre>") and b.endswith("</pre>") and b.count("<pre>") == 1
           and len(b) <= 4000 for b in blocks), [len(b) for b in blocks]
import html as _html  # noqa: E402
assert "\n".join(_html.unescape(b[5:-6]) for b in blocks) == long_md
huge = "x" * 5000 + '"' * 2000  # одна строка длиннее любого сообщения
assert all(len(b) <= 4000 for b in bot._pre_chunks(huge))
assert "".join(_html.unescape(b[5:-6]) for b in bot._pre_chunks(huge)) == huge
answers[:] = [{"items": [{"n": 2, "line": "CS2: " + "long story " * 20} for _ in range(1)]
              + [{"n": n, "line": "R6: " + "x" * 3000} for n in (1, 3)]}]
sent.clear()
bot.reddit_weekly_digest(OWNER)
assert len(sent) >= 3 and "блоках" in sent[0][0], [t[:60] for t, _ in sent]
assert all(t.startswith("<pre>") and t.endswith("</pre>") for t, _ in sent[1:])
print("✓ длинный дайджест — несколько целых блоков <pre>")

# ── 3в. пост поправили в канале — дайджест берёт исправление ──────────────────
bot._save_json(bot.CROSSMAP_PATH, {
    "5001": {"tg_ids": [5001], "text_tg_id": 5001, "draft_id": 1},
    "6001": {"tg_ids": [6001, 6002], "text_tg_id": 6002},
})
assert bot.mark_cross_edited(5001, "Поправка: NAVI Javelins проиграли\nСчёт 1:2 в пользу Imperial", [])
bot.clear_pending_edit("5001")  # /sync прошёл — исправление всё равно помним
assert bot.load_crossmap()["5001"]["edited_text"].startswith("Поправка")
bot.mark_cross_edited(6001, "подпись под фото", [])  # не то сообщение — не берём
assert "edited_text" not in bot.load_crossmap()["6001"]
cm = bot.load_crossmap()
cm["7001"] = {"tg_ids": [7001, 7002], "text_tg_id": None}  # длинный пост из кусков
bot._save_json(bot.CROSSMAP_PATH, cm)
bot.mark_cross_edited(7001, "только первый кусок", [])
assert "edited_text" not in bot.load_crossmap()["7001"], "обрывок за весь текст не берём"
bot.mark_cross_edited(5001, "", [])  # пустая правка не стирает прошлую
assert bot.load_crossmap()["5001"]["edited_text"].startswith("Поправка")
bot.save_cross_entry([5001], 5001, {}, draft_id=1)  # /recross пишет запись заново
assert bot.load_crossmap()["5001"]["edited_text"].startswith("Поправка"), "recross не теряет правку"
navi = [p for p in bot.reddit_week_posts() if p["mid"] == 5001][0]
assert navi["title"] == "Поправка: NAVI Javelins проиграли", navi
assert navi["text"] == "Счёт 1:2 в пользу Imperial", navi
assert navi["url"] == "https://www.hltv.org/news/1/final (eu)", "ссылка остаётся из черновика"
print("✓ исправленный пост — в дайджест идёт правка, и после /sync тоже")

# ── 4. ничего не нашлось, сбой, отказ ─────────────────────────────────────────
answers[:] = [{"items": []}, "boom", "refusal"]
sent.clear()
bot.reddit_weekly_digest(OWNER)
bot.reddit_weekly_digest(OWNER)
bot.reddit_weekly_digest(OWNER)
assert "новостей для Reddit не нашлось" in sent[0][0], sent[0]
assert sent[1][0].startswith("⚠️ Не получилось") and "сеть" in sent[1][0], sent[1]
assert "отказался" in sent[2][0], sent[2]
print("✓ пусто, сбой сети и отказ — понятные сообщения")

# ── 5. пустая неделя: Claude не зовём ─────────────────────────────────────────
setup_week({"4000": {"at": at(10), "title": "старый"}})
calls_before = len(claude_calls)
sent.clear()
bot.reddit_weekly_digest(OWNER)
assert len(claude_calls) == calls_before, "без постов платить не за что"
assert "не было постов" in sent[0][0], sent
print("✓ пустая неделя — без вызова Claude")

# ── 6. /redditdigest и старая кнопка ─────────────────────────────────────────
runs = []
real_digest = bot.reddit_weekly_digest
bot.reddit_weekly_digest = lambda chat_id: runs.append(chat_id)
bot._pending_link[OWNER] = True
api.clear()
bot.process_message(OWNER, "/redditdigest")
assert runs == [OWNER] and OWNER not in bot._pending_link, runs
messages = [p for m, p in api if m == "sendMessage"]
assert messages and "Собираю дайджест" in messages[0]["text"]

runs.clear()
bot._pending_link[OWNER] = True
api.clear()
bot.handle_callback({"id": "1", "from": {"id": OWNER}, "data": "nm:reddit",
                     "message": {"chat": {"id": OWNER}, "message_id": 77}})
assert runs == [OWNER], runs
assert OWNER not in bot._pending_link, "ожидание ссылки снято"
edits = [p for m, p in api if m == "editMessageText"]
assert edits and edits[0]["message_id"] == 77 and "Собираю дайджест" in edits[0]["text"]

# чужой человек кнопку не нажмёт
runs.clear()
bot.process_message(12345, "/redditdigest")
bot.handle_callback({"id": "2", "from": {"id": 12345}, "data": "nm:reddit",
                     "message": {"chat": {"id": 12345}, "message_id": 78}})
assert runs == []
bot.reddit_weekly_digest = real_digest
print("✓ /redditdigest и старая кнопка запускают дайджест для владельца")

# ── 7. посты, опубликованные ботом из черновиков (в статистике их нет) ────────
stamp = lambda days: (now - timedelta(days=days)).strftime("%d.%m %H:%M")  # noqa: E731
bot._save_json(bot.DRAFTS_PATH, [
    {"id": 10, "title": "Финал Winio Crown Series", "body": "Квалификации стартуют",
     "source_url": "https://winio.gg/crown",
     "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [5018], "at": stamp(5)}},
    {"id": 11, "title": "Арт недели", "body": "Подборка",
     "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [5022, 5023], "at": stamp(1)}},
    {"id": 12, "title": "Старое", "body": "x",
     "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [4900], "at": stamp(9)}},
    {"id": 13, "title": "Уже в статистике", "body": "из черновика",
     "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [5021], "at": stamp(2)}},
    {"id": 14, "title": "Не опубликован", "body": "черновик"},
    {"id": 15, "title": "Чужой канал", "body": "x",
     "published": {"chat_id": -100777, "message_ids": [9], "at": stamp(1)}},
])
setup_week({"5021": {"at": at(2), "title": "Winio вручную", "draft_id": 13}})
posts = bot.reddit_week_posts()
assert [p["mid"] for p in posts] == [5018, 5021, 5022], [(p["mid"], p["title"]) for p in posts]
assert posts[0]["url"] == "https://winio.gg/crown" and posts[0]["text"] == "Квалификации стартуют"
assert posts[1]["title"] == "Уже в статистике", "пост из stats не дублируется черновиком"
assert posts[2]["url"] == "https://t.me/fpsgirlschannel/5022", "альбом — ссылка на первый id"
print("✓ опубликованные черновики недели в дайджесте, без дублей и чужих каналов")

# дата публикации без года: под Новый год «31.12» — это прошлый год
jan = datetime(2027, 1, 2, 12, 0, tzinfo=bot.MSK)
assert bot._published_at("31.12 23:00", jan) == datetime(2026, 12, 31, 23, 0, tzinfo=bot.MSK)
assert bot._published_at("01.01 10:00", jan) == datetime(2027, 1, 1, 10, 0, tzinfo=bot.MSK)
assert bot._published_at("18.08", jan) is None and bot._published_at(None, jan) is None
print("✓ дата публикации без года читается и через Новый год")

# склонение в сообщении владельцу
forms = ("новость", "новости", "новостей")
assert [bot._ru_plural(n, *forms) for n in (1, 2, 4, 5, 11, 12, 21, 22, 25, 111)] == \
    ["новость", "новости", "новости", "новостей", "новостей", "новостей",
     "новость", "новости", "новостей", "новостей"]
print("✓ «1 новость», «2 новости», «5 новостей»")

print("\nТЕСТ ПРОЙДЕН")
