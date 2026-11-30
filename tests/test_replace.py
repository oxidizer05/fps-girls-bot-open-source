"""Тесты /replace: замена картинки в уже опубликованном посте.

Сеть не используется: Bot API, Discord и VK подменяются заглушками.
Главное здесь:
  • до кнопки «✅ Заменить» в канале ничего не меняется;
  • картинка меняется в сообщении с текстом поста, подпись сохраняется;
  • остальные фото поста удаляются, в Discord и VK уходит та же картинка;
  • своя правка не порождает кнопку «Обновить в Discord и VK»;
  • в Discord текст не трогаем, в VK возвращаем текст самой записи;
  • снимок с подписью /replace доходит из главного цикла до обработчика.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_replace.py
"""
import json
import os
import sys
import tempfile

WORK = tempfile.mkdtemp(prefix="replace_test_")
os.environ["DATA_DIR"] = WORK
os.environ["BOT_TOKEN"] = "123:token"   # id бота нужен для проверки прав в канале
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.com/api/webhooks/1/abc"
os.environ["VK_TOKEN"] = "vk"
os.environ["VK_GROUP_ID"] = "555"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crosspost  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

CH = bot.CHANNEL_ID
OWNER = bot.OWNER_CHAT_ID

# ── 1. crosspost: Discord — только вложение, текст не трогаем ─────────────────
patched = []


class _Resp:
    status_code = 200
    text = ""


def fake_patch(url, data=None, files=None, timeout=None, json=None):
    patched.append((url, data, files))
    return _Resp()


real_patch = crosspost.requests.patch
crosspost.requests.patch = fake_patch
crosspost._download = lambda url, timeout=20: b"JPEG"
r = crosspost.replace_photo_in_discord("dm1", "https://file/new.jpg")
assert r["ok"] is True, r
url, data, files = patched[0]
assert url == "https://discord.com/api/webhooks/1/abc/messages/dm1", url
payload = json.loads(data["payload_json"])
assert "content" not in payload, payload          # текст остаётся как был
assert payload["attachments"] == [{"id": 0, "filename": "photo0.jpg"}], payload
assert list(files) == ["files[0]"] and files["files[0]"][1] == b"JPEG", files
crosspost.requests.patch = real_patch

# ── 2. crosspost: VK — новая картинка, текст из самой записи ──────────────────
vk_calls = []


def fake_vk(method, **params):
    vk_calls.append((method, params))
    if method == "wall.getById":
        return {"items": [{"text": "Бей своих #R6@fpsgirls"}]}
    return 1


crosspost._vk = fake_vk
crosspost._vk_upload_photos = lambda group_id, urls: ["photo-555_99"]
r = crosspost.replace_photo_in_vk(77, "https://file/new.jpg")
assert r["ok"] is True and r["attachments"] == ["photo-555_99"], r
edit = [p for m, p in vk_calls if m == "wall.edit"][0]
assert edit["message"] == "Бей своих #R6@fpsgirls", edit
assert edit["attachments"] == "photo-555_99" and edit["post_id"] == 77, edit

# старый ответ ВК (список) тоже понимаем
vk_calls.clear()
crosspost._vk = lambda method, **p: ([{"text": "старый формат"}] if method == "wall.getById"
                                     else vk_calls.append(p))
assert crosspost.replace_photo_in_vk(77, "https://file/new.jpg")["ok"] is True
assert vk_calls[0]["message"] == "старый формат", vk_calls

# картинка не загрузилась — запись не трогаем
vk_calls.clear()
crosspost._vk = fake_vk
crosspost._vk_upload_photos = lambda group_id, urls: []
r = crosspost.replace_photo_in_vk(77, "https://file/new.jpg")
assert r["ok"] is False and not [m for m, _ in vk_calls if m == "wall.edit"], r

# ── дальше бот: Telegram и копии подменяем ────────────────────────────────────
sent = []        # что бот написал владельцу
api = []         # все вызовы Bot API
copies = []      # что ушло в Discord и VK
channel = {}     # сообщения канала: id → как их вернёт пересылка
state = {"edit_ok": True, "rights": {"status": "administrator",
                                      "can_edit_messages": True,
                                      "can_delete_messages": True},
         "cant_delete": set()}


