"""Тест приёма файла с готовыми постами (.json утреннего esports-брифа).

15.10.2026 владелец кинул боту fps_girls_posts_2026-10-15.json — бот молча его
пропустил («событие без обработчика»). Теперь каждый пост файла становится
черновиком-статьёй. Проверяем:
  - распознавание файла: по имени .json и по mime;
  - разбор поста: HTML → разметка черновиков, ссылка «Источник» и хвостовые
    хештеги уезжают в футер, первая фраза — заголовок статьи;
  - сущности HTML, жирный, курсив, ссылки внутри текста;
  - явные title/photo из файла, мусорные элементы пропускаются;
  - обложка: фото в файле нет, поэтому бот берёт og:image страницы источника
    (заглушки сайтов вроде img/vlr/card.png пропускает), качает её сам и
    заливает в Telegram, в черновик кладёт file_id;
  - весь путь: файл → черновики с кнопкой «🖼 Фото», про оставшиеся без фото
    бот говорит поимённо;
  - повторно присланный файл не плодит дубли;
  - отказы: не JSON, нет постов, слишком большой, не скачался (без токена в тексте).
Сеть и Telegram подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_posts_json.py
"""
import json
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="posts_json_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

# Network boundary; event classification is covered in test_news_history.py.
bot.semantic_story_duplicate = lambda item, records: None

OWNER = bot.OWNER_CHAT_ID
DRAFTS = -1001234567890

# два поста из настоящего файла 15.10.2026 (сокращены)
POSTS = [
    {"id": "gc-lcq", "parse_mode": "HTML", "disable_web_page_preview": True,
     "text": "Сегодня решится, кто займёт последний слот на Game Changers Championship. "
             "В финале американского LCQ играют FlyQuest RED и MIBR GC. Ставки на финал "
             "принимаются в комментах.\n\n<a href=\"https://www.vlr.gg/766311/akave-"
             "esports-gc-vs-mibr-gc\">Источник</a>\n#Valorant #GameChangers",
     "visible_chars": 414},
    {"id": "r6-legend", "parse_mode": "HTML", "disable_web_page_preview": True,
     "text": "В Siege сегодня открывается Legend Division. Это отдельный соло-плейлист "
             "для элиты. Кто из вас уже Champion?\n\n<a href=\"https://siege.gg/news/"
             "legend-division\">Источник</a>\n#R6Siege",
     "visible_chars": 407},
]

sent, api, rich = [], [], []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append((chat_id, text)) or [1]
bot.tg_api = lambda method, **p: api.append((method, p)) or {"ok": True, "result": {"message_id": 777}}
bot.chat_message_link = lambda chat, mid: f"https://t.me/c/{chat}/{mid}"
bot.draft_chat = lambda: DRAFTS
bot.draft_format = lambda: "rich"


def fake_rich(chat, title, body, footer=None, images=(), reply_markup=None, **kw):
    rich.append({"chat": chat, "title": title, "body": body, "footer": footer,
                 "images": list(images), "kb": reply_markup})
    return 900 + len(rich), "rich"


bot.send_rich_article = fake_rich


class FakeResponse:
    def __init__(self, content, ok=True):
        self.content, self.ok = content, ok


file_calls = []


def serve(content, ok=True):
    def get(url, **kw):
        file_calls.append(url)
        return FakeResponse(content, ok)
    bot.requests.get = get


bot.tg_file_url = lambda fid: f"https://api.telegram.org/file/botSECRET/{fid}.json"


def doc_msg(name="fps_girls_posts_2026-10-15.json", size=2580, mime="application/json"):
    return {"chat": {"id": OWNER, "type": "private"}, "message_id": 5,
            "message_thread_id": 12,
            "document": {"file_id": "DOC1", "file_name": name, "file_size": size,
                         "mime_type": mime}}


def say():
    return " | ".join(t for _, t in sent)


