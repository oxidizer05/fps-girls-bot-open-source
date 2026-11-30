"""Тесты параллельного опроса источников.

18.08.2026 источники опрашивались по очереди и /news тянулась больше пяти
минут (замер: Reddit 2:30 + X 51 с + IG 1:10 + TikTok + YouTube). Теперь они
идут одновременно. Здесь проверяется, что от этого НИЧЕГО НЕ СЛОМАЛОСЬ:
порядок блоков сохранён (от него зависит, что увидит Claude), падение одного
источника не роняет остальные, медиа не теряются и не путаются.

Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_parallel.py
"""
from datetime import datetime, timedelta, timezone
import os
import sys
import threading
import time

os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

# Даты в тестовых постах — относительно «сейчас»: бот берёт посты не старше
# 14 дней, и зашитые даты августа 2026 через две недели делали тест красным.
def _ago(hours=0, days=1, ms=False):
    t = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%S") + (".000Z" if ms else "Z")


# ── 1. задачи выполняются ОДНОВРЕМЕННО, а не по очереди ─────────────────────

def _slow(value, delay=0.4):
    def fn():
        time.sleep(delay)
        return value
    return fn


started = time.time()
res = bot.run_parallel([("a", _slow("A")), ("b", _slow("B")), ("c", _slow("C")),
                        ("d", _slow("D")), ("e", _slow("E"))])
spent = time.time() - started
assert res == ["A", "B", "C", "D", "E"], res
# по очереди было бы ~2 секунды; с запасом на медленную машину
assert spent < 1.2, f"похоже, источники идут по очереди: {spent:.2f} с"

# ── 2. порядок результатов — по задачам, а не по времени ответа ─────────────
# быстрый источник не должен «перепрыгнуть» медленный: от порядка блоков
# зависит, что и в каком виде увидит Claude

res = bot.run_parallel([("медленный", _slow("ПЕРВЫЙ", 0.5)),
                        ("быстрый", _slow("ВТОРОЙ", 0.01))])
assert res == ["ПЕРВЫЙ", "ВТОРОЙ"], res

# ── 3. падение одного источника не роняет остальные ─────────────────────────


def _boom():
    raise RuntimeError("актор упал")


res = bot.run_parallel([("живой", lambda: "есть"), ("битый", _boom),
                        ("второй живой", lambda: "тоже есть")])
assert res == ["есть", None, "тоже есть"], res

# пустой список задач не падает
assert bot.run_parallel([]) == []

# ── 4. сборка контекста: пустые источники не оставляют дыр ──────────────────

ctx = bot.gather_context([
    ("есть", lambda: bot.source_block("ПЕРВЫЙ", "данные один")),
    ("пусто", lambda: bot.source_block("ВТОРОЙ", "")),
    ("битый", _boom),
    ("есть2", lambda: bot.source_block("ТРЕТИЙ", "данные три")),
])
assert "=== ПЕРВЫЙ ===" in ctx and "=== ТРЕТИЙ ===" in ctx
assert "ВТОРОЙ" not in ctx, ctx
assert ctx.index("ПЕРВЫЙ") < ctx.index("ТРЕТИЙ"), "порядок блоков нарушен"

# ── 5. слияние копилок медиа ────────────────────────────────────────────────

target = {}
bot.merge_media(target, [
    {"http://post/1": {"photo": "p1"}},
    {"http://post/2": {"video": "v2"}},
    {"http://post/1": {"video": "v1"}},          # тот же пост из другого источника
])
assert target["http://post/1"] == {"photo": "p1", "video": "v1"}, target
assert target["http://post/2"] == {"video": "v2"}, target

# первый нашедший главный: повторное значение не затирает
bot.merge_media(target, [{"http://post/1": {"photo": "ДРУГОЕ"}}])
assert target["http://post/1"]["photo"] == "p1", target

bot.merge_media(None, [{"http://post/3": {"photo": "p3"}}])   # без копилки не падает

# ── 6. _news_context: блоки в нужном порядке, медиа собраны ─────────────────

calls = []
lock = threading.Lock()


def _note(name):
    with lock:
        calls.append(name)


bot.apify_telegram = lambda ch, n, media=None: (
    _note("tg"), time.sleep(0.3),
    bot._remember_media(media, "http://tg/1", photo="tgpic"), "телеграм-данные")[-1]
bot.apify_reddit = lambda subs, n, media=None: (
    _note("reddit"), time.sleep(0.3),
    bot._remember_media(media, "http://rd/1", photo="rdpic"), "реддит-данные")[-1]
bot.apify_instagram_posts = lambda accs, tags=None, limit=3, media=None: (
    _note("ig"), time.sleep(0.3), "инста-данные")[-1]
