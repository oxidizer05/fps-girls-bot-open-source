"""Тесты источников X.com: запросы по играм и сборка поиска.

Сеть не используется: актор Apify подменён заглушкой.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_x.py
"""
import os
import re
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="x_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

GAMES = ["CS2", "Valorant", "Rainbow Six Siege", "Apex Legends", "Tarkov Arena"]


def handles(query):
    """Аккаунты из запроса: from:Name → name."""
    return {h.lower() for h in re.findall(r"from:(\w+)", query)}


# ── запросы по играм ──────────────────────────────────────────────────────────
for game in GAMES:
    women = bot.GAME_X_NEWS_QUERY[game]
    official = bot.GAME_X_OFFICIAL_QUERY[game]
    for q in (women, official):
        # скобки обязательны: без них X склеивает условия по-своему
        # и запрос выдаёт мусор (грабля из HANDOFF)
        assert q.startswith("(") and q.endswith(")"), (game, q)
        assert "OR" in q, (game, q)
    # аккаунт не должен быть в обоих запросах: оба уходят в один /news,
    # то есть за одни и те же твиты заплатили бы дважды, а Claude увидел
    # бы их по два раза
    both = handles(women) & handles(official)
    assert not both, (game, both)

# официальные аккаунты игр из ресёрча 24.07.2026 на месте
assert "from:CounterStrike" in bot.GAME_X_OFFICIAL_QUERY["CS2"]
assert "from:HLTVorg" in bot.GAME_X_OFFICIAL_QUERY["CS2"]
assert "from:VALORANT" in bot.GAME_X_OFFICIAL_QUERY["Valorant"]
assert "from:Rainbow6Game" in bot.GAME_X_OFFICIAL_QUERY["Rainbow Six Siege"]
assert "from:PlayApex" in bot.GAME_X_OFFICIAL_QUERY["Apex Legends"]
assert "from:bstategames" in bot.GAME_X_OFFICIAL_QUERY["Tarkov Arena"]

# женские запросы не пострадали при добавлении официальных
assert "from:VCTGameChangers" in bot.GAME_X_NEWS_QUERY["Valorant"]
assert "from:athena_cup" in bot.GAME_X_NEWS_QUERY["CS2"]
assert "from:BlitzerGirl" in bot.GAME_X_NEWS_QUERY["Tarkov Arena"]

# ── сборка поиска ─────────────────────────────────────────────────────────────
captured = {}


def fake_apify(actor, run_input, timeout=120, dataset_limit=30):
    captured["actor"] = actor
    captured["input"] = run_input
    captured["dataset_limit"] = dataset_limit
    now = bot.datetime.now(bot.timezone.utc).isoformat()
    items = [{"handle": "PlayApex", "text": f"Официальный пост {i}",
              "favorite_count": 500 - i, "tweet_url": f"https://x.com/p/{i}",
              "created_at": now} for i in range(6)]
    items.append({"handle": "Respawn", "text": "Пост Respawn", "favorite_count": 10,
                  "tweet_url": "https://x.com/p/r", "created_at": now})
    items.append({"handle": "old", "text": "Прошлогоднее", "favorite_count": 999,
                  "tweet_url": "https://x.com/p/old",
                  "created_at": "2020-01-01T00:00:00Z"})
    return items


bot.apify_run = fake_apify
text = bot.apify_x_official("Apex Legends", 10)

assert captured["actor"] == "altimis/scweet"
assert captured["input"]["search_query"] == bot.GAME_X_OFFICIAL_QUERY["Apex Legends"]
# актор требует минимум 100 (проверено схемой), меньше просить нельзя
assert captured["input"]["max_items"] == 100, captured["input"]
# и читаем все 100: раньше бралось 30, и если верх выдачи занимал один
# крупный аккаунт, подборка схлопывалась до трёх твитов
assert captured["dataset_limit"] == 100, captured["dataset_limit"]
assert "Прошлогоднее" not in text, "фильтр по дате не сработал"
# один аккаунт не забивает всю подборку — не больше трёх твитов от него
assert text.count("@PlayApex") == 3, text
assert "@Respawn" in text

# для игры без официального запроса актор не запускается вообще
captured.clear()
assert bot.apify_x_official("Fortnite") == ""
assert not captured, "пустой запрос не должен идти в Apify"
assert bot.apify_x_official("") == ""
assert not captured

# ── один твит не уходит к Claude дважды ───────────────────────────────────────
# запросы пересекаются не только аккаунтами: в женском запросе Tarkov есть
# слово «Tarkov Arena», и твит студии попадает в оба прогона
def links(text):
    return set(re.findall(r"https://x\.com/\S+", text))


seen = set()
first = bot._x_search("(from:PlayApex)", "первый", 10, None, seen)
second = bot._x_search("(from:PlayApex)", "второй", 10, None, seen)
assert first, first
# ни одна ссылка не повторяется между блоками
assert not (links(first) & links(second)), (links(first), links(second))

# без общего множества оба запроса вернут одно и то же — так было раньше
a = bot._x_search("(from:PlayApex)", "без seen", 10)
b = bot._x_search("(from:PlayApex)", "без seen", 10)
assert links(a) == links(b) and links(a), "без seen дедупликации быть не должно"

# ── запрос по Tarkov не подменяет игру ────────────────────────────────────────
# аккаунты студии пишут про весь Escape from Tarkov, команда — про Arena
tarkov = bot.GAME_X_OFFICIAL_QUERY["Tarkov Arena"]
assert "Arena" in tarkov.split(")", 1)[1], tarkov

print("ТЕСТ ПРОЙДЕН")
