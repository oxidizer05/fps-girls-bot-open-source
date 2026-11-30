"""Тесты прицельности косплея по играм (19.08.2026).

Владелец сделал подборку косплея по R6 и не получил НИ ОДНОЙ картинки по игре —
пришёл случайный косплей. Разбор живыми прогонами показал три промаха:
  • X на «(Rainbow Six Siege) cosplay» вернул 100 твитов и НОЛЬ про R6:
    скобки без OR не привязывают слова, а sort=Top отдаёт самый популярный
    косплей мира;
  • Reddit искал `game_name.split()[0] + cosplay` = «Rainbow cosplay», то есть
    РАДУЖНЫЙ косплей;
  • Pinterest отдавал вперемешку, причём у половины пинов вообще нет названия —
    проверить принадлежность к игре нечем.

Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_cosplay.py
"""
from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="cosplay_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

# Даты в тестовых постах — относительно «сейчас»: бот берёт посты не старше
# 14 дней, и зашитые даты августа 2026 через две недели делали тест красным.
def _ago(hours=0, days=1, ms=False):
    t = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%S") + (".000Z" if ms else "Z")


# ── 1. узнаём игру по тексту ────────────────────────────────────────────────

R6 = "Rainbow Six Siege"
assert bot.mentions_game("My Sledge cosplay from Rainbow Six Siege", R6)
assert bot.mentions_game("Ela bop #r6siege #rainbowsixsiege", R6)
assert bot.mentions_game("Bandit from RainbowSix", R6)
assert bot.mentions_game("코믹월드 글라즈 레인보우 식스 시즈", R6)      # корейский
# ГЛАВНОЕ: общий косплей мимо игры не проходит
assert not bot.mentions_game("3年ぶりの雷電⚡️ Cosplay 原神 雷電将軍", R6)
assert not bot.mentions_game("Cosplay vs. Character", R6)
assert not bot.mentions_game("An animated led rainbow sword I made", R6), \
    "«rainbow» без «six» — это радуга, а не игра"

# голого «r6» в словарe нет намеренно: это ещё и мотоцикл Yamaha R6
assert not bot.mentions_game("Yamaha R6 build", R6)

assert bot.mentions_game("Ela cosplay CS:GO crossover", "CS2")
assert bot.mentions_game("csgo cat pp", "CS2")
assert not bot.mentions_game("Denji and Pochita", "CS2"), "это Chainsaw Man"
assert bot.mentions_game("Jett cosplay #valorant", "Valorant")
assert not bot.mentions_game("Random cosplay photo", "Valorant")
# общий поиск (игра не выбрана) ничего не отсеивает
assert bot.mentions_game("что угодно", "")
assert bot.mentions_game("что угодно", "CS2 OR Valorant OR Rainbow Six")

# ── 2. конфиг запросов по играм ─────────────────────────────────────────────

for game in ("CS2", "Valorant", R6, "Apex Legends", "Tarkov Arena"):
    conf = bot.GAME_COSPLAY[game]
    assert conf["x"].startswith("("), (game, conf["x"])
    # у конкретной игры в X-запросе ОБЯЗАН быть OR-список: без него скобки
    # не привязывают слова к игре (проверено живьём — 0 попаданий из 100)
    assert " OR " in conf["x"], (game, conf["x"])
    assert conf["x"].rstrip().endswith("cosplay"), (game, conf["x"])
    assert conf["subreddits"], game
    assert conf["tiktok"] and conf["ig"], game
    # теги пишем без решётки и без пробелов — так их ждут акторы
    for tag in conf["tiktok"] + conf["ig"]:
        assert tag == tag.lower() and " " not in tag and not tag.startswith("#"), tag
    # у каждой игры с конфигом должны быть и слова для проверки
    assert bot.GAME_MATCH_WORDS.get(game), game

# у R6 сабреддит — САМ игровой, а не общий r/cosplay: там ищем слово cosplay
assert bot.GAME_COSPLAY[R6]["subreddits"] == ["Rainbow6"]
# в конфиге R6 не должно остаться «первого слова» — из-за него был радужный поиск
assert "rainbowcosplay" not in bot.GAME_COSPLAY[R6]["ig"]

assert bot.cosplay_conf(R6, "pinterest") == "Rainbow Six Siege cosplay"
assert bot.cosplay_conf("несуществующая игра", "x") is None
assert bot.cosplay_conf("несуществующая игра", "x", "запасной") == "запасной"

# ── 3. источники отсеивают чужой косплей ────────────────────────────────────

