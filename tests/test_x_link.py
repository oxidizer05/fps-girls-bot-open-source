"""Тест рубрики «новость по ссылке» для постов X.com.

05.10.2026 ссылка на твит с видео дала черновик #161 с одной картинкой: обычная
страница x.com ботам не отдаёт прямой ссылки на видео. Теперь пост читается через
API FxTwitter. Проверяем:
  - распознавание ссылок x.com / twitter.com / mobile (с «?s=20» и без);
  - выбор версии видео, которая влезет в лимит Telegram по ссылке (20 МБ);
  - сборку текста и медиа для статьи: видео, фото, слишком тяжёлое видео, цитата;
  - отказы API и не-X ссылки: бот читает страницу по-старому.
Сеть не используется: requests.get подменён заглушкой.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_x_link.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="xlink_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402


def url(name):
    return f"https://video.twimg.com/amplify_video/1/vid/avc1/{name}.mp4?tag=29"


# Версии как в настоящем ответе FxTwitter (проверено 05.10.2026): длительность
# 28.4 с; битрейт — бит/с. Самая чёткая весит ~37 МБ и по ссылке не скачается.
VIDEO = {
    "type": "video", "duration": 28.367, "url": url("960x1280"),
    "thumbnail_url": "https://pbs.twimg.com/amplify_video_thumb/1/img/thumb.jpg",
    "formats": [
        {"container": "m3u8", "bitrate": None, "url": "https://video.twimg.com/pl/a.m3u8"},
        {"container": "mp4", "bitrate": 632000, "url": url("320x426")},
        {"container": "mp4", "bitrate": 950000, "url": url("480x640")},
        {"container": "mp4", "bitrate": 2176000, "url": url("720x960")},
        {"container": "mp4", "bitrate": 10368000, "url": url("960x1280")},
    ],
}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload


def fake_get(payload, status=200, calls=None):
    def get(link, **kwargs):
        if calls is not None:
            calls.append(link)
        return FakeResponse(payload, status)
    return get


def tweet(**extra):
    base = {"text": "Стример крутит стул за донаты",
            "author": {"screen_name": "Mimi111Real", "name": "Mimi"},
            "media": {}}
    base.update(extra)
    return {"code": 200, "tweet": base}


real_get = bot.requests.get

# ── распознавание ссылок ──────────────────────────────────────────────────────
for link in ("https://x.com/Mimi111Real/status/2107112634600640882?s=20",
             "https://twitter.com/a_b/status/1",
             "https://mobile.twitter.com/User/status/22",
             "http://www.x.com/User/status/333"):
    assert bot.X_POST_RE.search(link), link
for link in ("https://x.com/Mimi111Real", "https://example.com/a/status/1",
             "https://reddit.com/r/cs2/comments/abc", ""):
    assert not bot.X_POST_RE.search(link), link
print("✓ ссылки X распознаются, чужие — нет")

# ── выбор версии видео ────────────────────────────────────────────────────────
# 28 секунд: 960x1280 это ~37 МБ → берём 720x960 (~8 МБ), самую чёткую из влезающих
assert bot._pick_x_video(VIDEO) == url("720x960"), bot._pick_x_video(VIDEO)
print("✓ длинное видео: берётся самая чёткая версия, которая влезает (720x960)")

short = dict(VIDEO, duration=5.0)  # 5 с × 10.4 Мбит/с ≈ 7 МБ — влезает самая чёткая
assert bot._pick_x_video(short) == url("960x1280")
print("✓ короткое видео: берётся максимальное качество")

huge = dict(VIDEO, duration=600.0)  # даже 320x426 — 47 МБ
assert bot._pick_x_video(huge) == ""
print("✓ слишком длинное видео: ничего не берём вместо ссылки, которую Telegram не примет")

legacy = {"duration": 20.0, "url": url("old")}
assert bot._pick_x_video(legacy) == url("old")
assert bot._pick_x_video({"duration": 120.0, "url": url("old")}) == ""
assert bot._pick_x_video({"formats": [], "url": url("old")}) == ""
print("✓ ответ без списка версий: короткое берём, длинное и без длительности — нет")

# ── пост с видео ──────────────────────────────────────────────────────────────
calls = []
bot.requests.get = fake_get(tweet(media={"videos": [VIDEO]}), calls=calls)
res = bot.fetch_x_post("https://x.com/Mimi111Real/status/2107112634600640882?s=20")
assert res["meta"]["video"] == url("720x960"), res
assert res["meta"]["image"] == "", "кадр-превью не нужен, когда есть видео"
assert "@Mimi111Real" in res["text"] and "Стример" in res["text"]
assert "приложено видео." in res["text"]
assert calls == ["https://api.fxtwitter.com/Mimi111Real/status/2107112634600640882"], calls
print("✓ пост с видео: видео в мете, превью нет, запрос к API по адресу из ссылки")

# ── видео не влезло: оставляем кадр-превью и честно говорим об этом ─────────
bot.requests.get = fake_get(tweet(media={"videos": [huge]}))
res = bot.fetch_x_post("https://x.com/u/status/5")
assert res["meta"]["video"] == "" and res["meta"]["image"] == VIDEO["thumbnail_url"], res
assert "слишком тяжёлое" in res["text"]
print("✓ тяжёлое видео: в посте кадр-превью, Claude предупреждён")

# ── пост с фото ───────────────────────────────────────────────────────────────
bot.requests.get = fake_get(tweet(media={"photos": [{"url": "https://pbs.twimg.com/a.jpg"},
                                                    {"url": "https://pbs.twimg.com/b.jpg"}]}))
res = bot.fetch_x_post("https://x.com/u/status/6")
assert res["meta"] == {"image": "https://pbs.twimg.com/a.jpg", "video": ""}, res
print("✓ пост с фото: обложкой берётся первое фото")

# ── цитата и пост без текста ──────────────────────────────────────────────────
bot.requests.get = fake_get(tweet(quote={"text": "исходный пост",
                                         "author": {"screen_name": "orig"}}))
res = bot.fetch_x_post("https://x.com/u/status/7")
assert "Цитирует @orig: исходный пост" in res["text"], res
bot.requests.get = fake_get(tweet(text="", media={}))
assert bot.fetch_x_post("https://x.com/u/status/8") is None  # ни текста, ни медиа
bot.requests.get = fake_get(tweet(text="", media={"videos": [VIDEO]}))
res = bot.fetch_x_post("https://x.com/u/status/9")
assert res and res["meta"]["video"] and "(без текста)" in res["text"]
print("✓ цитата попадает в текст; пост из одного видео не отбрасывается")

# ── отказы ────────────────────────────────────────────────────────────────────
bot.requests.get = fake_get({}, status=404)
assert bot.fetch_x_post("https://x.com/u/status/10") is None
calls = []
bot.requests.get = fake_get({}, calls=calls)
assert bot.fetch_x_post("https://example.com/news") is None and not calls
print("✓ ошибка API → None; не-X ссылка → запроса к API нет")

# ── run_link_news: путь X и откат на чтение страницы ──────────────────────────
sent, articles, pages = [], [], []
bot.tg_send = lambda chat, text, **kw: sent.append(text)
bot._article_from_text = lambda chat, link, text, meta=None: articles.append((link, text, meta))
bot._article_from_meta = lambda *a, **kw: articles.append(("meta",) + a)
bot.fetch_page_text = lambda link: (pages.append(link), ("T", "x" * 300, {}))[1]

bot.requests.get = fake_get(tweet(media={"videos": [VIDEO]}))
bot.run_link_news("https://x.com/Mimi111Real/status/2107112634600640882", 1)
assert not pages, "для поста X страницу читать не нужно"
assert articles[0][2]["video"] == url("720x960"), articles
print("✓ run_link_news: пост X идёт в статью с видео, страница не читается")

articles.clear()
bot.requests.get = fake_get({}, status=500)  # API упал — откат на старый путь
bot.run_link_news("https://x.com/Mimi111Real/status/2107112634600640882", 1)
assert pages == ["https://x.com/Mimi111Real/status/2107112634600640882"], pages
assert articles, "статья всё равно собирается"
print("✓ API упал: бот читает страницу по-старому, статья не пропадает")

articles.clear(); pages.clear()


def boom(*a, **kw):
    raise RuntimeError("сеть")


bot.requests.get = boom
bot.run_link_news("https://x.com/u/status/11", 1)
assert pages and articles
print("✓ исключение сети не роняет бота: откат на старый путь")

bot.requests.get = real_get
print("\nТЕСТ ПРОЙДЕН")
