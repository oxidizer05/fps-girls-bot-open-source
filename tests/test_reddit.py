"""Тесты Reddit-источников: карты сабреддитов и сборка запроса к актору.

Сеть не используется: актор Apify подменён заглушкой.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_reddit.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="reddit_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

GAMES = ["CS2", "Valorant", "Rainbow Six Siege", "Apex Legends", "Tarkov Arena"]

# ── карты сабреддитов ─────────────────────────────────────────────────────────
for game in GAMES:
    news = bot.GAME_NEWS_SUBREDDITS[game]
    assert news, game
    assert len(news) == len(set(news)), (game, news)
    for sub in news:
        # в конфиге чистое имя: «r/» и пробелы ломают ссылку на сабреддит
        assert not sub.startswith("r/") and " " not in sub, (game, sub)
    # /art ходит по своим сабреддитам — там фан-арт, а не киберспорт
    assert bot.GAME_SUBREDDITS[game], game

# флагман и киберспортивный хаб — по ресёрчу владельца 24.07.2026
assert bot.GAME_NEWS_SUBREDDITS["CS2"][0] == "GlobalOffensive"
assert "cs2" in bot.GAME_NEWS_SUBREDDITS["CS2"]
assert "VALORANT" in bot.GAME_NEWS_SUBREDDITS["Valorant"]
assert "ValorantCompetitive" in bot.GAME_NEWS_SUBREDDITS["Valorant"]
assert "R6ProLeague" in bot.GAME_NEWS_SUBREDDITS["Rainbow Six Siege"]
# TarkovArena в ресёрче не значился, но прогоном 24.07.2026 подтверждён живым
assert "TarkovArena" in bot.GAME_NEWS_SUBREDDITS["Tarkov Arena"]

# мёртвые сабреддиты не тратят слот в платном прогоне: ApexWomen молчит
# с сентября 2023 (проверено прогоном 24.07.2026), ArenaTarkov — с мая 2026
for game, dead in (("Apex Legends", "ApexWomen"), ("Tarkov Arena", "ArenaTarkov")):
    assert dead not in bot.GAME_NEWS_SUBREDDITS[game], (game, dead)
    assert dead not in bot.GAME_SUBREDDITS[game], (game, dead)

# сабреддиты-помойки из ресёрча в новости не берём: это LFG, гайды и торговля
for junk in ("LearnCSGO", "RecruitCS", "GlobalOffensiveTrade", "SiegeAcademy",
             "R6STeams", "R6SiegeFashionAdvice", "EFT_LFG", "apexuniversity",
             "ApexLFG", "AgentAcademy", "Valorant_LFG", "ValorantTechSupport"):
    for game in GAMES:
        assert junk not in bot.GAME_NEWS_SUBREDDITS[game], (game, junk)

# ── сборка запроса ────────────────────────────────────────────────────────────
captured = {}


def fake_apify(actor, run_input, timeout=120, dataset_limit=30):
    captured["actor"] = actor
    captured["input"] = run_input
    captured["timeout"] = timeout
    captured["dataset_limit"] = dataset_limit
    now = bot.datetime.now(bot.timezone.utc).isoformat()
    # актор отдаёт посты пачками по сабреддитам: сначала первый, потом второй…
    return [{"title": f"Пост {i}", "url": f"https://reddit.com/p/{i}",
             "upVotes": 10 + i, "createdAt": now} for i in range(9)]


bot.apify_run = fake_apify
text = bot.apify_reddit(["GlobalOffensive", "cs2", "counterstrike"], 8)

assert captured["actor"] == "trudax/reddit-scraper-lite"
urls = [u["url"] for u in captured["input"]["startUrls"]]
assert urls == ["https://www.reddit.com/r/GlobalOffensive/new/",
                "https://www.reddit.com/r/cs2/new/",
                "https://www.reddit.com/r/counterstrike/new/"], urls
# maxPostCount — на КАЖДЫЙ сабреддит, maxItems — на весь прогон.
# Раньше оба равнялись limit, и последние сабреддиты не попадали в новости
assert captured["input"]["maxPostCount"] == 3, captured["input"]
assert captured["input"]["maxItems"] == 9, captured["input"]
assert captured["dataset_limit"] == 9, captured["dataset_limit"]
# без skipCommunity актор кладёт в датасет описания сообществ, они занимают
# места в maxItems и посты последних сабреддитов снова обрезаются
assert captured["input"]["skipCommunity"] is True, captured["input"]
# и весь ответ доходит до текста, а не первые limit штук
assert text.count("### Пост") == 9, text.count("### Пост")

# постов на сабреддит не меньше трёх, даже если сабреддитов много
captured.clear()
bot.apify_reddit(["a", "b", "c", "d", "e", "f"], 8)
assert captured["input"]["maxPostCount"] == 3, captured["input"]
assert captured["input"]["maxItems"] == 18, captured["input"]
# длинный прогон ждём дольше: Reddit отдаёт 403 и актор перебирает ретраи
assert captured["timeout"] == 450, captured["timeout"]

# пустой список — актор не запускается вообще
captured.clear()
assert bot.apify_reddit([], 8) == ""
assert not captured, "пустой запрос не должен идти в Apify"

# ── skipCommunity во ВСЕХ обращениях к актору ─────────────────────────────────
# запрос к Reddit продублирован руками в /art, и там флаг забыть так же легко:
# без него описания сообществ съедают maxItems и посты обрезаются
source = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "fps_girls_bot.py"), encoding="utf-8").read()
calls = source.split('"trudax/reddit-scraper-lite"')[1:]
assert len(calls) >= 2, "ожидались как минимум вызовы из новостей и /art"
for i, call in enumerate(calls):
    body = call.split("timeout=")[0]
    assert "skipCommunity" in body, f"вызов #{i + 1} без skipCommunity"

print("ТЕСТ ПРОЙДЕН")