def fake_tg_api(method, **p):
    api.append((method, p))
    if method == "getChat":
        return {"ok": True, "result": {"username": "fpsgirlschannel"}}
    if method == "getChatMember":
        return {"ok": True, "result": state["rights"]}
    if method == "forwardMessage":
        src = channel.get(p["message_id"])
        if not src:
            return {"ok": False, "description": "message to forward not found"}
        return {"ok": True, "result": dict(src, message_id=9000 + p["message_id"])}
    if method == "editMessageMedia":
        return {"ok": state["edit_ok"], "description": "message can't be edited"}
    if method == "deleteMessage":
        return {"ok": p["message_id"] not in state["cant_delete"]}
    return {"ok": True, "result": {"message_id": 1}}


def calls(method, **match):
    return [p for m, p in api if m == method
            and all(p.get(k) == v for k, v in match.items())]


bot.tg_api = fake_tg_api
bot.tg_send = lambda chat_id, text, use_html=False: sent.append(text) or [1]
bot.tg_file_url = lambda file_id: f"https://file/{file_id}.jpg"
crosspost.replace_photo_in_discord = lambda mid, url: (
    copies.append(("discord", mid, url)) or {"ok": True, "why": "", "message_id": mid})
crosspost.replace_photo_in_vk = lambda pid, url: (
    copies.append(("vk", pid, url)) or
    {"ok": True, "why": "", "post_id": pid, "attachments": ["photo-555_99"]})


def reset():
    sent.clear(); api.clear(); copies.clear()


def press(data, msg_id=50):
    bot.handle_callback({"id": "cb", "from": {"id": OWNER}, "data": data,
                         "message": {"chat": {"id": OWNER}, "message_id": msg_id}})


def photo_msg(mid, caption=""):
    return {"message_id": mid, "chat": {"id": OWNER, "type": "private"}, "caption": caption,
            "photo": [{"file_id": "small", "file_size": 10, "width": 90, "height": 40},
                      {"file_id": "NEW", "file_size": 900, "width": 2560, "height": 1195}]}


# ── 3. ссылка или номер поста ─────────────────────────────────────────────────
assert bot._post_id_from_ref("5027") == 5027
assert bot._post_id_from_ref("https://t.me/fpsgirlschannel/5027") == 5027
assert bot._post_id_from_ref("t.me/c/7000000003/5027?single") == 5027
assert bot._post_id_from_ref("пост") is None
m = bot.REPLACE_CAPTION_RE.match("/replace https://t.me/fpsgirlschannel/5027")
assert m and m.group(1) == "https://t.me/fpsgirlschannel/5027"
assert bot.REPLACE_CAPTION_RE.match("/заменить 5027").group(1) == "5027"
assert bot.REPLACE_CAPTION_RE.match("/replace").group(1) is None
assert not bot.REPLACE_CAPTION_RE.match("/replacement 5")

# альбом из двух фото, подпись на первом — как пост 5027
res = {"discord": {"ok": True, "message_id": "dm1"},
       "vk": {"ok": True, "post_id": 77, "attachments": ["photo-555_1", "photo-555_2"]}}
bot.save_cross_entry([5027, 5028], 5027, res)
ents = [{"type": "hashtag", "offset": 34, "length": 3}]
channel[5027] = {"photo": [{"file_id": "old1"}], "media_group_id": "g1",
                 "caption": "Бей своих, чтобы чужие боялись 😅 #R6",
                 "caption_entities": ents}
channel[5028] = {"photo": [{"file_id": "old2"}], "media_group_id": "g1"}

# ── 4. картинка с подписью → только вопрос с кнопками, канал не тронут ────────
reset()
bot.handle_replace_photo(photo_msg(42), "https://t.me/fpsgirlschannel/5027")
offer = calls("sendMessage")[-1]
assert "Остальные картинки этого поста удалятся" in offer["text"], offer
assert "Discord и VK" in offer["text"], offer
assert "Это альбом" in offer["text"], offer      # одиночным фото он уже не станет
buttons = offer["reply_markup"]["inline_keyboard"][0]
assert [b["callback_data"] for b in buttons] == ["rpl:42", "rplx:42"], buttons
assert not calls("editMessageMedia") and not calls("deleteMessage", chat_id=CH)