bot.apify_threads = lambda game, n, media=None: (
    _note("threads"), time.sleep(0.3), "threads-данные")[-1]

x_order = []


def _x_women(n, game="", media=None, seen=None):
    _note("x_women")
    x_order.append("women")
    seen.add("общий-твит")
    time.sleep(0.3)
    bot._remember_media(media, "http://x/1", photo="xpic")
    return "женский-икс"


def _x_official(game, n, media=None, seen=None):
    _note("x_official")
    x_order.append("official")
    # ГЛАВНОЕ: официальный запрос обязан видеть, что уже нашёл женский,
    # иначе один твит уйдёт к Claude дважды
    assert "общий-твит" in (seen or set()), "seen не общий у двух запросов X"
    return "официальный-икс"


bot.apify_x_women = _x_women
bot.apify_x_official = _x_official
bot.ig_accounts = lambda game, *roles, **kw: ["someaccount"]
bot.ig_tags = lambda game: ["sometag"]

media = {}
started = time.time()
ctx, game = bot._news_context("cs2", media=media)
spent = time.time() - started

# блоки идут в задуманном порядке
order = [ctx.index(t) for t in ("=== TELEGRAM ===", "=== REDDIT ===",
                                "=== X.COM (женский киберспорт) ===",
                                "=== X.COM (официальные и медиа) ===",
                                "=== INSTAGRAM", "=== THREADS ===")]
assert order == sorted(order), (order, ctx[:400])
assert game == "CS2", game

# два запроса X идут ВНУТРИ одной задачи и строго по очереди
assert x_order == ["women", "official"], x_order

# источники шли одновременно: по очереди было бы ~1.5 с
assert spent < 1.0, f"источники всё ещё по очереди: {spent:.2f} с"
assert set(calls) >= {"tg", "reddit", "x_women", "ig", "threads"}, calls

# медиа из разных источников собраны в общую копилку
assert media["http://tg/1"]["photo"] == "tgpic", media
assert media["http://rd/1"]["photo"] == "rdpic", media
assert media["http://x/1"]["photo"] == "xpic", media

# ── 7. женская рубрика: официальный запрос X не выполняется ─────────────────

x_order.clear()
ctx_w, _ = bot._news_context("cs2", media={}, women_only=True)
assert x_order == ["women"], x_order
assert "официальные и медиа" not in ctx_w, ctx_w
assert "INSTAGRAM" not in ctx_w and "THREADS" not in ctx_w, ctx_w


# ── 8. handle_art / handle_cosplay опрашивают источники одновременно ────────
# 18.08.2026 эти два обработчика чинились ВРУЧНУЮ (без run_parallel) следом
# за _news_context — тот же баг, тот же симптом «долго ищет». Проверяем и их.

def _slow_list(items, delay=0.3):
    def fn(*a, **kw):
        time.sleep(delay)
        return list(items)
    return fn


bot.apify_deviantart = _slow_list([{"url": "http://da/1", "title": "1", "source": "DA"}])
bot.apify_pinterest = _slow_list([{"url": "http://pin/1", "title": "2", "source": "Pin"}])
bot.apify_artstation = _slow_list([{"url": "http://as/1", "title": "3", "source": "AS"}])


def _slow_apify_run(actor, payload, **kw):
    time.sleep(0.3)
    if actor == "trudax/reddit-scraper-lite":
        return [{"createdAt": _ago(), "title": "art",
                 "communityName": "csgo",
                 "html": "https://i.redd.it/pic.jpg"}]
    if actor == "apify/instagram-scraper":
        return [{"timestamp": _ago(), "displayUrl": "http://ig/1.jpg",
                 "ownerUsername": "someone", "url": "http://ig/post/1"}]
    return []


bot.apify_run = _slow_apify_run
bot.ig_accounts = lambda game, *roles, **kw: ["someaccount"]
bot.ask_claude = lambda *a, **kw: "готовый текст"

started = time.time()
photos, summary = bot.handle_art("cs2")
spent = time.time() - started
assert photos, "handle_art не нашёл картинок"
assert spent < 1.0, f"handle_art всё ещё опрашивает источники по очереди: {spent:.2f} с"

bot.apify_tiktok = _slow_list([{
    "createTimeISO": _ago(),
    "videoMeta": {"coverUrl": "http://tt/cover.jpg"},
    "authorMeta": {"nickName": "someone"},
    "webVideoUrl": "http://tt/video/1",
    "text": "cosplay",
}])

started = time.time()
photos, summary = bot.handle_cosplay("cs2")
spent = time.time() - started
assert photos, "handle_cosplay не нашёл картинок"
assert spent < 1.0, f"handle_cosplay всё ещё опрашивает источники по очереди: {spent:.2f} с"

print("ТЕСТ ПРОЙДЕН")
