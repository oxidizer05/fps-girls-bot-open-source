"""Тесты синхронизации правок: карта копий, приём правки, кнопка «Обновить».

Сеть не используется: правка Discord/VK подменяется заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_sync.py
"""
import os
import sys
import tempfile

WORK = tempfile.mkdtemp(prefix="sync_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crosspost  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

CHAT = -1007000000003
sent = []  # что бот сказал владельцу
edits = []  # какие правки ушли в Discord/VK

bot.tg_send = lambda chat_id, text, use_html=False: sent.append(text) or [1]
bot.tg_api = lambda method, **params: {"ok": True, "result": {"message_id": 1}}


def fake_discord_edit(message_id, text, entities=(), markdown=False):
    edits.append(("discord", message_id, text))
    return {"ok": True, "why": "", "message_id": message_id}


def fake_vk_edit(post_id, text, attachments=(), entities=(), markdown=False):
    edits.append(("vk", post_id, text, list(attachments)))
    return {"ok": True, "why": "", "post_id": post_id}


crosspost.edit_in_discord = fake_discord_edit
crosspost.edit_in_vk = fake_vk_edit

# ── 1. карта копий: сохранение и поиск по любому сообщению поста ───────────────
res = {"discord": {"ok": True, "why": "", "message_id": "dm1"},
       "vk": {"ok": True, "why": "", "post_id": 77, "attachments": ["photo1_2"]}}
bot.save_cross_entry([500, 501], 501, res, draft_id=3, markdown=True)

key, entry = bot.find_cross_entry(501)
assert key == "500", key                      # ключ — первое сообщение поста
assert entry["draft_id"] == 3
assert entry["vk_attachments"] == ["photo1_2"]
assert bot.find_cross_entry(500)[0] == "500"
assert bot.find_cross_entry(999) == (None, None)

# ── 2. без правки синхронизировать нечего ─────────────────────────────────────
sent.clear(); edits.clear()
bot.sync_post("500", CHAT)
assert not edits, edits
assert any("Правок этого поста я не видел" in s for s in sent), sent

# ── 3. правка запоминается, но копии сами не меняются ─────────────────────────
sent.clear(); edits.clear()
bot.handle_channel_edit({"chat": {"id": CHAT}, "message_id": 501,
                         "text": "Исправленный текст", "entities": []})
assert not edits, "правка не должна применяться без кнопки"
assert bot.load_crossmap()["500"]["pending_edit"]["text"] == "Исправленный текст"

# ── 4. по кнопке правка уходит в обе копии, вложения VK сохраняются ───────────
sent.clear(); edits.clear()
bot.sync_post("500", CHAT)
assert ("discord", "dm1", "Исправленный текст") in edits, edits
assert ("vk", 77, "Исправленный текст", ["photo1_2"]) in edits, edits
# после успешной синхронизации правка считается перенесённой
assert "pending_edit" not in bot.load_crossmap()["500"]

# повторное нажатие уже ничего не отправляет
sent.clear(); edits.clear()
bot.sync_post("500", CHAT)
assert not edits, edits

# ── 5. правка НЕ того сообщения (подпись под фото) не ломает текст копий ──────
sent.clear(); edits.clear()
bot.handle_channel_edit({"chat": {"id": CHAT}, "message_id": 500,
                         "text": "подпись под фото", "entities": []})
bot.sync_post("500", CHAT)
assert not edits, edits
assert any("не то сообщение" in s for s in sent), sent

# ── 6. пустой текст правки (пост без текста) — честный отказ ──────────────────
sent.clear(); edits.clear()
bot.handle_channel_edit({"chat": {"id": CHAT}, "message_id": 501,
                         "text": "", "entities": []})
bot.sync_post("500", CHAT)
assert not edits, edits
assert any("не отдал текст" in s for s in sent), sent

# ── 7. правка чужого поста и неизвестного поста игнорируются ──────────────────
sent.clear(); edits.clear()
bot.handle_channel_edit({"chat": {"id": -100999}, "message_id": 501, "text": "чужой"})
bot.handle_channel_edit({"chat": {"id": CHAT}, "message_id": 4242, "text": "неизвестный"})
assert not edits, edits

# ── 8. /sync без номера обновляет всё, где есть правки ────────────────────────
sent.clear(); edits.clear()
bot.save_cross_entry([600], 600, res, draft_id=4)
bot.handle_channel_edit({"chat": {"id": CHAT}, "message_id": 600,
                         "text": "Второй пост поправлен", "entities": []})
bot.handle_sync_command("", CHAT)
assert ("discord", "dm1", "Второй пост поправлен") in edits, edits

sent.clear(); edits.clear()
bot.handle_sync_command("", CHAT)
assert any("Нет постов с правками" in s for s in sent), sent

# ── 9. ретенция карты: не растёт бесконечно ───────────────────────────────────
for i in range(1, 260):
    bot.save_cross_entry([10000 + i], 10000 + i, res)
assert len(bot.load_crossmap()) <= 200, len(bot.load_crossmap())

print("ТЕСТ ПРОЙДЕН")
