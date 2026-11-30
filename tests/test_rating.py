"""Тест еженедельного поста «Рейтинг FPS Girls: итоги недели».

16.10.2026 владелец попросил делать, как соседнее CS-сообщество: картинка с
таблицей рейтинга, кто вырос за неделю, ссылка на наш сайт — раз в неделю,
в субботу вечером. Бот присылает черновик в субботу днём. Проверяем:
  - итоги недели: прирост Elo по playerId (смена ника не ломает), рубежи
    2000/2500/3000, новые в рейтинге, без истории — без динамики;
  - текст: героиня недели, переход по месту, склонения, ссылка на сайт, теги;
  - картинка: PNG 1280×720, не падает на длинных никах и без истории;
  - данные: снимок недельной давности из истории GitHub, при сбое API —
    свой прошлый снимок;
  - прогон: черновик-статья с картинкой, подсказка про «Отложить»,
    ошибка сайта, замок;
  - расписание: только суббота, после заданного времени, раз в день, выключатель;
  - команда /rating.
Сеть и Telegram подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_rating.py
"""
import io
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="rating_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image  # noqa: E402

import fps_girls_bot as bot  # noqa: E402
import rating  # noqa: E402

OWNER = bot.OWNER_CHAT_ID
MSK = timezone(timedelta(hours=3))


def p(pid, nick, elo, rank, country="ru", level=10):
    return {"playerId": pid, "nickname": nick, "elo": elo, "rank": rank,
            "country": country, "level": level}


OLD = [p("a", "sosyaoai", 2915, 1, "vn"), p("b", "-sou1", 2918, 2), p("c", "Nem1za", 2740, 5),
       p("d", "lonny_old_nick", 1862, 78, "ru", 9), p("e", "akaya", 2484, 13, "ee"),
       p("f", "h8z", 2224, 30)]
NOW = [p("a", "sosyaoai", 2938, 1, "vn"), p("b", "-sou1", 2918, 2), p("c", "Nem1za", 2877, 3),
       p("e", "akaya", 2608, 11, "ee"), p("f", "h8z", 2065, 40),
       p("d", "lonny_", 2166, 48, "ru", 10), p("g", "newgirl", 1500, 90, "kz", 6)]

# ── итоги недели ─────────────────────────────────────────────────────────────
st = rating.weekly_stats(NOW, OLD)
assert [r["nickname"] for r in st["gainers"]] == ["lonny_", "Nem1za", "akaya", "sosyaoai"], st["gainers"]
hero = st["gainers"][0]
assert hero["delta"] == 304 and hero["prev_rank"] == 78, hero
assert [(r["nickname"], m) for r, m in st["milestones"]] == [("akaya", 2500), ("lonny_", 2000)], st["milestones"]
assert [r["nickname"] for r in st["new"]] == ["newgirl"]
assert st["countries"] == 4 and st["has_history"]
st0 = rating.weekly_stats(NOW, None)
assert not st0["gainers"] and not st0["new"] and not st0["milestones"] and not st0["has_history"]
print("✓ итоги: прирост по playerId (ник сменился — связь не рвётся), рубежи, новые; без истории — пусто")

# ── текст ────────────────────────────────────────────────────────────────────
title, text = rating.post_text(st)
assert title == "Рейтинг FPS Girls: итоги недели"
assert text.startswith("🎯 Героиня недели — <b>lonny_</b>: +304 Elo за неделю, теперь 2166, "
                       "с 78-го на 48-е место в рейтинге! 🔥"), text