X_ITEMS = [
    {"created_at": _ago(), "handle": "r6fan",
     "text": "My Sledge cosplay from Rainbow Six Siege",
     "tweet_url": "https://x.com/r6fan/status/1",
     "tweet": {"media": [{"type": "photo", "media_url": "http://img/r6.jpg"}]}},
    {"created_at": _ago(), "handle": "jp",
     "text": "3年ぶりの雷電⚡️ Cosplay 原神 雷電将軍",
     "tweet_url": "https://x.com/jp/status/2",
     "tweet": {"media": [{"type": "photo", "media_url": "http://img/jp.jpg"}]}},
]
PIN_ITEMS = [
    {"url": "http://img/pin1.jpg", "title": "Cosplay Ela Rainbow Six Siege",
     "source": "Pinterest / @a", "link": "https://pin/1"},
    # пин без названия: проверить принадлежность нечем — не берём
    {"url": "http://img/pin2.jpg", "title": "", "source": "Pinterest / @b",
     "link": "https://pin/2"},
]
TT_ITEMS = [
    {"createTimeISO": _ago(), "text": "Ela bop",
     "hashtags": [{"name": "rainbowsixsiege"}, {"name": "r6siege"}],
     "videoMeta": {"coverUrl": "http://img/tt1.jpg"},
     "authorMeta": {"nickName": "a"}, "webVideoUrl": "https://tt/1"},
    {"createTimeISO": _ago(), "text": "random cosplay",
     "hashtags": [{"name": "cosplay"}],
     "videoMeta": {"coverUrl": "http://img/tt2.jpg"},
     "authorMeta": {"nickName": "b"}, "webVideoUrl": "https://tt/2"},
]
IG_ITEMS = [
    {"timestamp": _ago(), "displayUrl": "http://img/ig1.jpg",
     "caption": "Valkyrie | Rainbow Six Siege", "ownerUsername": "a",
     "url": "https://ig/1"},
    {"timestamp": _ago(), "displayUrl": "http://img/ig2.jpg",
     "caption": "just a cosplay", "ownerUsername": "b", "url": "https://ig/2"},
]

captured = {}
x_queries = []      # у косплея запросов к X теперь ДВА: точный и тег сообщества


def fake_apify_run(actor, payload, **kw):
    captured[actor] = payload
    if actor == "altimis/scweet":
        x_queries.append(payload.get("search_query"))
    if actor == "altimis/scweet":
        return list(X_ITEMS)
    if actor == "apify/instagram-scraper":
        return list(IG_ITEMS)
    if actor == "trudax/reddit-scraper-lite":
        return []
    return []


bot.apify_run = fake_apify_run
bot.apify_pinterest = lambda q, n: list(PIN_ITEMS)
bot.apify_tiktok = lambda tags, n, profiles=None, download_videos=False: list(TT_ITEMS)
bot.ask_claude = lambda *a, **kw: "текст подборки"
bot.is_seen = lambda url: False

photos, summary = bot.handle_cosplay("r6")
caps = " || ".join(cap for _, cap in photos)

# по игре — прошли
assert "Sledge cosplay" in caps, caps
assert "Ela Rainbow Six Siege" in caps, caps
assert "Ela bop" in caps, caps
assert "Valkyrie" in caps, caps
# чужой косплей — отсеян
assert "雷電" not in caps, "японский общий косплей не должен пройти"
assert "just a cosplay" not in caps, "IG без упоминания игры не должен пройти"
assert "random cosplay" not in caps, "TikTok без тегов игры не должен пройти"
assert "http://img/pin2.jpg" not in [u for u, _ in photos], \
    "пин без названия проверить нечем — не берём"

# запросы ушли ПРИЦЕЛЬНЫЕ
assert any("Rainbow Six" in q and " OR " in q for q in x_queries), x_queries
assert "(Rainbow Six Siege) cosplay" not in x_queries, \
    "старый запрос давал общий косплей"
# и добор косплея из тега сообщества (подсказка владельца)
assert "#R6Community" in x_queries, x_queries

# Reddit ищет ВНУТРИ сабреддита игры, а не «Rainbow cosplay» в r/cosplay
reddit_urls = [u["url"] for u in captured["trudax/reddit-scraper-lite"]["startUrls"]]
assert any("/r/Rainbow6/" in u and "q=cosplay" in u for u in reddit_urls), reddit_urls
assert not any("q=Rainbow+cosplay" in u for u in reddit_urls), \
    "«Rainbow cosplay» — это радужный косплей, так искать нельзя"

# Instagram берёт теги из конфига, а не «первое слово + cosplay»
ig_urls = captured["apify/instagram-scraper"]["directUrls"]
assert any("rainbowsixcosplay" in u for u in ig_urls), ig_urls
assert not any("rainbowcosplay/" in u for u in ig_urls), "#rainbowcosplay — косплей радуги"

# ── 4. арт тоже не тащит чужие работы ───────────────────────────────────────
# живой прогон по CS2 принёс «Denji and Pochita» (Chainsaw Man)

