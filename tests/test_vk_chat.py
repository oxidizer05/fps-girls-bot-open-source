"""Тест кнопки «📌 В беседу VK» и своего поста «как есть».

27.10.2026 владелец попросил автоматизировать практичные новости (набор в
команду и т.п.) для канала сообщества ВК. API к каналам у ВК нет, поэтому пост
уходит сообщением в беседу сообщества (messages.send ключом сообщества).
Проверяем:
  - send_to_vk_chat: без ключа — пропуск; фото грузятся через сервер
    сообщений, теги #News → #News@fpsgirls, ссылки разворачиваются, длинный
    текст режется, вложения только у первого куска, без превью ссылок;
  - видео: если беседа не принимает его, сообщение уходит без видео;
  - кнопка есть под черновиком и после публикации; повторное нажатие
    спрашивает подтверждение, а «да, ещё раз» отправляет;
  - свой текст → кнопка «В черновики как есть» (ответом на сообщение),
    нажатие делает черновик с самым крупным фото и кнопками;
  - фото владельца (file_id) не отсеивается проверкой ссылки, подпись своего
    поста идёт как есть — «#CS2» не превращается в заголовок.
Сеть, Telegram и ВК подменены заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_vk_chat.py
"""
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="vkchat_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
for k in ("VK_COMMUNITY_TOKEN", "VK_CHAT_PEER_ID", "VK_TOKEN", "VK_GROUP_ID"):
    os.environ.pop(k, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crosspost  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

OWNER = bot.OWNER_CHAT_ID

# ── 1. send_to_vk_chat ────────────────────────────────────────────────────────
r = crosspost.send_to_vk_chat("текст")
assert r["ok"] is None and "VK_COMMUNITY_TOKEN" in r["why"], r
print("✓ без ключа сообщества — пропуск, а не ошибка")

os.environ["VK_COMMUNITY_TOKEN"] = "group-key"
vk_calls, uploads = [], []
fail_video = [False]


class Resp:
    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d


def fake_post(url, data=None, files=None, timeout=None):
    if files:
        uploads.append(url)
        return Resp({"photo": "PH", "server": 1, "hash": "h"})
    method = url.rsplit("/", 1)[-1]
    vk_calls.append((method, dict(data)))
    assert data["access_token"] == "group-key", "в беседу — только ключом сообщества"
    if method == "photos.getMessagesUploadServer":
        return Resp({"response": {"upload_url": "https://up.vk/1"}})
    if method == "photos.saveMessagesPhoto":
        return Resp({"response": [{"owner_id": -178815317, "id": 55, "access_key": "k1"}]})
    if method == "messages.send":
        if fail_video[0] and "video" in data.get("attachment", ""):
            return Resp({"error": {"error_code": 100, "error_msg": "bad attachment"}})
        return Resp({"response": 1000 + len(vk_calls)})
    raise AssertionError(f"неожиданный метод {method}")


crosspost.requests.post = fake_post
crosspost._download = lambda url, timeout=20: b"img"

long_body = "Абзац.\n" * 700  # ~4900 символов — два сообщения
r = crosspost.send_to_vk_chat("**Набор** в [Mitsuki](https://t.me/x)\n#News\n" + long_body,
                              ["https://a/1.jpg"], markdown=True)
assert r["ok"] is True and len(r["message_ids"]) == 2, r
sends = [p for m, p in vk_calls if m == "messages.send"]
assert len(sends) == 2, sends
first, second = sends
assert first["peer_id"] == "2000000001", first
assert first["attachment"] == "photo-178815317_55_k1", first
assert "attachment" not in second, "вложения — только у первого сообщения"
assert first["dont_parse_links"] == 1 and first["random_id"] != second["random_id"], first
assert first["message"].startswith("Набор в Mitsuki (https://t.me/x)"), first["message"][:80]
assert "#News@fpsgirls" in first["message"], "тег сообщества как на стене"
assert all(len(p["message"]) <= crosspost.VK_MESSAGE_LIMIT for p in sends)
print("✓ фото через сервер сообщений, ссылки и теги как на стене, длинный текст — частями")

# беседа не приняла видео → то же сообщение без видео
vk_calls.clear()
os.environ["VK_TOKEN"], os.environ["VK_GROUP_ID"] = "user-token", "178815317"
crosspost._vk_upload_video = lambda gid, url, title: "video-178815317_9"
fail_video[0] = True
r = crosspost.send_to_vk_chat("Эйс", [], ["https://v/1.mp4"])
fail_video[0] = False
sends = [p for m, p in vk_calls if m == "messages.send"]
assert r["ok"] is True and r["video_dropped"] is True, r
assert "attachment" not in sends[-1] and sends[-1]["message"] == "Эйс", sends
os.environ.pop("VK_TOKEN"); os.environ.pop("VK_GROUP_ID")
print("✓ видео не принято — сообщение уходит без него, владелец узнает")

# ── 2. кнопка под черновиком ──────────────────────────────────────────────────
sent, api, chat = [], [], []
bot.tg_send = lambda chat_id, text, use_html=False: sent.append(text) or [1]
bot.tg_api = lambda method, **p: api.append((method, p)) or {"ok": True, "result": {"message_id": 777}}
bot.tg_file_url = lambda fid: f"https://api.telegram.org/file/botX/{fid}.jpg"
bot.crosspost.send_to_vk_chat = lambda text, photos=(), videos=(), markdown=False: (
    chat.append({"text": text, "photos": list(photos), "videos": list(videos),
                 "markdown": markdown}) or
    {"ok": True, "why": "", "message_ids": [5], "video_dropped": False})


def cbs(kb):
    return [b["callback_data"] for row in kb["inline_keyboard"] for b in row]


did = bot.add_draft("Регистрация на кубок", "Открыта регистрация", format="article",
                    source_url="https://a.gg/1", tags=["cs2"],
                    photo="https://a.gg/cover.jpg", video="https://a.gg/v.mp4")
bot.update_draft(did, control_chat=OWNER, control_message=700)
assert f"vkc:{did}" in cbs(bot.draft_keyboard(did)), cbs(bot.draft_keyboard(did))

bot.handle_callback({"id": "c1", "from": {"id": OWNER},
                     "message": {"message_id": 700, "chat": {"id": OWNER}},
                     "data": f"vkc:{did}"})
assert len(chat) == 1 and chat[0]["markdown"] is True, chat
assert chat[0]["photos"] == ["https://a.gg/cover.jpg"], chat
assert chat[0]["videos"] == ["https://a.gg/v.mp4"], chat
assert "Открыта регистрация" in chat[0]["text"], chat
assert bot.get_draft(did).get("vk_chat"), "отметка, что уже в беседе"
assert any("отправлен в беседу VK" in t for t in sent), sent
redraw = [p for m, p in api if m == "editMessageReplyMarkup"][-1]
labels = [b["text"] for row in redraw["reply_markup"]["inline_keyboard"] for b in row]
assert "📌 Уже в беседе VK" in labels, labels
print("✓ кнопка под черновиком отправляет статью с обложкой и видео, подпись меняется")

# повторное нажатие — сначала вопрос
api.clear()
bot.send_draft_to_vk_chat(did, OWNER)
assert len(chat) == 1, "без подтверждения второй раз не шлём"
ask = [p for m, p in api if m == "sendMessage"][-1]
assert cbs(ask["reply_markup"]) == [f"vkc2:{did}"], ask
bot.handle_callback({"id": "c2", "from": {"id": OWNER},
                     "message": {"message_id": 701, "chat": {"id": OWNER}},
                     "data": f"vkc2:{did}"})
assert len(chat) == 2, chat
print("✓ повторно — только после «Да, ещё раз»")

# без ключа — понятное сообщение, а не тишина
os.environ.pop("VK_COMMUNITY_TOKEN")
sent.clear()
bot.send_draft_to_vk_chat(did, OWNER, force=True)
assert len(chat) == 2 and any("VK_COMMUNITY_TOKEN" in t for t in sent), sent
os.environ["VK_COMMUNITY_TOKEN"] = "group-key"

# после публикации кнопка остаётся рядом с «Обновить»
pub = bot.add_draft("Пост", "Текст")
bot.update_draft(pub, control_chat=OWNER, control_message=702)
api.clear()
bot._set_sync_control(bot.get_draft(pub), "4242")
kb = [p for m, p in api if m == "editMessageReplyMarkup"][-1]["reply_markup"]
assert cbs(kb) == ["sync:4242", f"vkc:{pub}"], cbs(kb)
print("✓ после публикации: «Обновить в Discord и VK» и «В беседу VK»")

# ── 3. свой пост как есть ─────────────────────────────────────────────────────
api.clear()
bot.process_message(OWNER, "В команду Mitsuki требуется +2\n#CS2", message_id=55)
offer = [p for m, p in api if m == "sendMessage"][-1]
assert offer["reply_parameters"] == {"message_id": 55}, offer
assert cbs(offer["reply_markup"]) == ["own:d", "own:t", "own:a", "own:n", "own:s"], offer
# Без message_id бот показывает подсказку с отдельными командами.
api.clear()
bot.process_message(OWNER, "просто текст")
hint = [p for m, p in api if m == "sendMessage"][-1]
assert "/newslink" in hint["text"] and "reply_markup" not in hint, hint

src = {"message_id": 56, "chat": {"id": OWNER},
       "caption": "В женскую команду по CS «Mitsuki» требуется +2 девушки\n#CS2",
       "photo": [{"file_id": "SMALL", "file_size": 10},
                 {"file_id": "BIG", "file_size": 900}]}
api.clear()
bot.offer_own_post(src)
assert cbs([p for m, p in api if m == "sendMessage"][-1]["reply_markup"]) == \
    ["own:d", "own:t", "own:a", "own:n", "own:s"]
cb = {"id": "c3", "from": {"id": OWNER},
      "message": {"message_id": 800, "chat": {"id": OWNER}, "reply_to_message": src},
      "data": "own:d"}
before = len(bot.load_drafts())
bot.handle_callback(cb)
bot.handle_callback(cb)  # двойное нажатие не делает второй черновик
drafts = bot.load_drafts()
assert len(drafts) == before + 1, len(drafts)
own = drafts[-1]
assert own["own"] is True and own["photos"] == [["BIG", ""]], own
assert own["body"].startswith("В женскую команду"), own
control = [p for m, p in api if m == "sendMessage" and "Черновик #" in p.get("text", "")][-1]
assert f"vkc:{own['id']}" in cbs(control["reply_markup"]), control
assert any(m == "editMessageText" and "черновик #" in p["text"] for m, p in api), api
print("✓ свой текст и фото → «В черновики как есть» → черновик с кнопками")

# фото альбома без подписи — молчим, предложение придёт к фото с подписью
api.clear()
bot.offer_own_post({"message_id": 57, "media_group_id": "g", "photo": src["photo"]})
assert not api, api

# беседа получает file_id как ссылку Telegram
chat.clear()
bot.send_draft_to_vk_chat(own["id"], OWNER)
assert chat[0]["photos"] == ["https://api.telegram.org/file/botX/BIG.jpg"], chat
assert chat[0]["markdown"] is False and "#CS2" in chat[0]["text"], chat

# публикация своего поста: file_id не отсеивается, подпись как есть
checked = []
bot.url_is_image = lambda url: checked.append(url) or False
bot.CHANNEL_ID = -100500
api.clear()
bot.tg_send_media_group(-100500, [("BIG", "")], bot._plain_caption(own["body"]))
photo = [p for m, p in api if m == "sendPhoto"][-1]
assert photo["photo"] == "BIG" and not checked, (photo, checked)
assert photo["caption"].endswith("#CS2") and "<b>" not in photo["caption"], photo["caption"]
assert bot._plain_caption("a <b> & c") == "a &lt;b&gt; &amp; c"
print("✓ фото владельца публикуется по file_id, «#CS2» остаётся хештегом")

print("\nТЕСТ ПРОЙДЕН")