assert "в мире" not in text, "рейтинг не «мировой» (владелец, 26.10)"
assert 'href="https://fpsgirls.com/interview.html"' in text, "героиня недели — повод для интервью у Саши"
assert "📈 Следом: <b>Nem1za</b> (+137, теперь 2877), <b>akaya</b> (+124, теперь 2608)." in text
assert "🏁 Новые рубежи — 2500: <b>akaya</b>; 2000: <b>lonny_</b>." in text
assert "🆕 В рейтинге впервые: <b>newgirl</b>." in text
assert "👑 Первое место у <b>sosyaoai</b> — 2938 Elo." in text
assert "7 игроков из 4 стран" in text and 'href="https://fpsgirls.com/leaderboard.html"' in text
assert text.endswith("#CS2 #FACEIT")
_, t1 = rating.post_text(st, days=1)
assert "+304 Elo за сутки" in t1
_, t0 = rating.post_text(st0)
assert t0.startswith("Рейтинг FPS Girls на FACEIT по CS2: 7 игроков из 4 стран.") and "Героиня" not in t0
assert "interview" not in t0, "нет героини — нет и строки про интервью"
one = rating.weekly_stats([p("a", "solo", 2000, 1)], None)
assert "1 игрок из 1 страны" in rating.post_text(one)[1]
assert rating.post_text(rating.weekly_stats([], None)) == ("", "")
print("✓ текст: героиня недели с переходом по месту, следом, рубежи, новые, лидер, склонения, ссылка, теги")

# ── картинка ─────────────────────────────────────────────────────────────────
for s_, label in ((st, "Неделя 9–16 октября 2026"), (st0, "Снимок 16 октября 2026"),
                  (rating.weekly_stats([p("x", "очень_длинный_ник_игрока_" * 3, 2500, 1)], None), "x")):
    png = rating.render_card(s_, label)
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG" and img.size == (1280, 720), (img.format, img.size)
print("✓ картинка: PNG 1280×720 с историей, без неё и с очень длинным ником")

# ── данные: история GitHub и запасной снимок ─────────────────────────────────
now_json = {"updatedAt": int(datetime(2026, 10, 16, 6, 20, tzinfo=MSK).timestamp() * 1000),
            "games": {"cs2": NOW}}
old_json = {"updatedAt": int(datetime(2026, 10, 9, 13, 31, tzinfo=MSK).timestamp() * 1000),
            "games": {"cs2": OLD}}


class Resp:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


calls = []


def github(api_status=200):
    def get(url, params=None, **kw):
        calls.append((url, params))
        if "api.github.com" in url:
            return Resp([{"sha": "abc123"}] if api_status == 200 else {"message": "rate limit"}, api_status)
        return Resp(old_json if "/abc123/" in url else now_json)
    return get


bot.requests.get = github()
now, old = bot.fetch_world_week()
assert now is now_json and old is old_json
api_call = [c for c in calls if "api.github.com" in c[0]][0]
assert api_call[1]["path"] == "world.json" and api_call[1]["per_page"] == 1 and api_call[1]["until"].endswith("Z")
assert bot.rating_period(now, old) == ("Неделя 9–16 октября 2026", 7), bot.rating_period(now, old)
assert bot.rating_period(now, None)[0] == "Снимок 16 октября 2026"
sep = {"updatedAt": int(datetime(2026, 9, 28, 12, tzinfo=MSK).timestamp() * 1000)}
oct3 = {"updatedAt": int(datetime(2026, 10, 3, 12, tzinfo=MSK).timestamp() * 1000)}
assert bot.rating_period(oct3, sep)[0] == "Период 28 сентября – 3 октября 2026", bot.rating_period(oct3, sep)
print("✓ данные: снимок недельной давности из истории репозитория сайта, подпись периода")

bot._save_json(bot.RATING_PREV_PATH, {"games": {"cs2": OLD}, "updatedAt": 1})
bot.requests.get = github(api_status=403)
now, old = bot.fetch_world_week()
assert old["games"]["cs2"] == OLD, "GitHub API упёрся в лимит — берём свой прошлый снимок"
print("✓ GitHub API не ответил — динамика по своему прошлому снимку")

# ── прогон ───────────────────────────────────────────────────────────────────
sent, drafts, uploads = [], [], []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append((chat_id, text)) or [1]
bot.upload_photo_bytes = lambda data, ctype="image/jpeg": uploads.append((data[:8], ctype)) or "CARD-ID"
bot.send_article_draft = lambda chat, item: drafts.append(item) or 501
api_calls = []
bot.tg_api = lambda method, **params: api_calls.append((method, params)) or {"message_id": 7}


def say():
    return " | ".join(t for _, t in sent)