def reset():
    sent.clear(); api.clear(); rich.clear(); file_calls.clear()


# ── распознавание файла ──────────────────────────────────────────────────────
assert bot.is_posts_json({"file_name": "fps_girls_posts_2026-10-15.json"})
assert bot.is_posts_json({"file_name": "POSTS.JSON", "mime_type": "text/plain"})
assert bot.is_posts_json({"file_name": "posts", "mime_type": "application/json"})
assert not bot.is_posts_json({"file_name": "photo.jpg", "mime_type": "image/jpeg"})
assert not bot.is_posts_json(None)
print("✓ файл с постами узнаётся по .json и по mime, картинки — нет")

# ── разбор одного поста ──────────────────────────────────────────────────────
it = bot.json_post_to_item(POSTS[0])
assert it["title"] == "Сегодня решится, кто займёт последний слот на Game Changers Championship.", it
assert it["body"].startswith("В финале американского LCQ"), it["body"]
assert it["body"].endswith("принимаются в комментах."), it["body"]
assert "Источник" not in it["body"] and "#" not in it["body"] and "<" not in it["body"], it["body"]
assert it["source_url"] == "https://www.vlr.gg/766311/akave-esports-gc-vs-mibr-gc", it
assert it["tags"] == ["Valorant", "GameChangers"], it["tags"]
assert it["photo"] == "" and it["video"] == ""
footer = article.build_footer(it["source_url"], it["tags"], it["body"])
assert "[Источник](https://www.vlr.gg/766311/akave-esports-gc-vs-mibr-gc)" in footer, footer
assert "#news" in footer and "#valorant" in footer and "#gamechangers" in footer, footer
print("✓ пост: первая фраза — заголовок, «Источник» и хештеги уехали в футер")

rich_html = ('<b>Жирно</b> &amp; <i>курсив</i>, '
             '<a href="https://x.com/a?b=1&amp;c=2"><b>ссылка</b></a> и &lt;3<br>вторая строка')
it = bot.json_post_to_item({"title": "Свой заголовок", "text": rich_html,
                            "image": " https://site/pic.jpg "})
assert it["title"] == "Свой заголовок"
assert it["body"] == "**Жирно** & *курсив*, [ссылка](https://x.com/a?b=1&c=2) и <3\nвторая строка", it["body"]
assert it["photo"] == "https://site/pic.jpg" and it["source_url"] == ""
assert it["tags"] == [], it["tags"]  # теги без хештегов в тексте добавит футер сам
print("✓ HTML: сущности, жирный, курсив, ссылка в тексте; title и фото из файла")

it = bot.json_post_to_item({"parse_mode": "Markdown", "text": "Короткий текст без точки"})
assert it["title"] == "Новость" and it["body"] == "Короткий текст без точки", it
for junk in (None, "строка", {"id": "x"}, {"text": ""}, {"text": 42},
             {"text": "<a href=\"https://a.b/c\">Источник</a>\n#CS2"}):
    assert bot.json_post_to_item(junk) is None, junk
print("✓ без HTML текст берётся как есть; пустые и мусорные элементы пропускаются")

# ── обложка со страницы источника ────────────────────────────────────────────
# адреса как у настоящих источников 15.10.2026
assert bot._is_generic_cover("https://www.vlr.gg/img/vlr/card.png")
assert bot._is_generic_cover("https://site.com/static/logo.png?v=2")
assert bot._is_generic_cover("https://site.com/img/share-image.jpg")
assert bot._is_generic_cover("https://www.thespike.gg/images/og-img.png")
assert not bot._is_generic_cover("https://cdn.thespike.gg/*Giulia2.0%2Fmibr-lcq-1920_1789157655373.png")
assert not bot._is_generic_cover("https://img-cdn.hltv.org/gallerypicture/dwEIebpuPu4dE0BTEl4vM_.jpg?w=800")
assert not bot._is_generic_cover("https://gdm-universal-media.b-cdn.net/siege/93079dd1-tom-clancy's-"
                                 "rainbow-six®-siege2026-10-14-11-47-9.webp?width=1600&height=840")