# ── 5. «✅ Заменить»: картинка, подпись, лишнее фото, копии, карта ────────────
reset()
press("rpl:42")
edit = calls("editMessageMedia")[0]
assert edit["chat_id"] == CH and edit["message_id"] == 5027, edit
assert edit["media"]["media"] == "NEW", edit                 # самый крупный размер
assert edit["media"]["caption"] == channel[5027]["caption"], edit
assert edit["media"]["caption_entities"] == ents, edit
assert [p["message_id"] for p in calls("deleteMessage", chat_id=CH)] == [5028]
# пересланные служебные копии убраны из лички
assert sorted(p["message_id"] for p in calls("deleteMessage", chat_id=OWNER)) == [14027, 14028]
assert ("discord", "dm1", "https://file/NEW.jpg") in copies, copies
assert ("vk", 77, "https://file/NEW.jpg") in copies, copies
entry = bot.load_crossmap()["5027"]
assert entry["tg_ids"] == [5027], entry
assert entry["vk_attachments"] == ["photo-555_99"], entry   # /sync не вернёт старые
# по старой ссылке на удалённое фото пост всё равно находится (так было с 5026/5027)
assert entry["gone_ids"] == [5028], entry
assert bot._replace_target("https://t.me/fpsgirlschannel/5028")[0] == "5027"
assert any("✅ Telegram: картинка заменена" in s for s in sent), sent
assert any("Удалил лишние картинки поста: 1" in s for s in sent), sent
assert any(s.startswith("🔁 Discord ✅, VK ✅") for s in sent), sent

reset()
bot.handle_replace_photo(photo_msg(52), "5028")
offer = calls("sendMessage")[-1]
assert "fpsgirlschannel/5027" in offer["text"], offer        # ссылка на живой пост
assert "удалятся" not in offer["text"], offer                # удалять уже нечего
bot._replace_offers.pop("52", None)
reset()
bot.process_message(OWNER, "/replace 5028")
assert any("fpsgirlschannel/5027" in s for s in sent), sent
bot.process_message(OWNER, "/cancel")

# своя правка канала не просит «Обновить в Discord и VK»
reset()
bot.handle_channel_edit({"chat": {"id": CH}, "message_id": 5027,
                         "caption": channel[5027]["caption"]})
assert not calls("sendMessage"), api
assert "pending_edit" not in bot.load_crossmap()["5027"]

# ── 6. второе нажатие и отмена ничего не делают ───────────────────────────────
reset()
press("rpl:42")
assert not calls("editMessageMedia"), api
assert "устарела" in calls("editMessageText")[0]["text"]

reset()
bot.handle_replace_photo(photo_msg(43), "5027")
press("rplx:43")
press("rpl:43")
assert not calls("editMessageMedia"), api
assert "Отменил" in calls("editMessageText")[0]["text"]

# ── 7. неизвестный пост и пост без картинки ───────────────────────────────────
reset()
bot.handle_replace_photo(photo_msg(44), "4242")
assert any("Пост 4242 я не знаю" in s for s in sent), sent
assert not calls("sendMessage"), api

bot.save_cross_entry([7000], 7000, res)
channel[7000] = {"text": "просто текст"}
reset()
bot.handle_replace_photo(photo_msg(45), "7000")
press("rpl:45")
assert not calls("editMessageMedia") and not copies, api
assert any("нет обычной картинки" in s for s in sent), sent

# пост не читается (удалён или пересылка запрещена) — ничего не трогаем
bot.save_cross_entry([7100], 7100, res)
reset()
bot.handle_replace_photo(photo_msg(51), "7100")
press("rpl:51")
assert not calls("editMessageMedia") and not copies, api
assert any("Не смог прочитать этот пост" in s for s in sent), sent

