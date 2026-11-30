"""Тесты памяти о показанном (19.08.2026, жалоба «посты повторяются»).

Источники отдают материалы за 14 дней, поэтому /news два дня подряд приносил
почти одно и то же. Теперь бот помнит, что уже ПРЕДЛАГАЛ, и не повторяется.

Здесь проверяется не только «фильтрует ли», но и то, что память НЕ СЪЕДАЕТ
лишнего: разные материалы одного автора остаются разными, ссылка на само
сообщество не запоминается, а сбой памяти не роняет поиск.

Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_seen.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="seen_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import seen as seen_store  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

# ── 1. нормализация ссылок ──────────────────────────────────────────────────

n = seen_store.normalize

# один и тот же пост под РАЗНЫМИ доменами — это один материал.
# У Telegram бот сам перебирает зеркала (t.me → telegram.me → telegram.dog),
# без склейки один пост считался бы тремя разными и повторялся бы
assert n("https://t.me/csforgirls/123") == n("https://telegram.me/csforgirls/123")
assert n("https://t.me/csforgirls/123") == n("https://telegram.dog/csforgirls/123")
assert n("https://twitter.com/a/status/1") == n("https://x.com/a/status/1")
assert n("https://www.reddit.com/r/cs2/x") == n("https://reddit.com/r/cs2/x")

# метки переходов не делают ссылку новой
assert n("https://x.com/a/status/1?utm_source=tg") == n("https://x.com/a/status/1")
assert n("https://www.tiktok.com/@a/video/7?is_from_webapp=1&sender_device=pc") == \
    n("https://tiktok.com/@a/video/7")
# хвостовая пунктуация и скобка markdown-ссылки
assert n("https://x.com/a/status/1).") == n("https://x.com/a/status/1")
# якорь — место на странице, а не другой материал
assert n("https://a.gg/post#comments") == n("https://a.gg/post")
# слеш в конце ничего не значит
assert n("https://a.gg/post/") == n("https://a.gg/post")

# А ВОТ ЭТО РАЗНЫЕ материалы — склеивать нельзя
assert n("https://x.com/a/status/1") != n("https://x.com/a/status/2")
assert n("https://youtube.com/watch?v=AAA") != n("https://youtube.com/watch?v=BBB")
assert n("https://t.me/ch/1") != n("https://t.me/ch/2")
# ...и разные авторы тоже
assert n("https://x.com/one/status/1") != n("https://x.com/two/status/1")

# мусор не запоминаем
assert n("") == "" and n(None) == "" and n("просто текст") == ""

# ── 2. извлечение ссылок из текста поста ────────────────────────────────────

text = ("Отличный клатч [смотреть](https://x.com/a/status/1) и разбор\n"
        "https://reddit.com/r/cs2/abc, а ещё https://youtube.com/watch?v=Q1 !")
urls = seen_store.extract_urls(text)
assert n("https://x.com/a/status/1") in urls, urls
assert n("https://reddit.com/r/cs2/abc") in urls, urls
assert n("https://youtube.com/watch?v=Q1") in urls, urls
assert len(urls) == 3, urls
# повторы внутри одного текста не дублируются
assert len(seen_store.extract_urls("a https://a.gg/1 b https://a.gg/1")) == 1

# ── 3. запоминание и проверка ───────────────────────────────────────────────

data = seen_store.empty()
assert seen_store.is_seen(data, "https://x.com/a/status/1") is False
seen_store.remember(data, ["https://x.com/a/status/1"])
assert seen_store.is_seen(data, "https://x.com/a/status/1") is True
# та же ссылка в другой форме — тоже «уже видели»
assert seen_store.is_seen(data, "https://twitter.com/a/status/1?utm_source=x") is True
# соседний пост того же автора — нет
assert seen_store.is_seen(data, "https://x.com/a/status/2") is False

# повторное запоминание не плодит записей
before = len(data["urls"])
seen_store.remember(data, ["https://x.com/a/status/1"])
assert len(data["urls"]) == before

# ── 4. чистка старого ───────────────────────────────────────────────────────
# источники смотрят на 14 дней назад, поэтому старое держать незачем

now = datetime(2026, 8, 19, 12, 0)
old_data = {"urls": {
    "https://a.gg/старое": (now - timedelta(days=seen_store.KEEP_DAYS + 5)).isoformat(),
    "https://a.gg/свежее": (now - timedelta(days=3)).isoformat(),
    "https://a.gg/битое": "не время",
}}
seen_store.prune(old_data, now)
assert "https://a.gg/свежее" in old_data["urls"], old_data
assert "https://a.gg/старое" not in old_data["urls"], "старое должно уйти"
assert "https://a.gg/битое" not in old_data["urls"], "битую запись не держим"

# потолок размера файла: остаются самые свежие
big = seen_store.empty()
for i in range(seen_store.KEEP_MAX + 50):
    big["urls"][f"https://a.gg/{i}"] = (now - timedelta(minutes=i)).isoformat()
seen_store.prune(big, now)
assert len(big["urls"]) == seen_store.KEEP_MAX, len(big["urls"])
assert "https://a.gg/0" in big["urls"], "самое свежее должно остаться"

# ── 5. интеграция с ботом: черновик помечает показанное ─────────────────────

bot.forget_seen()
did = bot.add_draft(
    "Клатч недели",
    "Смотри [тут](https://x.com/star/status/99) и обсуждение "
    "https://reddit.com/r/cs2/topic",
    [("http://cdn/pic.jpg", '🎨 арт\n📌 <a href="https://deviantart.com/art/1">DA</a>')],
    format="article", source_url="https://hltv.org/news/1",
    footer="[FPS Girls](https://t.me/fpsgirlschannel)\n\n#clip",
)
assert bot.is_seen("https://x.com/star/status/99"), "ссылка из текста"
assert bot.is_seen("https://reddit.com/r/cs2/topic"), "вторая ссылка из текста"
assert bot.is_seen("https://deviantart.com/art/1"), "ссылка из подписи картинки"
assert bot.is_seen("https://hltv.org/news/1"), "source_url новости"
# ГЛАВНОЕ ИСКЛЮЧЕНИЕ: ссылка на САМО сообщество стоит в футере каждого поста.
# Запомнив её, бот отсеивал бы собственный канал как «уже показанное»
assert not bot.is_seen("https://t.me/fpsgirlschannel"), \
    "ссылку на своё сообщество запоминать нельзя"

# внешние ссылки клипов дайджеста тоже помечаются
bot.add_draft("Клипы", "текст", format="article",
              video_clips=[{"ref": "FID", "external_url": "https://tiktok.com/@a/video/5"}])
assert bot.is_seen("https://www.tiktok.com/@a/video/5")

# ── 6. источники отсеивают показанное ───────────────────────────────────────

bot.forget_seen()
bot.remember_seen(["https://reddit.com/r/cs2/старое"])

REDDIT_ITEMS = [
    {"createdAt": "2026-08-19T10:00:00Z", "title": "Старая новость",
     "url": "https://reddit.com/r/cs2/старое", "body": "текст"},
    {"createdAt": "2026-08-19T10:00:00Z", "title": "Новая новость",
     "url": "https://reddit.com/r/cs2/новое", "body": "текст"},
]
bot.apify_run = lambda actor, payload, **kw: list(REDDIT_ITEMS)
bot.is_recent = lambda *a, **kw: True

out = bot.apify_reddit(["cs2"], 8)
assert "Новая новость" in out, out
assert "Старая новость" not in out, "уже показанное не должно попадать к Claude"

# арты и косплей: та же память, точка входа — build_photos
bot.forget_seen()
bot.remember_seen(["https://deviantart.com/art/показанный"])
arts = [
    {"url": "http://cdn/1.jpg", "title": "раз", "source": "DA",
     "link": "https://deviantart.com/art/показанный"},
    {"url": "http://cdn/2.jpg", "title": "два", "source": "DA",
     "link": "https://deviantart.com/art/новый"},
]
photos = bot.build_photos(arts, "🎨")
assert len(photos) == 1, photos
assert photos[0][0] == "http://cdn/2.jpg", photos

# ── 7. память не роняет поиск, если сломалась ───────────────────────────────
# она удобство, а не критичный путь: сбой не должен стоить владельцу подборки


def _boom(*a, **kw):
    raise RuntimeError("хранилище сломалось")


real_is_seen = seen_store.is_seen
seen_store.is_seen = _boom
try:
    assert bot.is_seen("https://a.gg/1") is False, "при сбое считаем, что не видели"
    out = bot.apify_reddit(["cs2"], 8)
    assert "Новая новость" in out, "поиск обязан работать даже со сломанной памятью"
finally:
    seen_store.is_seen = real_is_seen

# ── 8. /forget очищает память ───────────────────────────────────────────────

bot.remember_seen(["https://a.gg/1", "https://a.gg/2"])
assert bot.is_seen("https://a.gg/1")
was = bot.forget_seen()
assert was >= 2, was
assert not bot.is_seen("https://a.gg/1"), "после /forget повторы снова разрешены"

print("ТЕСТ ПРОЙДЕН")
