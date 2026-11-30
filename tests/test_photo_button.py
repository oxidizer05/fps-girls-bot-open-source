"""Тест кнопки «🖼 Фото» под черновиком новости.

08.10.2026 черновик #163 (новость про игрока astram) остался без фото: в посте
источника картинки нет, а пост без фото читатели пролистывают. Теперь владелец
присылает своё фото — снимком или ссылкой — и оно встаёт обложкой статьи.
Проверяем:
  - кнопка есть только у новостей-статей, не у подборок;
  - нажатие включает ожидание и снимает остальные ожидания;
  - снимок: берётся самый крупный размер, превью обновляется, старое теряет кнопки;
  - ссылка: картинку качает бот и заливает файлом, а не отдаёт Telegram ссылку;
  - отказы: не картинка, слишком большая, локальный адрес, опубликованный
    и удалённый черновик, подборка — фото не меняется, ожидание сохраняется;
  - file_id доезжает до обложки статьи и до кросспоста в Discord и VK.
Сеть и Telegram подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_photo_button.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="photo_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

OWNER = bot.OWNER_CHAT_ID
DRAFTS = -1001234567890

sent, api, rich, uploads = [], [], [], []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append((chat_id, text)) or [1]
bot.tg_api = lambda method, **p: api.append((method, p)) or {"ok": True, "result": {"message_id": 777}}
bot.tg_file_url = lambda fid: f"https://api.telegram.org/file/botX/{fid}.jpg"
bot.chat_message_link = lambda chat, mid: f"https://t.me/c/{chat}/{mid}"
bot.draft_chat = lambda: DRAFTS
bot.draft_format = lambda: "rich"


def fake_rich(chat, title, body, footer=None, images=(), reply_markup=None, **kw):
    rich.append({"chat": chat, "title": title, "images": list(images), "kb": reply_markup})
    return 900 + len(rich), "rich"


bot.send_rich_article = fake_rich


def say():
    return " | ".join(t for _, t in sent)


def reset():
    sent.clear(); api.clear(); rich.clear(); uploads.clear()
    bot._pending_photo.clear(); bot._pending_rewrite.clear()
    bot._pending_schedule.clear(); bot._pending_link.clear()


def new_article(photo="", video=""):
    did = bot.add_draft("Astram: из новичка в Immortal", "Текст новости",
                        format="article", source_url="https://x.com/astramcs/status/1",
                        tags=["valorant"], photo=photo, video=video)
    bot.update_draft(did, control_chat=DRAFTS, control_message=700, preview_format="rich")
    return did


def photo_msg(did_chat=OWNER):
    return {"chat": {"id": did_chat}, "photo": [
        {"file_id": "SMALL", "file_size": 800, "width": 90, "height": 90},
        {"file_id": "BIG", "file_size": 90000, "width": 1280, "height": 720},
        {"file_id": "MID", "file_size": 20000, "width": 320, "height": 180}]}


# ── 1. кнопка есть у статьи и нет у подборки ──────────────────────────────────
did = new_article()
flat = [b["callback_data"] for row in bot.draft_keyboard(did)["inline_keyboard"] for b in row]
assert f"ph:{did}" in flat, flat
row = [b["callback_data"] for r in bot.draft_keyboard(did)["inline_keyboard"] for b in r
       if b["callback_data"] in (f"rw:{did}", f"ph:{did}", f"rm:{did}")]
assert row == [f"rw:{did}", f"ph:{did}", f"rm:{did}"], row  # одним рядом, до «Удалить»
gallery = bot.add_draft("Арты", "Подборка", photos=[("https://a/1.jpg", "автор")])
flat = [b["callback_data"] for row in bot.draft_keyboard(gallery)["inline_keyboard"] for b in row]
assert f"ph:{gallery}" not in flat, flat
print("✓ кнопка «Фото» есть у новости-статьи, у подборки её нет")

# ── 2. нажатие включает ожидание и снимает остальные ──────────────────────────
reset()
bot._pending_rewrite[OWNER] = 5
bot._pending_schedule[OWNER] = 6
bot._pending_link[OWNER] = True
cb = {"id": "1", "from": {"id": OWNER}, "message": {"chat": {"id": DRAFTS}}, "data": f"ph:{did}"}
bot.handle_callback(cb)
assert bot._pending_photo == {OWNER: did}, bot._pending_photo
assert not (bot._pending_rewrite or bot._pending_schedule or bot._pending_link)
assert sent and sent[-1][0] == OWNER and "Пришли фото" in sent[-1][1], sent
print("✓ кнопка включает ожидание в личке и снимает другие ожидания")

bot.handle_callback(dict(cb, data=f"rw:{did}"))
assert OWNER not in bot._pending_photo and OWNER in bot._pending_rewrite
print("✓ «Переписать» после «Фото» снимает ожидание фото (одно ожидание за раз)")

# команда /photo N — для черновиков, отправленных ДО появления кнопки (например
# #163): клавиатуру под уже отправленным сообщением Telegram не обновит
reset()
bot.process_message(OWNER, f"/photo {did}")
assert bot._pending_photo == {OWNER: did} and "Пришли фото" in say(), (bot._pending_photo, say())
reset()
bot.process_message(OWNER, "/фото")
assert not bot._pending_photo and "/photo 163" in say(), say()   # без номера — подсказка
assert "/photo 163 <ссылка>" in say(), say()
reset()
bot.process_message(OWNER, "/photo 999999")
assert not bot._pending_photo and "не найден" in say(), say()
reset()
bot.process_message(OWNER, f"/photo {gallery}")
assert not bot._pending_photo and "подборка" in say(), say()
print("✓ /photo N запускает то же ожидание; без номера, для чужого номера и подборки — понятный ответ")

# ── то, что владелец пробует первым (скриншот 08.10.2026): всё в одном сообщении ──
# «/photo 163 <ссылка>» — раньше бот отвечал «Укажи номер», потому что ждал
# только число; снимок с подписью «/photo 163» молча терялся
asked = []


class OneShotImage:
    status_code = 200
    headers = {"content-type": "image/jpeg"}

    def iter_content(self, n):
        yield b"\xff\xd8" * 20

    def close(self):
        pass


def fake_upload(method, data, files):
    uploads.append((method, data))
    return {"result": {"photo": [{"file_id": "ONE_SHOT", "file_size": 999, "width": 400, "height": 400}]}}


real_get2, real_mp = bot.requests.get, bot.tg_api_multipart
bot.requests.get = lambda url, **kw: asked.append(url) or OneShotImage()
bot.tg_api_multipart = fake_upload

reset(); asked.clear()
one = new_article()
bot.process_message(OWNER, f"/photo {one} https://pbs.twimg.com/profile_images/1/kez7tK_z_400x400.jpg")
assert asked == ["https://pbs.twimg.com/profile_images/1/kez7tK_z_400x400.jpg"], asked
assert bot.get_draft(one)["photo"] == "ONE_SHOT" and rich, bot.get_draft(one)
assert not bot._pending_photo, "ожидание не нужно: всё пришло одним сообщением"
print("✓ «/photo N <ссылка>» в одном сообщении сразу ставит фото")

reset(); asked.clear()
bot.update_draft(one, photo="")
bot.process_message(OWNER, f"/photo {gallery} https://example.com/pic.jpg")
assert not asked and not uploads and "подборка" in say(), (asked, say())
bot.process_message(OWNER, "/photo 999999 https://example.com/pic.jpg")
assert not asked and not uploads and "не найден" in say(), (asked, say())
print("✓ у неподходящего черновика ссылку даже не скачиваем")

assert bot.PHOTO_CAPTION_RE.match("/photo 163").group(1) == "163"
assert bot.PHOTO_CAPTION_RE.match("/фото 7 подпись").group(1) == "7"
assert bot.PHOTO_CAPTION_RE.match("/photo@fpsgirlsnewsbot 12").group(1) == "12"
assert not bot.PHOTO_CAPTION_RE.match("фото 163") and not bot.PHOTO_CAPTION_RE.match("/photos 163")
assert not bot.PHOTO_CAPTION_RE.match("/photo")
print("✓ подпись «/photo N» распознаётся (в том числе /фото и с именем бота)")

reset()
bot.update_draft(one, photo="")
msg = dict(photo_msg(), caption=f"/photo {one}")
bot.handle_photo_with_caption(msg, one)
assert bot.get_draft(one)["photo"] == "BIG" and rich and not bot._pending_photo
reset()
bot.handle_photo_with_caption(msg, gallery)
assert bot.get_draft(one)["photo"] == "BIG" and not rich and "подборка" in say(), say()
assert not bot._pending_photo
print("✓ снимок с подписью «/photo N» ставится сразу; для подборки — понятный отказ, без хвостов")

bot.requests.get, bot.tg_api_multipart = real_get2, real_mp

# команда видна в меню Telegram (кнопка «Меню» слева от поля ввода)
menu = []


class FakeMenuResponse:
    text = "ok"

    def json(self):
        return {"ok": True}


real_post = bot.requests.post
bot.requests.post = lambda url, json=None, **kw: menu.append((url, json)) or FakeMenuResponse()
bot.tg_set_my_commands()
bot.requests.post = real_post
names = [c["command"] for c in menu[0][1]["commands"]]
assert menu[0][0].endswith("/setMyCommands") and "photo" in names, names
assert names[:3] == ["news", "newslink", "redditdigest"] and len(names) == len(set(names)), names
assert all(f"/{name}" in bot.handle_start() for name in names[:3])
assert all(len(c["description"]) <= 256 for c in menu[0][1]["commands"])
print("✓ /photo есть в меню команд Telegram")

# ── 3. снимок: самый крупный размер, превью обновлено ─────────────────────────
reset()
bot._pending_photo[OWNER] = did
bot.handle_draft_photo(photo_msg())
d = bot.get_draft(did)
assert d["photo"] == "BIG", d["photo"]
assert OWNER not in bot._pending_photo
assert rich and rich[0]["chat"] == DRAFTS, rich
assert rich[0]["images"] == [{"type": "photo", "url": "BIG"}], rich[0]["images"]
assert rich[0]["kb"]["inline_keyboard"][0][0]["callback_data"] == f"pub:{did}"
assert d["control_message"] == 901 and d["control_chat"] == DRAFTS, d
assert any(m == "editMessageReplyMarkup" and p.get("message_id") == 700 for m, p in api), api
assert "заменено" in say(), say()
print("✓ снимок: берётся самый крупный, новая версия в канале черновиков, старая без кнопок")

# фото без ожидания (никто не нажимал кнопку) — игнорируем
reset()
bot.handle_draft_photo(photo_msg())
assert not rich and bot.get_draft(did)["photo"] == "BIG"
print("✓ снимок без нажатия кнопки ничего не меняет")

# ── 4. отказы: опубликован, удалён, подборка ──────────────────────────────────
reset()
done = new_article("https://cdn/old.jpg")
bot.update_draft(done, published={"at": "08.10 10:00"})
bot._pending_photo[OWNER] = done
bot.handle_draft_photo(photo_msg())
assert bot.get_draft(done)["photo"] == "https://cdn/old.jpg" and not rich
assert "уже опубликован" in say(), say()

reset()
gone = new_article()
bot.update_draft(gone, deleted=True)
bot._pending_photo[OWNER] = gone
bot.handle_draft_photo(photo_msg())
assert not bot.get_draft(gone).get("photo") and not rich and "не найден" in say(), say()

reset()
bot._pending_photo[OWNER] = gallery
bot.handle_draft_photo(photo_msg())
assert not bot.get_draft(gallery).get("photo") and not rich and "подборка" in say(), say()
print("✓ опубликованный, удалённый черновик и подборка: фото не меняется, владелец знает почему")

# ── 5. ссылка: бот качает сам и заливает файлом ───────────────────────────────


class FakeImage:
    def __init__(self, status=200, ctype="image/jpeg", chunks=(b"\xff\xd8x" * 10,)):
        self.status_code = status
        self.headers = {"content-type": ctype}
        self.chunks = chunks
        self.closed = False

    def iter_content(self, n):
        yield from self.chunks

    def close(self):
        self.closed = True


def fake_multipart(method, data, files):
    uploads.append((method, data, files))
    return {"ok": True, "result": {"photo": [
        {"file_id": "UP_SMALL", "file_size": 500, "width": 90, "height": 90},
        {"file_id": "UP_BIG", "file_size": 50000, "width": 960, "height": 960}]}}


bot.tg_api_multipart = fake_multipart
asked = []
real_get = bot.requests.get
bot.requests.get = lambda url, **kw: asked.append(url) or FakeImage()

reset()
did2 = new_article()
bot._pending_photo[OWNER] = did2
bot.process_message(OWNER, "вот она https://pbs.twimg.com/profile_images/1/pic.jpg спасибо")
assert asked == ["https://pbs.twimg.com/profile_images/1/pic.jpg"], asked
assert uploads and uploads[0][0] == "sendPhoto" and uploads[0][1]["chat_id"] == str(OWNER)
assert uploads[0][2]["photo"][2] == "image/jpeg"
assert bot.get_draft(did2)["photo"] == "UP_BIG", bot.get_draft(did2)
assert rich[0]["images"] == [{"type": "photo", "url": "UP_BIG"}]
assert OWNER not in bot._pending_photo
print("✓ ссылка: картинку качает бот, заливает файлом, в черновик идёт file_id")

# текст без ссылки пока ждём фото — подсказка, ожидание сохраняется
reset()
bot._pending_photo[OWNER] = did2
bot.process_message(OWNER, "просто текст")
assert bot._pending_photo == {OWNER: did2} and "Пришли снимок" in say(), say()
print("✓ текст без ссылки: подсказка, ожидание не сбрасывается")

# не картинка / слишком большая / локальный адрес
for label, make, expect in (
        ("страница вместо картинки", lambda url, **kw: FakeImage(ctype="text/html"), "не картинка"),
        ("ошибка 404", lambda url, **kw: FakeImage(status=404), "не картинка"),
        ("больше 10 МБ", lambda url, **kw: FakeImage(chunks=[b"x" * 1_000_000] * 12), "больше 10 МБ"),
        ("сеть упала", lambda url, **kw: (_ for _ in ()).throw(RuntimeError("таймаут")), "Не смог скачать")):
    reset()
    bot.requests.get = make
    before = bot.get_draft(did2)["photo"]
    bot._pending_photo[OWNER] = did2
    bot.process_message(OWNER, "https://example.com/pic.jpg")
    assert bot.get_draft(did2)["photo"] == before and not uploads and not rich, label
    assert bot._pending_photo == {OWNER: did2}, f"{label}: ожидание должно сохраниться"
    assert expect in say(), (label, say())
reset()
asked.clear()
bot.requests.get = lambda url, **kw: asked.append(url) or FakeImage()
bot._pending_photo[OWNER] = did2
bot.process_message(OWNER, "http://192.168.0.5/admin.jpg")
assert not asked and bot._pending_photo == {OWNER: did2} and "читать не буду" in say(), say()
print("✓ не картинка, 404, >10 МБ, сбой сети, локальный адрес: фото не меняется, можно прислать другое")

# Telegram не принял файл
reset()
bot.requests.get = lambda url, **kw: FakeImage()
bot.tg_api_multipart = lambda m, d, f: {}
bot._pending_photo[OWNER] = did2
bot.process_message(OWNER, "https://example.com/pic.jpg")
assert bot._pending_photo == {OWNER: did2} and "не принял" in say(), say()
bot.tg_api_multipart = fake_multipart
bot.requests.get = real_get
print("✓ Telegram отверг файл: честное сообщение, ожидание сохраняется")

# документ-картинка: просьба прислать как фото разбирается в главном цикле,
# а /cancel снимает ожидание
reset()
bot._pending_photo[OWNER] = did2
bot.process_message(OWNER, "/cancel")
assert OWNER not in bot._pending_photo and "Отменил" in say()
print("✓ /cancel снимает ожидание фото")

# ── 6. file_id доезжает до обложки и до кросспоста ───────────────────────────
assert bot._article_images("UP_BIG", "") == [{"type": "photo", "url": "UP_BIG"}]
assert article.media_block({"type": "photo", "url": "UP_BIG"})["photo"]["media"] == "UP_BIG"

fid = bot.get_draft(did2)
assert fid["photo"] == "UP_BIG"
assert bot._draft_photo_url({"photo": "UP_BIG"}) == "https://api.telegram.org/file/botX/UP_BIG.jpg"
assert bot._draft_photo_url({"photo": "https://cdn/pic.jpg"}) == "https://cdn/pic.jpg"
assert bot._draft_photo_url({"photo": ""}) == "" and bot._draft_photo_url({}) == ""
print("✓ file_id идёт в обложку статьи; для Discord и VK превращается в ссылку на файл")

# публикация: в кросспост уходит ссылка на файл, а не сам file_id
reported = []
bot.CHANNEL_ID = -1007000000003
bot._crosspost_and_report = lambda did_, body, photo_urls, *a, **kw: reported.append(photo_urls)
bot.article_flat_text = lambda d_: "плоский текст"
reset()
pub = new_article("UP_BIG")
bot.publish_draft(pub, OWNER)
assert rich and rich[0]["chat"] == bot.CHANNEL_ID, rich
assert rich[0]["images"] == [{"type": "photo", "url": "UP_BIG"}], rich[0]["images"]
assert reported == [["https://api.telegram.org/file/botX/UP_BIG.jpg"]], reported
print("✓ публикация: в канал уходит file_id, в Discord и VK — ссылка на файл")

# если ссылку на файл получить не удалось — кросспост идёт без фото, а не с мусором
bot.tg_file_url = lambda fid_: ""
reported.clear(); reset()
pub2 = new_article("UP_BIG")
bot.publish_draft(pub2, OWNER)
assert reported == [[]], reported
print("✓ ссылку на файл получить не вышло: кросспост без фото, а не с пустой ссылкой")

# видео статьи (ролик из поста X) тоже уходит в Discord и VK — 27.10.2026 эйс
# olgatransborda вышел в ВК одной картинкой, без видео
calls = []
bot._crosspost_and_report = lambda did_, body, photo_urls, *a, **kw: calls.append((photo_urls, a))
bot.tg_file_url = lambda fid_: "https://api.telegram.org/file/botX/%s.jpg" % fid_
reset()
pub3 = new_article("https://cdn/ace.jpg", "https://video.twimg.com/ace.mp4")
bot.publish_draft(pub3, OWNER)
assert calls and calls[0][0] == ["https://cdn/ace.jpg"], calls
assert calls[0][1][-1] == ["https://video.twimg.com/ace.mp4"], calls
assert bot._draft_video_urls({"format": "article", "video": "UP_FILE_ID"}) == [], "file_id видео не ссылка"
assert bot._draft_video_urls({"format": "article", "video": "https://v/1.mp4", "photos": [["u", ""]]}) == []
assert bot._draft_video_urls({"video": "https://v/1.mp4"}) == [], "не статья — видео уходит своим путём"
print("✓ видео статьи уходит в кросспост вместе с обложкой")

# /recross статьи: фото и видео берутся из черновика (photo_file_ids у статьи пуст)
calls.clear(); sent.clear()
bot.update_draft(pub3, published={"chat_id": bot.CHANNEL_ID, "message_ids": [5022], "photo_file_ids": []})
bot.recross_draft(pub3, OWNER)
assert calls and calls[0][0] == ["https://cdn/ace.jpg"] and calls[0][1][-1] == ["https://video.twimg.com/ace.mp4"], calls
print("✓ /recross статьи: с обложкой и видео, а не голым текстом")

print("\nТЕСТ ПРОЙДЕН")