bot.apify_deviantart = lambda q, n: [
    {"url": "http://a/1.jpg", "title": "LITTLE KEV FROM CS2", "source": "DeviantArt",
     "link": "https://da/1"},
    {"url": "http://a/2.jpg", "title": "Denji and Pochita", "source": "ArtStation",
     "link": "https://as/2"},
]
bot.apify_pinterest = lambda q, n: []
bot.apify_artstation = lambda q, n: []
bot.ig_accounts = lambda game, *roles, **kw: []

art_photos, _ = bot.handle_art("cs2")
art_caps = " || ".join(cap for _, cap in art_photos)
assert "LITTLE KEV FROM CS2" in art_caps, art_caps
assert "Denji" not in art_caps, "чужая работа не должна попадать в подборку по игре"

# а работы из сабреддита игры не отсеиваем: там мы искали ВНУТРИ него,
# и в названии поста игра может не упоминаться вовсе
bot.apify_deviantart = lambda q, n: [
    {"url": "http://a/3.jpg", "title": "First cosplay ever, Caviera",
     "source": "r/Rainbow6", "link": "https://reddit/3"},
]
kept, _ = bot.handle_art("r6")
assert any("Caviera" in cap for _, cap in kept), "пост из сабреддита игры терять нельзя"


# ── 5. ТЕГ СООБЩЕСТВА В X (подсказка владельца 19.08.2026) ──────────────────
# «#R6Community зачастую срабатывает правильно, и уже среди этих постов ищи
# косплеи, и с артами также». Проверено живым прогоном: тег ОТДЕЛЬНО дал
# 61 твит с картинками, 11 из 14 просмотренных точно по игре. А вот
# «#R6Community cosplay» провалился — снова общий японский косплей: актор
# плохо склеивает хэштег со словом через И. Поэтому ищем по тегу, а
# разделяем арт и косплей У СЕБЯ.

assert bot.GAME_X_COMMUNITY[R6] == "#R6Community"
# без слова «r6community» фильтр отверг бы посты вида «🌧️ #R6community #Ela»,
# где другого упоминания игры просто нет
assert bot.mentions_game("Clouds are rolling waves. #R6community #Ela", R6)

assert bot.looks_like_cosplay("My Sledge cosplay") is True
assert bot.looks_like_cosplay("コスプレ") is True
assert bot.looks_like_cosplay("#R6community #Ela") is False

# ВАЖНО: у 51 из 61 поста в тексте нет ни «art», ни «cosplay» — художник
# просто кидает картинку с тегом персонажа. Поэтому «арт» = «не косплей»,
# иначе потеряли бы почти всю выдачу
COMMUNITY_ITEMS = [
    {"text": "🌧️Clouds are rolling waves. #R6community #Ela", "handle": "artist",
     "tweet_url": "https://x.com/artist/status/1",
     "tweet": {"media": [{"type": "photo", "media_url": "http://img/art1.jpg"}]}},
    {"text": "Who's ready for Y11S3? I know my cosplay and I are 👀 #R6Community",
     "handle": "coser", "tweet_url": "https://x.com/coser/status/2",
     "tweet": {"media": [{"type": "photo", "media_url": "http://img/cos1.jpg"}]}},
    {"text": "Random genshin cosplay #cosplay", "handle": "jp",
     "tweet_url": "https://x.com/jp/status/3",
     "tweet": {"media": [{"type": "photo", "media_url": "http://img/jp.jpg"}]}},
]
bot.apify_run = lambda actor, payload, **kw: (
    list(COMMUNITY_ITEMS) if actor == "altimis/scweet" else [])

art_posts = bot.x_image_posts("#R6Community", R6, limit=4, kind="art")
assert [w["link"] for w in art_posts] == ["https://x.com/artist/status/1"], art_posts
assert art_posts[0]["source"] == "X / @artist", art_posts

cos_posts = bot.x_image_posts("#R6Community", R6, limit=4, kind="cosplay")
assert [w["link"] for w in cos_posts] == ["https://x.com/coser/status/2"], cos_posts
# чужой косплей не проходит ни в ту, ни в другую рубрику
assert all("jp" not in w["link"] for w in art_posts + cos_posts)

# у АРТА появился источник X, и он идёт ПЕРВЫМ: порядок задач = порядок работ,
# а этот тег владелец назвал самым точным по игре
labels = []
real_parallel = bot.run_parallel
bot.run_parallel = lambda tasks, workers=6: (
    labels.extend(l for l, _ in tasks) or [])
bot.ask_claude = lambda *a, **kw: ""
bot.handle_art("r6")
assert labels[0] == "X art", labels
# у игр без тега сообщества ничего не изменилось
labels.clear()
bot.handle_art("cs2")
assert "X art" not in labels, labels
bot.run_parallel = real_parallel

print("ТЕСТ ПРОЙДЕН")