assert not bot._is_generic_cover("https://cdn.site/cards-of-the-week/photo.jpg")
print("✓ заглушки сайтов (card.png, logo, share-image) отличаются от фото новости")

real_fetch_page, real_fetch_x = bot.fetch_page_text, bot.fetch_x_post
pages = {"https://siege.gg/n": {"image": "https://cdn.siege/pic.webp"},
         "https://www.vlr.gg/1": {"image": "https://www.vlr.gg/img/vlr/card.png"}}
bot.fetch_x_post = lambda url: ({"text": "t", "meta": {"image": "", "video": "https://video.twimg.com/v.mp4"}}
                                if "x.com" in url else None)


def fake_page(url):
    if url not in pages:
        raise RuntimeError("timeout")
    return "T", "body", pages[url]


bot.fetch_page_text = fake_page
assert bot.find_source_cover("https://siege.gg/n") == ("https://cdn.siege/pic.webp", "")
assert bot.find_source_cover("https://www.vlr.gg/1") == ("", "")
assert bot.find_source_cover("https://x.com/u/status/1") == ("", "https://video.twimg.com/v.mp4")
assert bot.find_source_cover("https://down.site/a") == ("", "")
assert bot.find_source_cover("") == ("", "")
print("✓ обложка: og:image страницы, видео поста X; заглушка и упавшая страница → пусто")


class FakeImage:
    def __init__(self, status=200, ctype="image/webp", chunks=(b"img" * 10,)):
        self.status_code, self.headers, self._chunks = status, {"content-type": ctype}, chunks

    def iter_content(self, n):
        return iter(self._chunks)

    def close(self):
        pass


uploads = []


def fake_multipart(method, data, files):
    uploads.append((method, data, files))
    return {"ok": True, "result": {"message_id": 55, "photo": [
        {"file_id": "small", "file_size": 100, "width": 90, "height": 50},
        {"file_id": "BIG", "file_size": 9000, "width": 1280, "height": 720}]}}


bot.tg_api_multipart = fake_multipart
reset(); uploads.clear()
bot.requests.get = lambda url, **kw: FakeImage()
assert bot.upload_cover("https://cdn.siege/pic.webp") == "BIG"
assert uploads[0][0] == "sendPhoto" and uploads[0][1]["chat_id"] == str(OWNER), uploads
assert uploads[0][1]["disable_notification"] == "true"
assert ("deleteMessage", {"chat_id": OWNER, "message_id": 55}) in api, "служебный снимок удаляется"
for bad in (FakeImage(status=403), FakeImage(ctype="text/html"),
            FakeImage(chunks=[b"x" * 1_000_000] * 12)):
    bot.requests.get = lambda url, _b=bad, **kw: _b
    assert bot.upload_cover("https://cdn/pic.jpg") == "", bad.__dict__
bot.requests.get = lambda url, **kw: (_ for _ in ()).throw(RuntimeError("сеть"))
assert bot.upload_cover("https://cdn/pic.jpg") == ""
calls = []
bot.requests.get = lambda url, **kw: calls.append(url) or FakeImage()
assert bot.upload_cover("http://192.168.1.5/a.jpg") == "" and bot.upload_cover("") == "" and not calls
print("✓ обложку бот качает сам и заливает: берётся самый крупный размер, "
      "служебный снимок удаляется; отказы → пусто")

it = {"photo": "https://site/given.jpg", "video": "", "source_url": "https://siege.gg/n"}
bot.requests.get = lambda url, **kw: FakeImage()
assert bot.add_source_cover(it) and it["photo"] == "BIG", it
it = {"photo": "", "video": "", "source_url": "https://x.com/u/status/1"}
assert bot.add_source_cover(it) and it["video"] == "https://video.twimg.com/v.mp4", it
it = {"photo": "", "video": "", "source_url": "https://www.vlr.gg/1"}
assert not bot.add_source_cover(it) and it["photo"] == "", it
print("✓ фото из файла тоже заливается; у X — видео поста; без картинки — честно нет")

