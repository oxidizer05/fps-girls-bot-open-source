"""Тесты: (1) картинки/видео подбираются к новостям, (2) черновик можно
править руками в канале черновиков и публикация берёт правку.

Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_media_and_editing.py
"""
import json
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="media_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["OWNER_CHAT_ID"] = "123456789"
os.environ["CHANNEL_ID"] = "-1007000000003"
# тест проверяет и поведение без канала черновиков — переменную окружения убираем
os.environ.pop("DRAFT_CHAT_ID", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

OWNER = 123456789
DRAFTS = -1002000000001
calls, said = [], []

bot.tg_send = lambda chat_id, text, use_html=False: said.append(str(text)) or [1]
bot.tg_api = lambda method, **params: (calls.append((method, params))
                                       or {"ok": True, "result": {"message_id": 42}})
albums = []   # (chat_id, сколько фото, подпись альбома)
bot.tg_send_media_group = lambda chat_id, photos, caption="": (
    albums.append((chat_id, len(photos), caption))
    or [{"message_id": 43}, {"message_id": 44}])


def last(method):
    return next((p for m, p in reversed(calls) if m == method), None)


# ── 1. копилка медиа и привязка к новостям ────────────────────────────────────
media = {}
bot._remember_media(media, "https://t.me/csru/100", "https://cdn.tg/pic.jpg")
bot._remember_media(media, "https://reddit.com/r/cs2/x", "https://i.redd.it/a.png")
bot._remember_media(media, "https://x.com/a/status/1", "", "https://video.tw/v.mp4")
bot._remember_media(media, "", "https://ignored.jpg")          # без ссылки не пишем
bot._remember_media(media, "https://t.me/csru/101", "", "")    # без медиа не пишем
assert set(media) == {"https://t.me/csru/100", "https://reddit.com/r/cs2/x",
                      "https://x.com/a/status/1"}, media

items = [
    {"title": "A", "body": "text", "source_url": "https://t.me/csru/100"},
    {"title": "B", "body": "text", "source_url": "https://reddit.com/r/cs2/x?utm=1"},
    {"title": "C", "body": "text", "source_url": "https://x.com/a/status/1"},
    {"title": "D", "body": "text", "source_url": "https://unknown.example/1"},
]
bot._attach_media(items, media)
assert items[0]["photo"] == "https://cdn.tg/pic.jpg"
assert items[1]["photo"] == "https://i.redd.it/a.png", "ссылка с хвостом должна найтись"
assert items[2]["video"] == "https://video.tw/v.mp4" and not items[2].get("photo")
assert not items[3].get("photo"), "чужой ссылке картинку придумывать нельзя"

# картинка попадает в блоки статьи обложкой, видео — вторым блоком
blocks = article.build_article_blocks("Заголовок", "текст",
                                      bot._article_images("https://cdn.tg/pic.jpg",
                                                          "https://video.tw/v.mp4"))
assert blocks[1]["type"] == "photo" and blocks[1]["photo"]["media"] == "https://cdn.tg/pic.jpg"
assert any(b["type"] == "video" for b in blocks), blocks

# ── 2. разбор медиа из данных источников ──────────────────────────────────────
assert bot._reddit_image({"html": 'src="https://i.redd.it/pic.jpg?w=1&amp;s=2"'}) \
    == "https://i.redd.it/pic.jpg", bot._reddit_image({"html": ""})
assert bot._reddit_image({"thumbnail": "self"}) == ""      # не картинка
assert bot._x_media({"media": [{"type": "photo", "media_url": "https://p/1.jpg"}]}) \
    == ("https://p/1.jpg", "")
assert bot._x_media({"media": [{"type": "video", "video_url": "https://v/1.mp4",
                                "media_url": "https://v/thumb.jpg"}]}) \
    == ("https://v/thumb.jpg", "https://v/1.mp4")
assert bot._x_media({}) == ("", "")

# ── 3. без канала черновиков: правка невозможна, статья идёт в личку ──────────
calls.clear(); said.clear()
assert bot.draft_chat() is None
bot.send_article_draft(OWNER, {"title": "Финал", "body": "Текст новости",
                              "source_url": "https://a.gg/1", "tags": ["cs2"]})
assert last("sendRichMessage"), "в личку черновик уходит статьёй"

# ── 4. настройка канала черновиков по пересланному посту ──────────────────────
calls.clear(); said.clear()
assert bot.handle_forwarded({"chat": {"id": OWNER}, "text": "п",
                             "forward_origin": {"chat": {"id": DRAFTS, "type": "channel",
                                                         "title": "Черновики"}}}, OWNER)
ask = last("sendMessage")
assert ask["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"dc:{DRAFTS}", ask
# пересланное из основного канала — отказ, черновики туда нельзя
calls.clear()
bot.handle_forwarded({"chat": {"id": OWNER}, "text": "п",
                      "forward_origin": {"chat": {"id": -1007000000003,
                                                  "type": "channel"}}}, OWNER)
assert any("основной канал" in s for s in said), said

# подтверждаем кнопкой
bot.handle_callback({"id": "c", "from": {"id": OWNER},
                     "message": {"message_id": 1, "chat": {"id": OWNER}},
                     "data": f"dc:{DRAFTS}"})
assert bot.draft_chat() == DRAFTS, bot.draft_chat()

# ── 5a. по умолчанию черновик приходит СТАТЬЁЙ (как выйдет в канал) ───────────
calls.clear(); said.clear()
assert bot.draft_format() == "rich"
did_rich = bot.send_article_draft(OWNER, {"title": "Статья", "body": "Текст",
                                          "source_url": "https://a.gg/2",
                                          "tags": ["cs2"]})
rich = last("sendRichMessage")
assert rich and rich["chat_id"] == DRAFTS, rich
assert rich["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"pub:{did_rich}"
assert any("/draft text" in s for s in said), said

# ── 5b. /draft text — обычное сообщение, его можно править ─────────────────────
bot.handle_draft_format_command("text", OWNER)
assert bot.draft_format() == "text"
calls.clear(); said.clear()
did = bot.send_article_draft(OWNER, {"title": "Финал сезона", "body": "Текст новости",
                                     "source_url": "https://a.gg/1", "tags": ["cs2"],
                                     "photo": "https://cdn.tg/pic.jpg"})
assert not last("sendRichMessage"), "в текстовом режиме — обычным сообщением"
sent = last("sendMessage")
assert sent["chat_id"] == DRAFTS and sent["parse_mode"] == "HTML", sent
assert "<b>Финал сезона</b>" in sent["text"], sent["text"]
assert last("sendPhoto")["photo"] == "https://cdn.tg/pic.jpg"
assert bot.get_draft(did)["control_chat"] == DRAFTS

# ── 6. правка руками: текст черновика обновляется, ссылки не теряются ─────────
edited = "Финал сезона\n\nПоправленный текст, тут ссылка"
url_off = len("Финал сезона\n\nПоправленный текст, тут ")
bot.handle_channel_edit({"chat": {"id": DRAFTS}, "message_id": 42, "text": edited,
                         "entities": [{"type": "text_link", "offset": url_off,
                                       "length": len("ссылка"),
                                       "url": "https://a.gg/vod"}]})
d = bot.get_draft(did)
assert d["edited_by_owner"] is True
assert d["title"] == "Финал сезона", d["title"]
assert d["body"] == "Поправленный текст, тут [ссылка](https://a.gg/vod)", d["body"]

# правка чужого сообщения ничего не меняет
bot.handle_channel_edit({"chat": {"id": DRAFTS}, "message_id": 9999, "text": "чужое"})
assert bot.get_draft(did)["body"].startswith("Поправленный"), bot.get_draft(did)["body"]

# ── 7. правка уже опубликованного черновика — предупреждение, а не тишина ─────
said.clear()
bot.update_draft(did, published={"chat_id": -1007000000003, "message_ids": [7],
                                 "at": "24.07 12:00"})
bot.handle_channel_edit({"chat": {"id": DRAFTS}, "message_id": 42, "text": "Ещё правка"})
assert any("уже опубликован" in s for s in said), said

# ── 7b. арт и косплей: карусель и текст ОДНИМ постом ─────────────────────────
# Симптом владельца 24.07.2026: альбом приходил отдельно, текст отдельно.
PHOTOS = [("https://cdn/1.jpg", "автор 1"), ("https://cdn/2.jpg", "автор 2")]
calls.clear(); said.clear(); albums.clear()
did_art = bot.send_draft(OWNER, "арты", "Свежая порция артов по CS2! #CS2", PHOTOS)

assert len(albums) == 1, albums
chat, count, caption = albums[0]
assert chat == DRAFTS and count == 2, albums
assert "Свежая порция артов" in caption, caption      # текст ушёл подписью
# отдельного сообщения с текстом поста больше нет — только короткое с кнопками
texts = [p["text"] for m, p in calls if m == "sendMessage"]
assert len(texts) == 1 and texts[0].startswith("📝 Черновик"), texts
d_art = bot.get_draft(did_art)
# правку ловим по первому фото альбома (там подпись), кнопки живут отдельно
assert d_art["edit_message"] == 43, d_art
assert d_art["control_message"] == 42, d_art

# правка подписи под альбомом обновляет черновик
bot.handle_channel_edit({"chat": {"id": DRAFTS}, "message_id": 43,
                         "caption": "Поправленная подпись",
                         "caption_entities": []})
assert bot.get_draft(did_art)["body"] == "Поправленная подпись", bot.get_draft(did_art)

# длинный текст в подпись не влезает (лимит 1024) — уходит отдельным сообщением
calls.clear(); albums.clear()
long_body = "Очень длинный пост. " * 60
bot.send_draft(OWNER, "арты", long_body, PHOTOS)
assert albums and albums[0][2] == "", albums          # альбом без подписи
assert any("Очень длинный пост" in p["text"] for m, p in calls if m == "sendMessage")

# ── 7c. подборка картинок = статья с КАРУСЕЛЬЮ (блок slideshow) ─────────────
# Первый заход раскладывал фото поштучно — владелец забраковал: столбиком,
# не листаются, лишние под спойлером. Формат карусели взят из его поста.
bot.handle_draft_format_command("rich", OWNER)
assert bot.draft_format() == "rich"
calls.clear(); said.clear(); albums.clear()
ART_BODY = ("Свежая подборка артов по Valorant — 8 работ!\n\n"
            "Делитесь находками в комментариях.\n\nART #VALORANT #FPSGIRLS")
# все работы одного автора → карусель (вёрстка из поста владельца 637)
ONE_AUTHOR = [
    ("https://cdn/1.jpg", '🎨 Работа один\n📌 <a href="https://x.com/Rainbow6Game/status/1">X</a>'),
    ("https://cdn/2.jpg", '🎨 Работа два\n📌 <a href="https://x.com/Rainbow6Game/status/2">X</a>'),
]
did_gal = bot.send_draft(OWNER, "арты", ART_BODY, ONE_AUTHOR)

assert not albums, "в режиме статьи альбом отдельно не отправляем"
rich = last("sendRichMessage")
blocks = rich["rich_message"]["blocks"]
# заголовок → карусель → текст → разделитель → футер
assert blocks[0]["type"] == "heading", blocks[0]
assert blocks[1]["type"] == "slideshow", blocks[1]
assert len(blocks[1]["blocks"]) == 2, blocks[1]
# ни одного одиночного фото рядом с каруселью
assert [b["type"] for b in blocks].count("photo") == 0, blocks
assert any(b["type"] == "divider" for b in blocks), blocks
assert "Делитесь находками" in json.dumps(blocks, ensure_ascii=False)
# у одного автора подписи под каждой картинкой не нужны — он назван в футере
assert not any(b.get("caption") for b in blocks[1]["blocks"]), blocks[1]

d_gal = bot.get_draft(did_gal)
assert d_gal["format"] == "article" and d_gal["gallery"] == "carousel", d_gal
assert d_gal["title"].startswith("Свежая подборка артов"), d_gal["title"]
# одна ссылка на источник внизу поста
assert "Источник" in d_gal["footer"] and "x.com/Rainbow6Game" in d_gal["footer"], \
    d_gal["footer"]

# одна картинка — карусель не нужна, обычный блок фото
one = article.build_article_blocks("Т", "текст", [{"type": "photo", "url": "u"}],
                                   None, True)
assert not any(b["type"] == "slideshow" for b in one), one
assert any(b["type"] == "photo" for b in one), one

# ── 7d. источников много: первая картинка + «Остальные работы» ──────────────
# Вёрстка из поста владельца 636 + его просьба спрятать остальные работы.
ART_PHOTOS = [
    ("https://cdn/1.jpg", '🎨 Работа один\n📌 <a href="https://da.com/artist1/x">DeviantArt</a>'),
    ("https://cdn/2.jpg", '🎨 Работа два\n📌 <a href="https://pin.it/artist2/y">Pinterest</a>'),
    ("https://cdn/3.jpg", '🎨 Работа три\n📌 <a href="https://x.com/artist3/z">X</a>'),
]
calls.clear(); said.clear()
did_cap = bot.send_draft(OWNER, "арты", "Подборка артов по Valorant\n\n"
                                        "Смотрите работы!\n\nART #VALORANT #FPSGIRLS",
                         ART_PHOTOS)
blocks = last("sendRichMessage")["rich_message"]["blocks"]
assert not any(b["type"] == "slideshow" for b in blocks), blocks
# первая работа на виду, остальные — под раскрывающимся блоком
assert blocks[1]["type"] == "photo", blocks[1]
hidden = next(b for b in blocks if b["type"] == "details")
assert "Остальные работы" in json.dumps(hidden["summary"], ensure_ascii=False)
assert len(hidden["blocks"]) == 2, hidden
assert [b["type"] for b in blocks].count("photo") == 1, "на виду одна картинка"

# у каждой картинки своя подпись со ссылкой (формат проверен живым запросом)
caps = [blocks[1]["caption"]] + [b["caption"] for b in hidden["blocks"]]
assert all(c and "text" in c for c in caps), caps
assert any(n.get("url") == "https://da.com/artist1/x"
           for n in caps[0]["text"] if isinstance(n, dict)), caps[0]
assert any(n.get("url") == "https://pin.it/artist2/y"
           for n in caps[1]["text"] if isinstance(n, dict)), caps[1]
assert "Работа один" in json.dumps(caps[0], ensure_ascii=False), caps[0]

d_cap = bot.get_draft(did_cap)
assert d_cap["gallery"] == "separate", d_cap
foot = d_cap["footer"]
assert "Источник" not in foot, foot          # у каждой картинки он свой
assert article.COMMUNITY_NAME in foot, foot  # ссылка на канал остаётся
assert "#art" in foot and "#valorant" in foot, foot
assert "#news" not in foot, "у подборки артов рубрика art, а не news"
# теги Claude из тела убраны — иначе два набора подряд
assert "#VALORANT" not in d_cap["body"], d_cap["body"]

# хвостовые строки-хештеги срезаются, обычный текст остаётся
assert article.strip_tag_lines("Текст поста\n\nART #CS2 #FPSGirls") == "Текст поста"
assert article.strip_tag_lines("Текст #CS2 внутри строки остаётся") \
    == "Текст #CS2 внутри строки остаётся"

# ── 8. /draftchat off возвращает прежнее поведение ───────────────────────────
bot.handle_draftchat_command("off", OWNER)
assert bot.draft_chat() is None

print("ТЕСТ ПРОЙДЕН")
