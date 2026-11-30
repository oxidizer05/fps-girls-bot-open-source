"""Тесты кнопки «🏷 С тегами и ссылками» у своего поста.

Сеть не используется: Bot API и кросспост подменяются заглушками.
Главное здесь:
  • рубрика угадывается по тексту, игра — по названию, #fpsgirls всегда;
  • теги владельца сохраняются и не дублируются;
  • в канал уходит одно фото, в подписи ссылки на канал и сайт, текст экранирован;
  • в Discord и VK уходит markdown (ссылки), в VK теги станут @fpsgirls;
  • «как есть» работает по-старому.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_own_tags.py
"""
import os
import sys
import tempfile

WORK = tempfile.mkdtemp(prefix="own_tags_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402
import crosspost  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

OWNER = bot.OWNER_CHAT_ID
LINKS = "[FPS Girls](https://t.me/fpsgirlschannel) · [fpsgirls.com](https://fpsgirls.com)"
REPIN = ("Бей своих, чтобы чужие боялись 😅😅😅\n\n"
         "Сверху Репин, «Иван Грозный и сын его Иван», 1885. Снизу та же сцена в "
         "Rainbow Six Siege: Caveira и Warden после тимкилла. Автора фан-арта мы не "
         "нашли, если знаете, отметьте его в комментариях.\n\n"
         "Какую картину переделать следующей?")

# ── 1. теги и ссылки ──────────────────────────────────────────────────────────
body, footer = bot.own_post_parts(REPIN)
assert body == REPIN, body
assert footer == LINKS + "\n#art #r6 #fpsgirls", footer

# свой хвостовой тег владельца уходит в футер, не повторяется
body, footer = bot.own_post_parts(REPIN + "\n#R6")
assert body == REPIN, body
assert footer.endswith("\n#art #r6 #fpsgirls"), footer

# своя рубрика владельца главнее угаданной
_, footer = bot.own_post_parts("Картина дня про Valorant\n#mem")
assert footer.endswith("\n#mem #valorant #fpsgirls"), footer

# тег внутри текста остаётся в тексте и в футере не повторяется
body, footer = bot.own_post_parts("Сегодня #R6 в музее: картина Репина")
assert "#R6" in body and footer.endswith("\n#art #fpsgirls"), footer

# ничего не угадали — наш собственный контент
_, footer = bot.own_post_parts("Просто пост про CS2")
assert footer.endswith("\n#originalcontent #cs2 #fpsgirls"), footer

# категория из словаря статей (турнир) тоже рубрика, вторую не добавляем
_, footer = bot.own_post_parts("Турнир по Apex: регистрация открыта, картинка внутри")
assert footer.endswith("\n#tournament #apex #fpsgirls"), footer

# ── 2. HTML для Telegram: текст экранирован, ссылки — ссылками ────────────────
h = bot._own_html("Мы <3 Siege & R6", LINKS + "\n#art #fpsgirls")
assert h.startswith("Мы &lt;3 Siege &amp; R6\n\n"), h
assert '<a href="https://t.me/fpsgirlschannel">FPS Girls</a> · ' \
       '<a href="https://fpsgirls.com">fpsgirls.com</a>\n#art #fpsgirls' in h, h
assert bot._own_caption("x" * 1100, LINKS) == ""            # не влезло — отдельным текстом
assert bot._own_caption("короткий", "") == "короткий"         # без футера — как раньше

# ── 3. кнопка → черновик → публикация ─────────────────────────────────────────
api, cross = [], []


def fake_tg_api(method, **p):
    api.append((method, p))
    if method == "sendPhoto":
        return {"ok": True, "result": {"message_id": 7001,
                                       "photo": [{"file_id": "PUB", "file_size": 5}]}}
    if method == "getChat":
        return {"ok": True, "result": {"username": "fpsgirlschannel"}}
    return {"ok": True, "result": {"message_id": 900}}


bot.tg_api = fake_tg_api
bot.tg_send = lambda chat_id, text, use_html=False: api.append(("tg_send", text)) or [1]
bot.tg_file_url = lambda fid: f"https://file/{fid}.jpg"
bot._crosspost_and_report = lambda did, text, photos, link, chat, markdown=False, *a: \
    cross.append((text, photos, markdown))

src = {"message_id": 70, "chat": {"id": OWNER}, "caption": REPIN + "\n#R6",
       "photo": [{"file_id": "SMALL", "file_size": 1}, {"file_id": "BIG", "file_size": 9}]}
bot.offer_own_post(src)
rows = [b["callback_data"] for r in api[-1][1]["reply_markup"]["inline_keyboard"] for b in r]
assert rows == ["own:d", "own:t", "own:a", "own:n", "own:s"], rows

api.clear()
bot.handle_callback({"id": "c", "from": {"id": OWNER}, "data": "own:t",
                     "message": {"message_id": 71, "chat": {"id": OWNER},
                                 "reply_to_message": src}})
d = bot.load_drafts()[-1]
assert d["own"] is True and d["body"] == REPIN, d
assert d["own_footer"] == LINKS + "\n#art #r6 #fpsgirls", d
control = [p for m, p in api if m == "sendMessage" and "Черновик #" in p.get("text", "")][-1]
assert "Внизу поста будет:\nFPS Girls · fpsgirls.com\n#art #r6 #fpsgirls" in control["text"], \
    control["text"]

api.clear()
bot.publish_draft(d["id"], OWNER)
photo = [p for m, p in api if m == "sendPhoto"]
assert len(photo) == 1 and photo[0]["photo"] == "BIG", api   # одно фото, не альбом
cap = photo[0]["caption"]
assert cap.startswith("Бей своих") and photo[0]["parse_mode"] == "HTML", cap
assert '<a href="https://fpsgirls.com">fpsgirls.com</a>\n#art #r6 #fpsgirls' in cap, cap
text, photos, markdown = cross[-1]
assert markdown is True and photos == ["https://file/PUB.jpg"], cross
assert text == REPIN + "\n\n" + LINKS + "\n#art #r6 #fpsgirls", text

# что именно увидят Discord и VK
assert "[fpsgirls.com](https://fpsgirls.com)" in text            # Discord: ссылка
vk = crosspost.adapt_text_for_vk(article.md_links_to_plain(text))
assert "FPS Girls (https://t.me/fpsgirlschannel) · fpsgirls.com (https://fpsgirls.com)" in vk, vk
assert vk.endswith("#art@fpsgirls #r6@fpsgirls #fpsgirls@fpsgirls"), vk

# беседа VK получает тот же текст
t, ph, _, md = bot._vk_chat_payload(bot.get_draft(d["id"]))
assert t == text and md is True, (t, md)

# ── 4. «как есть» не изменился ────────────────────────────────────────────────
api.clear(); cross.clear()
src2 = dict(src, message_id=80, caption="Набор в команду по CS2\n#CS2")
bot.handle_callback({"id": "c2", "from": {"id": OWNER}, "data": "own:d",
                     "message": {"message_id": 81, "chat": {"id": OWNER},
                                 "reply_to_message": src2}})
d2 = bot.load_drafts()[-1]
assert "own_footer" not in d2 and d2["body"] == "Набор в команду по CS2\n#CS2", d2
api.clear()
bot.publish_draft(d2["id"], OWNER)
cap2 = [p for m, p in api if m == "sendPhoto"][0]["caption"]
assert cap2 == "Набор в команду по CS2\n#CS2", cap2
assert cross[-1][0] == "Набор в команду по CS2\n#CS2" and cross[-1][2] is False, cross

# ── 5. «📄 Статьёй»: первая строка — заголовок, фото — обложка, наш футер ─────
import json  # noqa: E402

bot.draft_chat = lambda: None         # превью статьи — прямо в личку
api.clear(); cross.clear()
src3 = dict(src, message_id=90)
bot.handle_callback({"id": "c3", "from": {"id": OWNER}, "data": "own:a",
                     "message": {"message_id": 91, "chat": {"id": OWNER},
                                 "reply_to_message": src3}})
d3 = bot.load_drafts()[-1]
assert d3["format"] == "article" and d3["photo"] == "BIG", d3
assert d3["title"] == "Бей своих, чтобы чужие боялись 😅😅😅", d3["title"]
assert d3["body"].startswith("Сверху Репин") and "#R6" not in d3["body"], d3["body"]
assert d3["footer"] == LINKS + "\n#art #r6 #fpsgirls", d3
rich = [p for m, p in api if m == "sendRichMessage"]
assert rich, api                                   # превью — статьёй
blocks = json.dumps(rich[-1], ensure_ascii=False)
assert "fpsgirls.com" in blocks and "#news" not in blocks, blocks
assert '"details"' not in blocks, blocks   # свой пост целиком открыт
assert any(m == "editMessageText" and "кнопки под статьёй" in p["text"]
           for m, p in api), api

api.clear()
bot.publish_draft(d3["id"], OWNER)
assert [p for m, p in api if m == "sendRichMessage"], api   # в канал — статьёй
text, photos, markdown = cross[-1]
assert markdown is True and photos == ["https://file/BIG.jpg"], cross
assert text.startswith("**Бей своих, чтобы чужие боялись") and text.endswith(
    LINKS + "\n#art #r6 #fpsgirls"), text

# одна строка без точки — заголовок, под ним только фото
api.clear()
bot.handle_callback({"id": "c4", "from": {"id": OWNER}, "data": "own:a",
                     "message": {"message_id": 93, "chat": {"id": OWNER},
                                 "reply_to_message": dict(src, message_id=92,
                                                          caption="Бей своих")}})
d4 = bot.load_drafts()[-1]
assert d4["format"] == "article" and d4["title"] == "Бей своих" and d4["body"] == "", d4

# «📄 Без заголовка»: весь текст под обложкой, заголовка нет нигде
api.clear(); cross.clear()
bot.draft_chat = lambda: -100777      # превью — в канал черновиков, владельцу ссылка
bot.handle_callback({"id": "c6", "from": {"id": OWNER}, "data": "own:n",
                     "message": {"message_id": 97, "chat": {"id": OWNER},
                                 "reply_to_message": dict(src, message_id=96)}})
bot.draft_chat = lambda: None
d6 = bot.load_drafts()[-1]
assert d6["format"] == "article" and d6["title"] == "" and d6["body"] == REPIN, d6
assert d6["footer"] == LINKS + "\n#art #r6 #fpsgirls", d6
rich = [p for m, p in api if m == "sendRichMessage"][-1]
assert '"heading"' not in json.dumps(rich), rich               # без шапки
assert '"details"' not in json.dumps(rich), rich               # и без «Подробнее»
assert any(m == "tg_send" and p.startswith(f"📝 Черновик #{d6['id']}: Бей своих")
           for m, p in api), api                               # имя — по тексту
api.clear()
bot.publish_draft(d6["id"], OWNER)
assert [p for m, p in api if m == "sendRichMessage"], api
text, photos, markdown = cross[-1]
assert text.startswith("Бей своих") and not text.startswith("**"), text
assert text.endswith(LINKS + "\n#art #r6 #fpsgirls") and photos == ["https://file/BIG.jpg"]

# без текста: без заголовка — можно (только фото и футер), с заголовком — подсказка
api.clear()
bot.handle_callback({"id": "c7", "from": {"id": OWNER}, "data": "own:n",
                     "message": {"message_id": 99, "chat": {"id": OWNER},
                                 "reply_to_message": {"message_id": 98,
                                                      "photo": src["photo"]}}})
d7 = bot.load_drafts()[-1]
assert d7["title"] == "" and d7["body"] == "" and d7["photo"] == "BIG", d7
assert d7["footer"].endswith("#originalcontent #fpsgirls"), d7

# ── 6. шаблон 5: первый и последний абзацы видны, середина под «Подробнее» ──────
def kinds(blocks):
    return [b["type"] for b in blocks]


# сами правила складывания (новости — как раньше)
B = article.build_article_blocks
assert kinds(B("", "A\n\nB\n\nC", fold="ends")) == ["paragraph", "details", "paragraph"]
assert kinds(B("", "A\n\nB", fold="ends")) == ["paragraph", "details"]
assert kinds(B("", "A", fold="ends")) == ["paragraph"]
assert kinds(B("", "A\n\nB\n\nC")) == ["paragraph", "details"]          # новость
assert kinds(B("", "A\n\nB")) == ["paragraph", "paragraph"]             # новость
assert kinds(B("", "A\n\nB\n\nC", fold=False)) == ["paragraph"] * 3     # шаблоны 3–4

api.clear(); cross.clear()
bot.handle_callback({"id": "c8", "from": {"id": OWNER}, "data": "own:s",
                     "message": {"message_id": 101, "chat": {"id": OWNER},
                                 "reply_to_message": dict(src, message_id=100)}})
d8 = bot.load_drafts()[-1]
assert d8["layout"] == "spoiler" and d8["title"] == "" and d8["body"] == REPIN, d8
blocks = [p for m, p in api if m == "sendRichMessage"][-1]["rich_message"]["blocks"]
assert kinds(blocks) == ["photo", "paragraph", "details", "paragraph", "paragraph"], blocks
assert blocks[1]["text"] == ["Бей своих, чтобы чужие боялись 😅😅😅"], blocks[1]
assert "Сверху Репин" in json.dumps(blocks[2], ensure_ascii=False), blocks[2]
assert blocks[3]["text"] == ["Какую картину переделать следующей?"], blocks[3]
assert "fpsgirls.com" in json.dumps(blocks[4], ensure_ascii=False), blocks[4]   # футер
api.clear()
bot.publish_draft(d8["id"], OWNER)                    # в канал — та же вёрстка
pub = [p for m, p in api if m == "sendRichMessage"][-1]["rich_message"]["blocks"]
assert kinds(pub) == kinds(blocks), pub
assert cross[-1][0] == REPIN + "\n\n" + LINKS + "\n#art #r6 #fpsgirls", cross[-1]

# подсказка с шаблонами — под предложением сделать черновик
api.clear()
bot.offer_own_post(dict(src, message_id=102))
legend = api[-1][1]["text"]
assert "5 📄 Статья со спойлером" in legend and "1 📝 Как есть" in legend, legend

# без текста статьи с заголовком не будет — честная подсказка
api.clear()
bot.handle_callback({"id": "c5", "from": {"id": OWNER}, "data": "own:a",
                     "message": {"message_id": 95, "chat": {"id": OWNER},
                                 "reply_to_message": {"message_id": 94,
                                                      "photo": src["photo"]}}})
assert any(m == "tg_send" and "нужен текст" in p for m, p in api), api

print("ТЕСТ ПРОЙДЕН")