# ── весь путь: файл → черновики ──────────────────────────────────────────────
POSTS[0]["text"] = POSTS[0]["text"].replace("https://www.vlr.gg/766311/akave-esports-gc-vs-mibr-gc",
                                            "https://www.vlr.gg/1")
POSTS[1]["text"] = POSTS[1]["text"].replace("https://siege.gg/news/legend-division", "https://siege.gg/n")
reset()
serve(json.dumps(POSTS, ensure_ascii=False).encode("utf-8-sig"))  # с BOM тоже читается
bot.requests.get = (lambda get: lambda url, **kw: FakeImage() if "cdn.siege" in url else get(url, **kw))(bot.requests.get)
bot.handle_posts_json(doc_msg())
assert file_calls == ["https://api.telegram.org/file/botSECRET/DOC1.json"], file_calls
assert [r["title"] for r in rich] == ["Сегодня решится, кто займёт последний слот на Game Changers Championship.",
                                       "В Siege сегодня открывается Legend Division."], rich
assert all(r["chat"] == DRAFTS for r in rich)
assert rich[0]["images"] == [] and rich[1]["images"] == [{"type": "photo", "url": "BIG"}], rich
buttons = [b["text"] for row in rich[0]["kb"]["inline_keyboard"] for b in row]
assert "🖼 Фото" in buttons and "✅ Опубликовать" in buttons, buttons
assert "#r6" in rich[1]["footer"] or "#r6siege" in rich[1]["footer"], rich[1]["footer"]
drafts = [d for d in bot.load_drafts() if not d.get("deleted")]
assert len(drafts) == 2 and all(d["format"] == "article" for d in drafts), drafts
assert drafts[1]["source_url"] == "https://siege.gg/n" and drafts[1]["photo"] == "BIG", drafts[1]
ids = [d["id"] for d in drafts]
assert "постов 2" in say() and f"✅ Черновики: #{ids[0]}, #{ids[1]}" in say(), say()
assert f"Без фото: #{ids[0]} —" in say() and f"/photo {ids[0]}" in say(), say()
assert f"#{ids[1]} —" not in say(), "черновик с обложкой в список без фото не попадает"
print("✓ файл из двух постов → два черновика-статьи: у одного обложка с источника, "
      "про второй бот говорит, что фото нет")

reset()
bot.handle_posts_json(doc_msg())
assert not rich and len(bot.load_drafts()) == 2, "дубли не нужны"
assert "2 уже были черновиками" in say(), say()
print("✓ тот же файл второй раз: дублей нет, бот так и говорит")

# пачка с фото — фото из файла заливается, подсказки про фото нет
reset()
serve(json.dumps({"posts": [{"text": "Новый пост про CS2. Подробности тут.",
                             "photo": "https://cdn.siege/new.jpg",
                             "source_url": "https://hltv.org/news/1"}]}).encode())
bot.requests.get = (lambda get: lambda url, **kw: FakeImage() if "cdn.siege" in url else get(url, **kw))(bot.requests.get)
bot.handle_posts_json(doc_msg())
assert len(rich) == 1 and rich[0]["images"] == [{"type": "photo", "url": "BIG"}], rich
assert "/photo" not in say(), say()
print("✓ формат {\"posts\": [...]} тоже понимается; фото из файла заливается, подсказка не нужна")

# фото из файла не скачалось (закрытый CDN) — битую ссылку в статью не ставим
reset()
serve(json.dumps([{"text": "Ещё пост про CS2. Подробности тут.",
                   "photo": "https://img-cdn.hltv.org/x.jpg",
                   "source_url": "https://hltv.org/news/2"}]).encode())
