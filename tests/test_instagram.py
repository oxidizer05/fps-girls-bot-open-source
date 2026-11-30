"""Тесты Instagram-источников: конфиг аккаунтов по играм и сборка запроса.

Сеть не используется: актор Apify подменён заглушкой.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_instagram.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="ig_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

R6 = "Rainbow Six Siege"
CS2 = "CS2"
VALORANT = "Valorant"
APEX = "Apex Legends"
TARKOV = "Tarkov Arena"

# ── CS2: ресёрч владельца 24.07.2026 (deep-research-report (1).md) ────────────
cs2_news = bot.ig_accounts(CS2, "news", limit=0)
# русскоязычные медиа первыми: они ближе аудитории канала
assert cs2_news[:3] == ["cs2.news.official", "csgonewsoff", "cs2_maincast"], cs2_news
for acc in ("eslcs", "blastpremier", "faceitcs2", "csgo_dev", "starladdercs"):
    assert acc in cs2_news, acc
assert "furia.cs2" in bot.ig_accounts(CS2, "clips")
assert "cs.things" in bot.ig_accounts(CS2, "clips")
assert "natus_vincere_official" in bot.ig_accounts(CS2, "teams", limit=0)
assert "virtuspro" in bot.ig_accounts(CS2, "teams", limit=0)

# теги CS2: голый #cs2 шумный (омонимия), берём чистые
cs2_tags = bot.ig_tags(CS2)
assert cs2_tags == ["counterstrike", "counterstrike2", "cs2clips"], cs2_tags
assert "cs2" not in cs2_tags, "одиночный #cs2 засорён — использовать нельзя"

# ограничение на размер прогона: аккаунтов у CS2 много, актор платный
many = bot.ig_accounts(CS2, "news", "teams", "clips")
assert len(many) == bot.IG_MAX_ACCOUNTS == 8, (len(many), bot.IG_MAX_ACCOUNTS)
# обрезаем с конца, приоритетные остаются
assert many[0] == "cs2.news.official", many
assert bot.ig_accounts(CS2, "news", "teams", "clips", limit=0) != many

# ── конфиг аккаунтов (ресёрч владельца 24.07.2026) ────────────────────────────
news = bot.ig_accounts(R6, "news")
assert "rainbow6game" in news and "r6esports" in news, news
assert bot.ig_accounts(R6, "art") == ["sau_siege"], bot.ig_accounts(R6, "art")
assert "siege.club" in bot.ig_accounts(R6, "clips")
assert "jynxzi" in bot.ig_accounts(R6, "clips")
assert "darkzerogg" in bot.ig_accounts(R6, "teams")

# роли не смешиваются: фан-арт не должен попадать в новости
assert "sau_siege" not in news, news

# несколько ролей сразу, без дублей
both = bot.ig_accounts(R6, "news", "teams")
assert len(both) == len(set(both)) == len(news) + 1, both

# ── Valorant, Apex, Tarkov Arena: ресёрч владельца 24.07.2026 ─────────────────
# Valorant: официальные в новостях, креаторы и репост-хабы в клипах
assert bot.ig_accounts(VALORANT, "news", limit=0) == ["valorant", "valorantesports"]
val_clips = bot.ig_accounts(VALORANT, "clips")
assert val_clips[0] == "valorclips.gg", val_clips     # клип-хаб важнее блогеров
for acc in ("tenzofficial", "officialtarik", "memes.valorant"):
    assert acc in val_clips, acc
# региональные официальные (индонезийский, итальянский) в конфиг не берём
for acc in ("valorantid", "valorantit"):
    assert acc not in bot.ig_accounts(VALORANT, "news", "clips", limit=0), acc

# Apex: экосистема креаторская, официальных всего два
assert bot.ig_accounts(APEX, "news", limit=0) == ["playapex", "playapexesports"]
apex_clips = bot.ig_accounts(APEX, "clips")
assert "iitztimmy" in apex_clips and "nicewigg" in apex_clips, apex_clips
assert "algs" in bot.ig_tags(APEX), bot.ig_tags(APEX)

# Tarkov Arena: Arena-аккаунт первый, общий EFT — вторым источником новостей
tarkov_news = bot.ig_accounts(TARKOV, "news", limit=0)
assert tarkov_news == ["tarkovarena", "escapefromtarkov", "verybadscavr"], tarkov_news
assert "sheefgg" in bot.ig_accounts(TARKOV, "clips")

# мёртвые страницы из ресёрча в конфиг не попали (проверено прогоном 24.07.2026:
# apexmeems молчит с 2022, tarkovmemes — с апреля 2024)
for game, dead in ((APEX, "apexmeems"), (TARKOV, "tarkovmemes")):
    assert dead not in bot.ig_accounts(game, "news", "clips", "art", "teams",
                                       limit=0), dead
tarkov_tags = bot.ig_tags(TARKOV)
assert tarkov_tags == ["tarkovarena", "escapefromtarkov", "tarkov"], tarkov_tags
assert "eft" not in tarkov_tags, "#eft — ещё и Emotional Freedom Technique"

# для игр без ресёрча аккаунтов нет — лишний платный прогон не запускается
for game in ("Fortnite", "Overwatch 2", ""):
    assert bot.ig_accounts(game, "news", "clips", "art", "teams") == [], game
    assert bot.ig_tags(game) == [], game

# ── хэштеги: #r6 намеренно исключён (выдача забита Yamaha R6) ─────────────────
tags = bot.ig_tags(R6)
assert tags == ["rainbowsixsiege", "r6siege", "r6s"], tags
assert "r6" not in tags, "тег #r6 засорён мотоциклом — использовать нельзя"

# ── формат ников: ресёрчи приходят с «@» и ссылками, в конфиге только ник ─────
for game, cfg in bot.GAME_IG.items():
    for role in ("news", "clips", "art", "teams"):
        accounts = cfg.get(role, [])
        assert len(accounts) == len(set(accounts)), (game, role, accounts)
        for acc in accounts:
            assert acc == acc.strip().lower(), (game, role, acc)
            assert not any(c in acc for c in "@/ "), (game, role, acc)
    for tag in cfg.get("tags", []):
        assert not tag.startswith("#"), (game, tag)

# ── сборка запроса к актору ───────────────────────────────────────────────────
captured = {}


def fake_apify(actor, run_input, timeout=120, dataset_limit=30):
    captured["actor"] = actor
    captured["input"] = run_input
    captured["dataset_limit"] = dataset_limit
    return [
        {"ownerUsername": "rainbow6game", "caption": "Новый сезон уже здесь",
         "likesCount": 8900, "url": "https://instagram.com/p/AAA",
         "displayUrl": "https://cdn.ig/pic.jpg",
         "timestamp": bot.datetime.now(bot.timezone.utc).isoformat()},
        {"ownerUsername": "r6esports", "caption": "", "url": "https://instagram.com/p/BBB",
         "timestamp": bot.datetime.now(bot.timezone.utc).isoformat()},   # без текста — мимо
        {"ownerUsername": "old", "caption": "Прошлогоднее", "url": "https://instagram.com/p/CCC",
         "timestamp": "2020-01-01T00:00:00Z"},                            # старое — мимо
        # тот же пост пришёл ещё и со страницы тега — второй раз не показываем
        {"id": "1", "ownerUsername": "rainbow6game", "caption": "Новый сезон уже здесь",
         "likesCount": 8900, "url": "https://instagram.com/p/AAA",
         "inputUrl": "https://www.instagram.com/explore/tags/r6siege/",
         "timestamp": bot.datetime.now(bot.timezone.utc).isoformat()},
        # случайный автор со страницы тега — должен быть помечен
        {"id": "2", "ownerUsername": "randomfan", "caption": "Слух: новый оперативник",
         "likesCount": 12, "url": "https://instagram.com/p/DDD",
         "inputUrl": "https://www.instagram.com/explore/tags/r6siege/",
         "timestamp": bot.datetime.now(bot.timezone.utc).isoformat()},
    ]


bot.apify_run = fake_apify
media = {}
text = bot.apify_instagram_posts(["rainbow6game", "@r6esports"], ["r6siege"],
                                 limit=3, media=media)

assert captured["actor"] == "apify/instagram-scraper"
urls = captured["input"]["directUrls"]
assert urls == ["https://www.instagram.com/rainbow6game/",
                "https://www.instagram.com/r6esports/",          # @ убирается
                "https://www.instagram.com/explore/tags/r6siege/"], urls
assert captured["input"]["onlyPostsNewerThan"] == "14 days"
# читаем весь ответ актора: 3 ссылки × 3 поста. Иначе хвост списка молча
# пропадал бы, хотя за него уже заплачено (поймано 24.07.2026)
assert captured["dataset_limit"] == 9, captured["dataset_limit"]

assert "@rainbow6game" in text and "Новый сезон" in text
assert "https://instagram.com/p/AAA" in text
assert "Прошлогоднее" not in text, "фильтр по дате не сработал"
assert "p/BBB" not in text, "пост без текста не нужен"
# один пост приходит и с профиля, и со страницы тега — в контекст один раз,
# иначе Claude сочтёт его важнее, чем он есть
assert text.count("Новый сезон уже здесь") == 1, text
# пост случайного автора со страницы тега помечен: без пометки слух мог
# уйти в статью как официальная новость
assert "@randomfan [из хэштега" in text, text
assert "@rainbow6game [из хэштега" not in text, "официальный аккаунт помечать нельзя"
# картинка попала в копилку медиа — станет обложкой статьи
assert media["https://instagram.com/p/AAA"]["photo"] == "https://cdn.ig/pic.jpg"

# без аккаунтов и тегов актор не запускается вообще
captured.clear()
assert bot.apify_instagram_posts([], []) == ""
assert not captured, "пустой запрос не должен идти в Apify"

# ── /news берёт и аккаунты, и страницы хэштегов ───────────────────────────────
# теги лежали в конфиге, но в поиск не уходили (нашло ревью 24.07.2026)
captured.clear()
bot._news_context("cs2 инста")
urls = captured["input"]["directUrls"]
tag_urls = [u for u in urls if "/explore/tags/" in u]
assert tag_urls == ["https://www.instagram.com/explore/tags/counterstrike/",
                    "https://www.instagram.com/explore/tags/counterstrike2/",
                    "https://www.instagram.com/explore/tags/cs2clips/"], tag_urls
# аккаунты при этом никуда не делись
assert "https://www.instagram.com/cs2.news.official/" in urls, urls
# и весь ответ забирается целиком
assert captured["dataset_limit"] == len(urls) * 3, captured

print("ТЕСТ ПРОЙДЕН")