# ── 8. Telegram отказал — ничего не удаляем и копии не трогаем ────────────────
bot.save_cross_entry([6000, 6001], 6000, res)
channel[6000] = {"photo": [{"file_id": "a"}], "caption": "текст"}
channel[6001] = {"photo": [{"file_id": "b"}]}
state["edit_ok"] = False
reset()
bot.handle_replace_photo(photo_msg(46), "6000")
press("rpl:46")
assert not calls("deleteMessage", chat_id=CH) and not copies, (api, copies)
assert any("не дал поменять" in s for s in sent), sent
assert bot.load_crossmap()["6000"]["tg_ids"] == [6000, 6001]
state["edit_ok"] = True

# ── 9. удалить не вышло (старше 48 ч) — говорим честно, в карте фото остаётся ─
state["cant_delete"] = {6001}
reset()
bot.handle_replace_photo(photo_msg(47), "6000")
press("rpl:47")
assert any("Не смог удалить ещё 1" in s for s in sent), sent
assert bot.load_crossmap()["6000"]["tg_ids"] == [6000, 6001]
state["cant_delete"] = set()

# ── 10. нет права менять чужие посты: отказ сразу, свой пост — можно ──────────
state["rights"] = {"status": "administrator", "can_edit_messages": False,
                   "can_delete_messages": False}
bot.save_cross_entry([8000], 8000, res)
channel[8000] = {"photo": [{"file_id": "c"}]}
reset()
bot.handle_replace_photo(photo_msg(48), "8000")
assert any("нет права менять чужие публикации" in s for s in sent), sent
assert not calls("sendMessage"), api
bot._own_posts.add(8000)
reset()
bot.handle_replace_photo(photo_msg(49), "8000")
offer = calls("sendMessage")[-1]
assert "rpl:49" in json.dumps(offer["reply_markup"]), api
assert "альбом" not in offer["text"], offer      # обычное фото — без предупреждения

# ── 11. по шагам: /replace N, потом картинка; /cancel снимает ожидание ────────
reset()
bot.process_message(OWNER, "/replace 5027")
assert bot._pending_replace.get(OWNER) == "5027", bot._pending_replace
bot.process_message(OWNER, "вот")
assert any("Жду картинку" in s for s in sent), sent
bot.process_message(OWNER, "/cancel")
assert OWNER not in bot._pending_replace
reset()
bot.process_message(OWNER, "/replace")
assert any("Замена картинки" in s for s in sent), sent
assert OWNER not in bot._pending_replace

# ── 12. главный цикл: снимок с подписью и снимок после /replace N ─────────────


class _InlinePool:
    def submit(self, fn):
        fn()


got = []
bot.handle_replace_photo = lambda msg, ref: got.append((msg["message_id"], ref))
bot.snapshot_subscribers = lambda: None
bot.maybe_export_growth = lambda: None
bot.maybe_run_daily_brief = lambda: None
bot.maybe_run_weekly_rating = lambda: None
bot.due_scheduled_drafts = lambda now=None: []
bot.offer_own_post = lambda msg: got.append(("own", msg["message_id"]))
bot._submit = lambda pool, fn, *a: fn(*a)   # задачи выполняем сразу, без потоков
batch = []


def _fake_updates(offset=None, timeout=30):
    if batch:
        return batch.pop()
    raise KeyboardInterrupt


bot.tg_get_updates = _fake_updates


def step(msg):
    batch[:] = [[{"update_id": 1, "message": msg}]]
    try:
        bot._run_loop(None, {}, _InlinePool(), _InlinePool())
    except KeyboardInterrupt:
        pass


bot._pending_replace.clear()
step(photo_msg(60, "/replace 5027"))
assert got == [(60, "5027")], got

bot._pending_replace[OWNER] = "5027"                 # сначала был /replace 5027
step(photo_msg(61))
assert got[-1] == (61, "5027") and OWNER not in bot._pending_replace, got

step(photo_msg(62))
assert got[-1] == ("own", 62), got   # без /replace фото идёт своей дорогой

# файлом вместо фото — подсказка, а не молчание
got.clear(); reset()
step({"message_id": 63, "chat": {"id": OWNER, "type": "private"},
      "caption": "/replace 5027", "document": {"mime_type": "image/png", "file_id": "D"}})
assert not got and any("как фото" in s for s in sent), (got, sent)

print("ТЕСТ ПРОЙДЕН")