bot.requests.get = (lambda get: lambda url, **kw: FakeImage(status=403, ctype="text/html")
                    if "img-cdn" in url else get(url, **kw))(bot.requests.get)
bot.handle_posts_json(doc_msg())
assert len(rich) == 1 and rich[0]["images"] == [], rich
assert "Без фото" in say() and "/photo" in say(), say()
print("✓ фото из файла не скачалось — в статье нет битой обложки, бот просит фото")

# ── схема брифа 1.3 (16.10.2026): карточка base64 и источники в news ─────────
import base64  # noqa: E402

card = b"\xff\xd8\xff" + b"card" * 100
v13 = {"schema_version": "1.3", "brief_date": "2026-10-16",
       "news": [{"id": "gc-field-set", "title": "Game Changers Championship: все участницы известны",
                 "tags": ["GameChangers", "Valorant", "женскийкиберспорт"],
                 "sources": [{"name": "VZone", "url": "https://vzone.gg/noticia/mibr"},
                             {"name": "esports.gg", "url": "https://esports.gg/gc-teams"}]}],
       "posts": [{"id": "post-gc", "news_id": "gc-field-set", "title": "Game Changers",
                  "text": "Сетка Game Changers Championship собрана. Кому отдадите сердце?",
                  "image": {"file_name": "post-gc.jpg", "mime_type": "image/jpeg",
                            "base64": base64.b64encode(card).decode()}},
                 {"id": "post-x", "news_id": "нет-такой", "title": "Без новости",
                  "text": "Пост без связанной новости и без картинки. Текст.",
                  "image": {"file_name": "x.jpg", "base64": "@@@не base64@@@"}}],
       "radar": [{"id": "herlan-4"}], "content_recommendation": {"card": "gc-field-set"}}
reset(); uploads.clear()
serve(json.dumps(v13, ensure_ascii=False).encode())
bot.handle_posts_json(doc_msg(name="fps_girls_news_2026-10-16.json", size=1_602_803))
assert "слишком большой" not in say(), say()
assert [r["title"] for r in rich] == ["Game Changers", "Без новости"], rich
assert rich[0]["images"] == [{"type": "photo", "url": "BIG"}], rich[0]
assert uploads[0][2]["photo"][1] == card and uploads[0][2]["photo"][2] == "image/jpeg", "карточка уходит как есть"
assert "[Источник](https://vzone.gg/noticia/mibr)" in rich[0]["footer"], rich[0]["footer"]
assert "#gamechangers" in rich[0]["footer"] and "#женскийкиберспорт" in rich[0]["footer"], rich[0]["footer"]
assert rich[1]["images"] == [] and "Без фото: #" in say(), say()
print("✓ схема 1.3: файл в 1,6 МБ принят, карточка из base64 стала обложкой, "
      "источник и теги взяты из новости; битый base64 не роняет импорт")

# ── отказы ───────────────────────────────────────────────────────────────────
reset()
serve(b"{not json")
bot.handle_posts_json(doc_msg())
assert "не читается как JSON" in say() and not rich, say()
reset()
serve(b'{"hello": "world"}')
bot.handle_posts_json(doc_msg())
assert "не нашёл постов" in say() and not rich, say()
reset()
bot.handle_posts_json(doc_msg(size=25_000_000))
assert "слишком большой" in say() and not file_calls, say()
reset()
serve(b"", ok=False)
bot.handle_posts_json(doc_msg())
assert "Не смог скачать" in say() and not rich, say()


def boom(url, **kw):
    raise RuntimeError(f"connection failed for {url}")


reset()
bot.requests.get = boom
bot.handle_posts_json(doc_msg())
assert "Не смог скачать" in say() and "SECRET" not in say(), say()
print("✓ отказы: не JSON, нет постов, большой файл, не скачался — токен в ответ не попадает")

print("\nТЕСТ ПРОЙДЕН")