bot.requests.get = github()
bot.run_weekly_rating()
assert len(drafts) == 1 and drafts[0]["title"] == "Рейтинг FPS Girls: итоги недели", drafts
assert drafts[0]["photo"] == "CARD-ID" and uploads[0] == (b"\x89PNG\r\n\x1a\n", "image/png"), uploads
assert drafts[0]["body"].startswith("🎯 Героиня недели — **lonny_**: +304 Elo"), drafts[0]["body"]
assert "[fpsgirls.com/leaderboard](https://fpsgirls.com/leaderboard.html)" in drafts[0]["body"]
assert drafts[0]["tags"] == ["CS2", "FACEIT"] and drafts[0]["source_url"] == ""
assert "черновик #501 (неделя 9–16 октября 2026)" in say() and "Отложить" in say(), say()
assert bot._load_json(bot.RATING_PREV_PATH, None) == now_json, "свой снимок сохранён на следующую неделю"
offer = [prm for m, prm in api_calls if m == "sendMessage"]
assert offer and "lonny_ (+304 Elo)" in offer[-1]["text"], api_calls
assert offer[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "iv:d"
assert bot.load_settings()["rating_hero"] == {"playerId": "d", "nickname": "lonny_", "delta": 304}
print("✓ прогон: черновик-статья с картинкой и ссылкой на сайт, подсказка «Отложить», снимок сохранён,"
      " кнопка «Пригласить на интервью»")


# ── приглашение героини недели на интервью ───────────────────────────────────
class IvResp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


posted = []


def press(data):
    api_calls.clear()
    bot.handle_callback({"id": "1", "from": {"id": OWNER}, "data": data,
                         "message": {"chat": {"id": OWNER}, "message_id": 7}})
    edits = [prm["text"] for m, prm in api_calls if m == "editMessageText"]
    assert edits, api_calls
    return edits[-1]


real_post, real_key = bot.requests.post, bot.INTERVIEW_INVITE_KEY
real_url = bot.INTERVIEW_INVITE_URL
bot.INTERVIEW_INVITE_URL = "https://example.invalid/api/interview/invite"
bot.INTERVIEW_INVITE_KEY = ""
assert "не настроены" in press("iv:d") and "faceit.com/ru/players/lonny_" in press("iv:d")
bot.INTERVIEW_INVITE_KEY = "k"
bot.requests.post = lambda url, **kw: posted.append(kw) or IvResp(200, {"ok": True, "delivered": True, "discordTag": "lonny#0"})
assert press("iv:d").startswith("✅ Приглашение ушло lonny_ в личку Discord (lonny#0)")
assert posted[-1]["headers"]["Authorization"] == "Bearer k" and posted[-1]["json"] == {"playerId": "d", "nickname": "lonny_", "delta": 304}
bot.requests.post = lambda url, **kw: IvResp(200, {"ok": True, "delivered": False, "reason": "no_discord"})
t_ = press("iv:d")
assert "не привязала FACEIT" in t_ and "interview.html?from=hero" in t_, t_
bot.requests.post = lambda url, **kw: IvResp(200, {"ok": True, "delivered": False, "reason": "already", "at": 1_790_000_000_000})
assert "уже приглашали" in press("iv:d")
bot.requests.post = lambda url, **kw: IvResp(401, {"ok": False})
assert "ключ" in press("iv:d")


def boom(url, **kw):
    raise bot.requests.ConnectionError("down")


bot.requests.post = boom
assert "не ответил" in press("iv:d")
assert "от прошлой недели" in press("iv:zzz")
assert press("ivno:") == "Ок, в этот раз без приглашения."
bot.requests.post, bot.INTERVIEW_INVITE_KEY = real_post, real_key
bot.INTERVIEW_INVITE_URL = real_url
print("✓ интервью: приглашение через Discord-бота, причины отказа, старая кнопка, «не в этот раз», нет ключа")

sent.clear(); drafts.clear()
bot.upload_photo_bytes = lambda data, ctype="image/jpeg": ""
bot.run_weekly_rating()
assert drafts and "/photo 501" in say(), say()
sent.clear(); drafts.clear()


def down(url, **kw):
    raise RuntimeError("сайт лежит")


bot.requests.get = down
bot.run_weekly_rating(manual=True)
assert not drafts and "не смог взять рейтинг" in say() and not bot._rating_lock.locked(), say()
sent.clear()
bot._rating_lock.acquire()
bot.run_weekly_rating(manual=True)
bot._rating_lock.release()
assert "уже собирается" in say(), say()
print("✓ картинку не приняли — подсказка /photo; сайт лежит — сообщение, замок снят; второй прогон не стартует")

# ── глитч-портрет героини недели ─────────────────────────────────────────────
import random  # noqa: E402

photo = io.BytesIO()
Image.new("RGB", (400, 400), (180, 140, 120)).save(photo, "JPEG")
photo = photo.getvalue()
face = rating.glitch_portrait(photo, (560, 720), random.Random(1))
assert face is not None and face.size == (560, 720) and face.mode == "RGB"
assert rating.glitch_portrait(b"not an image", (560, 720), random.Random(1)) is None
with_face = rating.render_card(st, "Неделя 9–16 октября 2026", portrait=photo)
plain = rating.render_card(st, "Неделя 9–16 октября 2026")
assert Image.open(io.BytesIO(with_face)).size == (1280, 720) and with_face != plain
assert rating.render_card(st0, "Снимок", portrait=photo) == rating.render_card(st0, "Снимок"), \
    "без героини недели портрет не ставится"
assert Image.open(io.BytesIO(rating.render_card(st, "x", portrait=b"junk"))).size == (1280, 720)
print("✓ глитч-портрет: 560×720 из аватарки, мусор вместо картинки не роняет карточку, без героини — без портрета")


class Img:
    def __init__(self, status=200, ctype="image/jpeg", chunks=(photo,)):
        self.status_code, self.headers, self._chunks = status, {"content-type": ctype}, chunks

    def iter_content(self, n):
        return iter(self._chunks)

    def close(self):
        pass


AVA = "https://distribution.faceit-cdn.net/images/lonny.jpg"
for resp, ok in ((Img(), True), (Img(status=404), False), (Img(ctype="text/html"), False),
                 (Img(chunks=[b"x" * 1_000_000] * 6), False)):
    bot.requests.get = lambda url, _r=resp, **kw: _r
    assert (bot.fetch_avatar(AVA) == photo) is ok, resp.__dict__
assert bot.fetch_avatar(None) is None and bot.fetch_avatar("") is None and bot.fetch_avatar("http://x/a.jpg") is None
print("✓ аватарка: скачивается, а 404, не картинка, больше 5 МБ и пустая ссылка → без портрета")

# проверка аватарки: портрет — только живое фото с лицом (у lonny_ 16.10 — манга)
from types import SimpleNamespace as NS  # noqa: E402
claude_calls, verdicts = [], []


def fake_create(**params):
    claude_calls.append(params)
    v = verdicts.pop(0)
    if v == "boom":
        raise RuntimeError("сеть")
    if v == "refusal":
        return NS(status="completed", output=[NS(type="message", content=[NS(type="refusal")])], output_text="")
    return NS(status="completed", output=[], output_text=json.dumps(v))


import json  # noqa: E402
bot.client = NS(responses=NS(create=fake_create))
verdicts[:] = [{"kind": "селфи девушки", "shows_person_or_character": True}]
assert bot.avatar_is_portrait(photo) == (True, "селфи девушки")
call = claude_calls[0]
assert call["model"] == bot.ai_provider.VISION_MODEL and call["reasoning"]["effort"] == "low"
assert call["text"]["format"]["type"] == "json_schema"
assert call["store"] is False and call["text"]["format"]["strict"] is True
blocks = call["input"][0]["content"]
assert blocks[0]["type"] == "input_image" and blocks[0]["image_url"].startswith("data:image/jpeg;base64,") and blocks[1]["type"] == "input_text"
verdicts[:] = [{"kind": "рисунок из манги", "shows_person_or_character": True},
               {"kind": "логотип клана", "shows_person_or_character": False},
               "refusal", "boom"]
assert bot.avatar_is_portrait(photo) == (True, "рисунок из манги"), "манга подходит — владелец разрешил"
assert bot.avatar_is_portrait(photo) == (False, "логотип клана")
assert bot.avatar_is_portrait(photo) == (False, "проверка отказалась")
assert bot.avatar_is_portrait(photo) == (False, "проверка не удалась")
assert bot.avatar_is_portrait(b"junk")[0] is False
print("✓ проверка аватарки: фото и манга — портрет; логотип, отказ, сбой — без портрета")

NOW[5]["avatar"] = AVA  # lonny_
bot.avatar_is_portrait = lambda data: (True, "селфи")
seen_portrait = []
real_render = rating.render_card
rating.render_card = lambda s_, label, portrait=None, **kw: seen_portrait.append(portrait) or real_render(s_, label, portrait=portrait)
base_get = github()
bot.requests.get = lambda url, **kw: Img() if url == AVA else base_get(url, **kw)
bot.upload_photo_bytes = lambda data, ctype="image/jpeg": "CARD-ID"
sent.clear(); drafts.clear()
bot.run_weekly_rating()
assert seen_portrait == [photo, photo] and drafts and drafts[0]["photo"] == "CARD-ID", seen_portrait
seen_portrait.clear()
bot.requests.get = lambda url, **kw: Img(status=403) if url == AVA else base_get(url, **kw)
bot.run_weekly_rating()
assert seen_portrait == [None, None], "аватарка не скачалась — обе карточки без портрета, но выходят"
seen_portrait.clear(); sent.clear()
bot.requests.get = lambda url, **kw: Img() if url == AVA else base_get(url, **kw)
bot.avatar_is_portrait = lambda data: (False, "логотип клана")
bot.run_weekly_rating()
assert seen_portrait == [None, None] and "ни человека, ни персонажа (логотип клана)" in say(), say()
rating.render_card = real_render
del NOW[5]["avatar"]
print("✓ прогон: аватарка героини недели уходит в карточку; не скачалась или логотип — без портрета, владелец знает почему")

# ── расписание ───────────────────────────────────────────────────────────────
runs = []
real_run = bot.run_weekly_rating
bot.run_weekly_rating = lambda *a, **kw: runs.append(1)


class FakeDT(datetime):
    fixed = None

    @classmethod
    def now(cls, tz=None):
        return cls.fixed.astimezone(tz) if tz else cls.fixed.replace(tzinfo=None)


bot.datetime = FakeDT


def at(day, hh, mm):
    FakeDT.fixed = datetime(2026, 10, day, hh, mm, tzinfo=MSK)  # 17.10.2026 — суббота
    bot.maybe_run_weekly_rating()


at(16, 13, 0)   # пятница
at(17, 11, 59)  # суббота, рано
assert not runs
at(17, 12, 0)
assert runs == [1] and bot.load_settings()["rating_last"] == "2026-10-17"
at(17, 20, 0)
at(18, 12, 30)  # воскресенье
assert runs == [1]
s = bot.load_settings(); s["rating_on"] = False; bot.save_settings(s)
at(24, 13, 0)
assert runs == [1]
s = bot.load_settings(); s["rating_on"] = True; s["rating_time"] = "17:30"; bot.save_settings(s)
at(24, 17, 0)
assert runs == [1]
at(24, 17, 30)
assert runs == [1, 1]
print("✓ расписание: только суббота, после заданного времени, раз в день, выключатель")

# ── команда /rating ──────────────────────────────────────────────────────────
sent.clear()
bot.handle_rating_command("off", OWNER)
assert bot.load_settings()["rating_on"] is False and "больше не присылаю" in say()
sent.clear()
bot.handle_rating_command("9:15", OWNER)
assert bot.load_settings()["rating_time"] == "09:15" and bot.load_settings()["rating_on"] is True
sent.clear()
bot.handle_rating_command("99:99", OWNER)
assert "Не понял" in say() and bot.load_settings()["rating_time"] == "09:15"
runs.clear()
bot.run_weekly_rating = lambda chat_id=None, manual=False: runs.append((chat_id, manual))
bot.handle_rating_command("", OWNER)
assert runs == [(OWNER, True)]
print("✓ /rating: сейчас, время, off/on, неверное время не сохраняется")

bot.run_weekly_rating = real_run
print("\nТЕСТ ПРОЙДЕН")
