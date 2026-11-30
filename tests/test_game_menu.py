"""Тесты команд /news и /newslink, выбора игр и рубрик.

Проверяет и то, что удалённые команды больше не тратят деньги, и что
свободный текст не запускает платный поиск.

Сеть не используется: сбор новостей и рубрики подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_game_menu.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="menu_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["OWNER_CHAT_ID"] = "123456789"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

OWNER = 123456789
# настоящий обработчик ссылки: ниже он подменяется заглушкой, а в конце
# нужен обратно — проверить, что закрытая страница не даёт пустой черновик
REAL_RUN_LINK_NEWS = bot.run_link_news
calls = []     # вызовы Bot API
said = []      # тексты владельцу
searched = []  # с какими аргументами пошёл сбор новостей
rubrics = []   # какие рубрики отработали

bot.tg_send = lambda chat_id, text, use_html=False: said.append(str(text)) or [1]
bot.tg_api = lambda method, **params: (calls.append((method, params))
                                       or {"ok": True, "result": {"message_id": 7}})
bot.handle_news_articles = lambda args="", women_only=False: (
    searched.append((args, women_only)) or ([], "пусто"))
bot.send_draft = lambda chat_id, title, body, photos=(), preset=None: None
# рубрики клипов/арта/косплея: только фиксируем вызов
bot.run_video_digest = lambda game, chat_id: rubrics.append(("video", game))
bot.handle_art = lambda args="", preset=None: (rubrics.append(("art", args)), ([], ""))[1]
bot.handle_cosplay = lambda args="", preset=None: (
    rubrics.append(("cosplay", args)), ([], ""))[1]


def last(method):
    return next((p for m, p in reversed(calls) if m == method), None)


def buttons(params):
    return [b for row in params["reply_markup"]["inline_keyboard"] for b in row]


# ── 1. /news без аргументов сразу открывает выбор игр ────────────────────────
bot._pending_link[OWNER] = True
bot.process_message(OWNER, "/news")
assert not searched, "поиск не должен стартовать до выбора"
root = last("sendMessage")
assert "По каким играм" in root["text"] and root["reply_markup"] == bot.games_keyboard(bot.ALL_GAME_CODES)
assert OWNER not in bot._pending_link

# ── 2. Старая кнопка «Авто-новости» открывает тот же выбор игр ─────────────────
calls.clear(); said.clear()
bot.handle_callback({"id": "c1", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "nm:auto"})
assert not searched, searched
step = last("editMessageText")
assert "По каким играм" in step["text"], step
labels = [b["text"] for b in buttons(step)]
codes = [b["callback_data"] for b in buttons(step)]
assert all(l.startswith("✅") for l in labels[:5]), labels
assert labels[-2:] == ["🌐 Общий поиск, без игры", "➡️ Дальше"], labels
assert codes[:5] == ["g:cvsat:c", "g:cvsat:v", "g:cvsat:s", "g:cvsat:a", "g:cvsat:t"], codes
assert codes[-1] == "gr:cvsat", codes
# ключи игр в меню бот действительно понимает
for _, key, _ in bot.GAME_MENU:
    assert key in bot.GAME_ALIASES, key

# ── 3. галочки снимаются и ставятся, поиск при этом не идёт ───────────────────
calls.clear()
bot.handle_callback({"id": "c2", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "g:cvsat:v"})              # снять Valorant
assert not searched, searched
kb = buttons(last("editMessageReplyMarkup"))
assert any(b["text"] == "☐ 🎯 Valorant" for b in kb), [b["text"] for b in kb]
assert kb[-1]["callback_data"] == "gr:csat"

bot.handle_callback({"id": "c3", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "g:csat:v"})               # вернуть Valorant
kb = buttons(last("editMessageReplyMarkup"))
# порядок кодов держится как в меню, а не по времени нажатий
assert kb[-1]["callback_data"] == "gr:cvsat"

# ── 4. «Дальше» → рубрики; пустой выбор дальше не пускает ─────────────────────
calls.clear(); said.clear()
bot.handle_callback({"id": "c4", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "gr:cv"})
step = last("editMessageText")
assert "🔫 CS2, 🎯 Valorant" in step["text"] and "Что искать" in step["text"], step
assert [b["callback_data"] for b in buttons(step)] == [
    "run:cv:n", "run:cv:w", "run:cv:v", "run:cv:a", "run:cv:k"], step

calls.clear(); said.clear()
bot.handle_callback({"id": "c5", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "gr:-"})
assert any("хотя бы одну" in s for s in said), said
assert last("editMessageText") is None, "с пустым выбором рубрики не показываем"

# ── 5. рубрика «свежие новости» по двум играм = два поиска ────────────────────
calls.clear(); said.clear(); searched.clear()
bot.handle_callback({"id": "c6", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "run:cv:n"})
assert searched == [("cs2", False), ("valorant", False)], searched
assert any("Игр выбрано: 2" in s for s in said), said

# ── 6. рубрика «женский киберспорт» ищет только по женским сообществам ────────
calls.clear(); said.clear(); searched.clear()
bot.handle_callback({"id": "c7", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "run:c:w"})
assert searched == [("cs2", True)], searched

# ── 7. «Все игры сразу» = один поиск без фильтра ──────────────────────────────
calls.clear(); said.clear(); searched.clear()
bot.handle_callback({"id": "c8", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "gr:all"})
assert [b["callback_data"] for b in buttons(last("editMessageText"))][0] == "run:all:n"
bot.handle_callback({"id": "c9", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "run:all:n"})
assert searched == [("", False)], searched

# ── 8. рубрики клипов, арта и косплея вызывают свои сборщики ──────────────────
# клипы запускаются сразу, а подборки (арт, косплей) сначала спрашивают
# вёрстку — поэтому у них нажатие двойное (см. секцию про выбор вёрстки ниже)
for code, name, data in (("v", "video", "run:c:v"),
                         ("a", "art", "gp:c:a:a"),
                         ("k", "cosplay", "gp:c:k:a")):
    calls.clear(); said.clear(); rubrics.clear()
    bot.handle_callback({"id": "c10", "from": {"id": OWNER},
                         "message": {"message_id": 7, "chat": {"id": OWNER}},
                         "data": data})
    assert rubrics == [(name, "cs2")], (code, rubrics)

# ── 9. /news cs2 по-прежнему запускается сразу, без меню ──────────────────────
calls.clear(); said.clear(); searched.clear()
bot.process_message(OWNER, "/news cs2 reddit")
assert searched == [("cs2 reddit", False)], searched
assert last("sendMessage") is None, "меню появляться не должно"

# ── 10. удалённые команды не запускают платный сбор ───────────────────────────
for cmd in ("/video", "/art", "/cosplay", "/x", "/reddit", "/video cs2"):
    calls.clear(); said.clear(); searched.clear(); rubrics.clear()
    bot.process_message(OWNER, cmd)
    assert not searched and not rubrics, (cmd, searched, rubrics)
    # вместо старой команды — подсказка
    assert last("sendMessage"), cmd

# ── 11. свободный текст больше не тратит Claude и Tavily ──────────────────────
calls.clear(); said.clear(); searched.clear()
bot.process_message(OWNER, "добавил тебя в новый канал")
assert not searched, searched
hint = last("sendMessage")
assert all(cmd in hint["text"] for cmd in ("/news", "/newslink", "/redditdigest")), hint
assert "reply_markup" not in hint, hint

# ── 12. ссылка сообщением сразу идёт в разбор ─────────────────────────────────
links = []
bot.run_link_news = lambda url, chat_id: links.append(url)
calls.clear(); said.clear()
bot.process_message(OWNER, "глянь https://example.com/news/1 — годно?")
assert links == ["https://example.com/news/1"], links

# команда /newslink ждёт ссылку и снимает ожидание ввода для правки
links.clear(); said.clear()
bot._pending_rewrite[OWNER] = 5
bot.process_message(OWNER, "/newslink")
assert OWNER not in bot._pending_rewrite
assert OWNER in bot._pending_link
bot.process_message(OWNER, "это не ссылка")
assert not links, links
assert any("не похоже на ссылку" in s for s in said), said
assert OWNER in bot._pending_link, "ждём ссылку дальше, состояние не сбрасываем"
bot.process_message(OWNER, "https://example.com/a")
assert links == ["https://example.com/a"], links
assert OWNER not in bot._pending_link

# ссылка в аргументе обрабатывается сразу
bot.process_message(OWNER, "/newslink https://example.com/b")
assert links[-1] == "https://example.com/b" and OWNER not in bot._pending_link, links

# Старая кнопка по ссылке ещё работает, /cancel снимает ожидание.
bot.handle_callback({"id": "c12", "from": {"id": OWNER},
                     "message": {"message_id": 7, "chat": {"id": OWNER}},
                     "data": "nm:link"})
assert OWNER in bot._pending_link
bot.process_message(OWNER, "/cancel")
assert OWNER not in bot._pending_link

# ── 12b. разбор страницы по ссылке ────────────────────────────────────────────
PAGE = """<html><head><title>  Женская команда взяла   кубок </title>
<style>.a{color:red}</style></head>
<body><nav>Меню сайта</nav>
<script>var ads = 1;</script>
<h1>Победа</h1><p>Первый абзац про турнир.</p>
<p>Второй абзац &mdash; про состав&nbsp;команды.</p>
<footer>Подвал сайта</footer></body></html>"""


class FakeResponse:
    status_code = 200
    headers = {"content-type": "text/html; charset=utf-8"}
    encoding = "utf-8"
    apparent_encoding = "utf-8"
    text = PAGE

    def iter_content(self, size, decode_unicode=False):
        # страница качается потоком: у бота стоит потолок на объём
        data = self.text.encode("utf-8")
        for i in range(0, len(data), size):
            yield data[i:i + size]

    def close(self):
        pass


bot.requests.get = lambda url, **kw: FakeResponse()
title, body, meta = bot.fetch_page_text("https://example.com/a")
assert title == "Женская команда взяла кубок", repr(title)
assert "Первый абзац про турнир." in body, body
assert "Второй абзац — про состав" in body, body      # мнемоники раскрыты
for junk in ("var ads", "color:red", "Меню сайта", "Подвал сайта", "<p>"):
    assert junk not in body, (junk, body)

# не-HTML (картинка, PDF, видео) читать незачем
FakeResponse.headers = {"content-type": "application/pdf"}
assert bot.fetch_page_text("https://example.com/a.pdf") == ("", "", {})
FakeResponse.headers = {"content-type": "text/html"}

# локальные адреса не читаем вообще: бот живёт в контейнере
for bad in ("http://localhost:8080/x", "http://127.0.0.1/x",
            "http://192.168.1.5/x", "http://10.0.0.1/x", "не ссылка"):
    assert bot.fetch_page_text(bad) == ("", "", {}), bad

# ── 12c. страница без текста, но с заголовком и видео (Reddit) ────────────────
# Именно этот случай владелец прислал живьём: текста нет, зато есть заголовок,
# видео и превью. Пост должен собраться, а не упереться в «пришли текст».
REDDIT_PAGE = """<html><head>
<title>Reddit</title>
<meta property="og:title" content="From the Rainbow6 community on Reddit: why...just why?">
<meta content="Explore this post and more from the Rainbow6 community" property="og:description">
<meta property="og:image" content="https://preview.redd.it/thumb.jpg">
<meta property="og:video:secure_url" content="https://v.redd.it/abc/HLSPlaylist.m3u8">
<meta property="og:video:url" content="https://v.redd.it/abc/DASH_720.mp4">
</head><body>
<div>Log In Sign Up Reddit reCAPTCHA Advertise Help Communities About Careers
Press Blog Terms Content policy Privacy policy Mod policy Reddit, Inc. 2026
Popular posts Best of Reddit Topics Rainbow6 Members Online Join Create post
Sort by Hot New Top Rising Comments Share Save Hide Report Awards Give award
Открыть в приложении Продолжить в браузере Похожие сообщества Показать ещё</div>
</body></html>"""
FakeResponse.text = REDDIT_PAGE
FakeResponse.headers = {"content-type": "text/html; charset=utf-8"}

drafted = []
bot.send_article_draft = lambda chat_id, item, *, selected_source=False: drafted.append(item)
claude_context = []
bot.ask_claude = lambda prompt, search_query=None, extra_context="", max_tokens=2000: (
    claude_context.append(extra_context)
    or "В сообществе Rainbow Six обсуждают спорный момент.")
said.clear()
bot._pending_link.pop(OWNER, None)
REAL_RUN_LINK_NEWS("https://www.reddit.com/r/Rainbow6/s/r2sNXisyG7", OWNER)

assert OWNER not in bot._pending_link, "текст выпрашивать не нужно — данные есть"
assert len(drafted) == 1, drafted
item = drafted[0]
# обёртка Reddit из заголовка убрана
assert item["title"] == "why...just why?", item["title"]
# из двух вариантов видео взят mp4, а не плейлист, который стоял первым
assert item["video"] == "https://v.redd.it/abc/DASH_720.mp4", item
assert item["photo"] == "https://preview.redd.it/thumb.jpg", item
assert item["source_url"] == "https://www.reddit.com/r/Rainbow6/s/r2sNXisyG7", item
assert item["body"], item
# тег игры взят из ЗАГОЛОВКА: в тексте подводки её может не быть
assert "r6" in item["tags"], item["tags"]
# футер даёт источник, ссылку на канал и хештеги
import article  # noqa: E402
footer = article.build_footer(item["source_url"], item["tags"], item["body"])
assert "[Источник]" in footer and article.COMMUNITY_NAME in footer, footer
assert "#news" in footer and "#r6" in footer, footer

# заглушка-описание Reddit в пост не попадает
assert "Explore this post" not in item["body"], item["body"]

# видео-плейлист без mp4 рядом — не берём вообще: Telegram его не отправит
FakeResponse.text = REDDIT_PAGE.replace(
    '<meta property="og:video:url" content="https://v.redd.it/abc/DASH_720.mp4">', "")
_, _, meta2 = bot.fetch_page_text("https://example.com/a")
assert meta2["video"] == "", meta2
assert meta2["image"], meta2      # зато превью остаётся, пост соберётся по нему

# апостроф внутри значения не обрубает мету
FakeResponse.text = ('<html><head><meta property="og:title" '
                     "content=\"Today's R6 final\">"
                     '<meta property="og:image" content="https://i/x.jpg">'
                     "</head><body>мало</body></html>")
_, _, meta4 = bot.fetch_page_text("https://example.com/a")
assert meta4["title"] == "Today's R6 final", meta4

# страница совсем пустая (ни текста, ни медиа): черновика нет, зато бот ждёт
# текст новости — и текст действительно принимает (раньше обещал, но не принимал)
drafted = []
bot.send_draft = lambda chat_id, title, body, photos=(): drafted.append(title)
bot.fetch_page_text = lambda url, limit=8000: ("", "  ", {})
said.clear()
REAL_RUN_LINK_NEWS("https://example.com/closed", OWNER)
assert not drafted, drafted
assert any("ни текста, ни картинки" in s for s in said), said
assert bot._pending_link.get(OWNER) == "https://example.com/closed", bot._pending_link

articles = []
bot.ask_claude = lambda prompt, search_query=None, extra_context="", max_tokens=2000: (
    articles.append(extra_context) or '{"title": "Т", "body": "Текст новости целиком"}')
bot.process_message(OWNER, "Женская команда выиграла кубок, вот подробности")
assert drafted and drafted[0]["source_url"] == "https://example.com/closed", drafted
assert "Женская команда выиграла" in articles[0], articles
assert OWNER not in bot._pending_link

# ── 13. чужие нажатия игнорируются ───────────────────────────────────────────
calls.clear(); searched.clear()
bot.handle_callback({"id": "c13", "from": {"id": 12345},
                     "message": {"message_id": 9, "chat": {"id": 12345}},
                     "data": "run:c:n"})
assert not searched, "кнопки должны работать только у владельца"

# ── 14. мусорные callback'и не роняют бота и не запускают платный поиск ───────
calls.clear(); searched.clear(); rubrics.clear()
for data in ("nm:", "noop", "", "pub:abc", "sync:xx", "run:c:zzz", "run:c",
             "g:cvsat:zz", "gr:zz", "run::n"):
    bot.handle_callback({"id": "x", "from": {"id": OWNER},
                         "message": {"message_id": 9, "chat": {"id": OWNER}},
                         "data": data})
assert not searched and not rubrics, f"битая кнопка не должна искать: {searched}"


# ── ВЫБОР ВЁРСТКИ КНОПКАМИ (19.08.2026, просьба владельца) ──────────────────
# «выбираю CS2 → арты → и выбираю, в какой вёрстке хочу видеть ЭТОТ пост».
# Разовый выбор, закреплённую настройку /gallery он не меняет.

presets_ran = []
bot.run_rubric = lambda games, rubric, chat_id, preset=None: \
    presets_ran.append((tuple(games), rubric, preset))


def press(data):
    calls.clear()
    bot.handle_callback({"id": "p", "from": {"id": OWNER},
                         "message": {"message_id": 7, "chat": {"id": OWNER}},
                         "data": data})
    return calls[-1][1] if calls else None


# у АРТА и КОСПЛЕЯ рубрика не запускает поиск сразу — сначала спрашивает вёрстку
for rubric in ("a", "k"):
    presets_ran.clear()
    shown = press(f"run:c:{rubric}")
    assert not presets_ran, f"поиск не должен стартовать до выбора вёрстки: {rubric}"
    assert "вёрстке" in shown["text"], shown["text"]
    codes = [b["callback_data"] for row in shown["reply_markup"]["inline_keyboard"]
             for b in row]
    assert codes == [f"gp:c:{rubric}:a", f"gp:c:{rubric}:s",
                     f"gp:c:{rubric}:c", f"gp:c:{rubric}:p"], codes

# выбор вёрстки запускает поиск и доносит пресет до run_rubric
for code, expected in (("a", "auto"), ("s", "sources"),
                       ("c", "carousel"), ("p", "separate")):
    presets_ran.clear()
    press(f"gp:c:a:{code}")
    assert presets_ran == [(("cs2",), "a", expected)], (code, presets_ran)

# у НОВОСТЕЙ, женской рубрики и КЛИПОВ вёрстки нет — запускаются сразу
for rubric in ("n", "w", "v"):
    presets_ran.clear()
    press(f"run:c:{rubric}")
    assert presets_ran and presets_ran[0][2] is None, (rubric, presets_ran)

# битые кнопки не запускают платный поиск
for bad in ("gp:c:a:ЖЖ", "gp:c:ЖЖ:s", "gp::a:s", "gp:c:a"):
    presets_ran.clear()
    press(bad)
    assert not presets_ran, f"битая кнопка не должна искать: {bad}"

# текущая закреплённая вёрстка помечена галочкой — видно, что выберется по /gallery
st = bot.load_settings(); st["gallery_preset"] = "sources"; bot.save_settings(st)
shown = press("run:c:a")
labels = [b["text"] for row in shown["reply_markup"]["inline_keyboard"] for b in row]
assert sum("✓" in l for l in labels) == 1, labels
assert "✓" in [l for l in labels if "ИСТОЧНИК" in l.upper()][0], labels
st = bot.load_settings(); st["gallery_preset"] = "auto"; bot.save_settings(st)

# РАЗОВЫЙ выбор не меняет закреплённую настройку
presets_ran.clear()
press("gp:c:a:s")
assert bot.gallery_preset() == "auto", "кнопка не должна менять /gallery"
assert presets_ran[0][2] == "sources", presets_ran

print("ТЕСТ ПРОЙДЕН")
