"""Тесты логики черновиков: хранилище, конкурентность, публикация.

Telegram и Claude не вызываются — проверяется только логика файла и локов.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_drafts.py
"""
import os
import sys
import tempfile
import threading

WORK = tempfile.mkdtemp(prefix="drafts_test_")
os.environ["DATA_DIR"] = WORK
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fps_girls_bot as bot  # noqa: E402

assert bot.DRAFTS_PATH.startswith(WORK), bot.DRAFTS_PATH

# 1. пустое хранилище
assert bot.load_drafts() == []

# 2. создание и чтение
did = bot.add_draft("новости", "Текст поста про VCT", [("http://a/1.jpg", "подпись")])
d = bot.get_draft(did)
assert did == 1 and d["title"] == "новости"
assert d["photos"] == [["http://a/1.jpg", "подпись"]]

# 3. правка не ломает остальные поля
bot.update_draft(did, body="Переписанный текст")
assert bot.get_draft(did)["body"] == "Переписанный текст"
assert bot.get_draft(did)["title"] == "новости"

# 4. атомарный захват: второе нажатие «Опубликовать» получает отказ
got, err = bot.claim_draft(did)
assert got and not err
again, err2 = bot.claim_draft(did)
assert again is None and "уже публикуется" in err2, err2

# 5. зависший флаг publishing снимается при старте (бот упал посреди публикации)
bot._restore_own_posts()
assert bot.get_draft(did).get("publishing") is False
ok, err3 = bot.claim_draft(did)
assert ok and not err3, err3
bot._release_draft(did)

# 6. пометка публикации + пропуск своих постов в кросспосте
bot.update_draft(did, published={"chat_id": -1007000000003, "message_ids": [55, 56],
                                 "photo_file_ids": ["AgAC-file-id"], "at": "24.07 12:00"})
bot._own_posts.clear()
bot._restore_own_posts()
assert 55 in bot._own_posts and 56 in bot._own_posts
assert bot._channel_post_ok({"chat": {"id": -1007000000003}, "message_id": 55}) is False, \
    "свой пост должен пропускаться"
assert bot._channel_post_ok({"chat": {"id": -1007000000003}, "message_id": 999}) is True, \
    "чужой пост канала должен кросспоститься"

# 7. опубликованный черновик повторно не публикуется и не переписывается
blocked, err4 = bot.claim_draft(did)
assert blocked is None and "уже опубликован" in err4, err4

# 8. одновременное создание из разных потоков — без потерь и дублей id
def worker(n):
    for i in range(5):
        bot.add_draft(f"поток{n}", f"тело {n}-{i}")


threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
drafts = bot.load_drafts()
ids = [x["id"] for x in drafts]
assert len(ids) == len(set(ids)), f"дубли id: {ids}"
assert len(drafts) == 21, f"ожидал 21 черновик, получил {len(drafts)}"

# 9. сообщения об ошибках сбора не должны становиться черновиками
assert bot._is_failure_text("😔 Не удалось получить новости. Попробуй позже.")
assert bot._is_failure_text("❌ Ошибка: таймаут")
assert not bot._is_failure_text("VCT Game Changers: расписание плей-офф. " * 20)
assert not bot._is_failure_text("Итоги недели: три матча, два апсета")

# 9b. публикация с фото: в канал уходит ОДИН пост — карусель с подписью
sent_api, sent_text, albums = [], [], []
bot.tg_api = lambda method, **params: (sent_api.append((method, params))
                                       or {"ok": True, "result": {"message_id": 500}})
bot.tg_send = lambda chat_id, text, use_html=False: sent_text.append(str(text)) or [501]
bot.tg_send_media_group = lambda chat_id, photos, caption="": (
    albums.append((chat_id, len(photos), caption)) or [{"message_id": 600},
                                                       {"message_id": 601}])
bot._photo_file_ids = lambda sent: ["file-1"]
bot.tg_file_url = lambda file_id: "https://api.telegram.org/file/x.jpg"
bot.crosspost_published = lambda *a, **kw: None
bot._run_crosspost = lambda fn, *a: None

art_id = bot.add_draft("арты", "Подборка артов по CS2 #CS2",
                       [("http://a/1.jpg", "автор 1"), ("http://a/2.jpg", "автор 2")])
bot.publish_draft(art_id, 123456789)

assert len(albums) == 1, albums
assert albums[0][0] == -1007000000003 and albums[0][1] == 2, albums
assert "Подборка артов" in albums[0][2], albums          # текст в подписи альбома
# отдельного текстового поста в канал больше нет
assert not any("Подборка артов" in t for t in sent_text), sent_text
published = bot.get_draft(art_id)["published"]
assert published["message_ids"] == [600, 601], published
# свой пост бот сам пишет в статистику: channel_post на него не придёт
rec = bot.load_stats()["posts"]["600"]
assert rec["draft_id"] == art_id and rec["has_media"] and rec["title"] == "арты", rec

# 9c. публикация статьи-галереи: одна статья, все картинки в кросспост
rich_calls = []
bot.send_rich_article = lambda chat_id, title, body, footer=None, images=(), \
    reply_markup=None, gallery=False, video_clips=(), files=None: (
        rich_calls.append((chat_id, title, footer, list(images), gallery))
        or (700, "article"))
crossed = []
bot.crosspost_published = lambda did, text, photos=(), markdown=False, **kw: \
    crossed.append((text, list(photos)))

gal_id = bot.add_draft("Свежая порция артов", "Художники сделали 8 работ",
                       [("http://a/1.jpg", "автор 1"), ("http://a/2.jpg", "автор 2")],
                       format="article", gallery=True,
                       footer="[FPS Girls](https://t.me/fpsgirlschannel)\n\n#art")
albums.clear()
bot.publish_draft(gal_id, 123456789)

assert len(rich_calls) == 1, rich_calls
chat, title, footer, images, gallery = rich_calls[0]
assert chat == -1007000000003 and title == "Свежая порция артов"
# старые черновики хранят gallery=True — это карусель
assert gallery == "carousel", gallery
# футер подборки — тот, что посчитан при создании: без «Источника»
assert footer and "Источник" not in footer and "#art" in footer, footer
# в Discord и VK уходит тот же футер, а не пересобранный с «Источником»
flat = bot.article_flat_text(bot.get_draft(gal_id))
assert "Источник" not in flat and "#art" in flat, flat
# обе картинки внутри статьи, а не альбомом рядом
assert [i["url"] for i in images] == ["http://a/1.jpg", "http://a/2.jpg"], images
assert not albums, "статья не должна дублироваться альбомом"

# 10. битый файл не притворяется пустым молча
with open(bot.DRAFTS_PATH, "w", encoding="utf-8") as f:
    f.write('[{"id": 1, "body": "обрез')
assert bot.load_drafts() == []

# 11. ретенция: держим последние 50
for i in range(60):
    bot.add_draft("шум", f"тело {i}")
assert len(bot.load_drafts()) == 50, len(bot.load_drafts())



# ── ПРЕСЕТ ВЁРСТКИ ПОДБОРОК (19.08.2026) ────────────────────────────────────
# /gallery закрепляет вёрстку. По умолчанию auto — прежнее поведение.

one_author = [("http://a/1.jpg", '🎨 раз\n📌 <a href="https://da.com/u/artist/1">DA</a>'),
              ("http://a/2.jpg", '🎨 два\n📌 <a href="https://da.com/u/artist/2">DA</a>')]
many_authors = [("http://a/1.jpg", '🎨 раз\n📌 <a href="https://da.com/u/one/1">DA</a>'),
                ("http://a/2.jpg", '🎨 два\n📌 <a href="https://pin.com/u/two/2">Pin</a>')]

s = bot.load_settings(); s["gallery_preset"] = "auto"; bot.save_settings(s)
assert bot.gallery_mode(one_author) == "carousel", "один автор → карусель"
assert bot.gallery_mode(many_authors) == "separate", "много авторов → спойлер"
assert bot.gallery_limit() == 8, "у прежних вёрсток лимит не менялся"

# закреплённый пресет важнее автоопределения
s = bot.load_settings(); s["gallery_preset"] = "sources"; bot.save_settings(s)
assert bot.gallery_mode(one_author) == "sources", "выбор владельца главнее"
assert bot.gallery_mode(many_authors) == "sources"
# у этого пресета карусель вместительнее: Telegram держит до 50 фото
assert bot.gallery_limit() == bot.GALLERY_MAX > 10, bot.gallery_limit()

# подписи картинок нужны И «separate», И «sources» (из них строится список),
# а у «carousel» их нет — автор один и назван в футере
imgs = bot._photos_to_images(many_authors, captions=True)
assert all(i["caption"] for i in imgs), imgs
imgs_off = bot._photos_to_images(many_authors, captions=False)
assert all(i["caption"] == "" for i in imgs_off), imgs_off

# команда /gallery переключает и показывает текущий выбор
said_g = []
bot.tg_send = lambda chat_id, text, use_html=False: said_g.append(str(text)) or [1]
bot.handle_gallery_command("carousel", 123456789)
assert bot.gallery_preset() == "carousel", bot.gallery_preset()
bot.handle_gallery_command("источники", 123456789)     # русский алиас
assert bot.gallery_preset() == "sources", bot.gallery_preset()
said_g.clear()
bot.handle_gallery_command("", 123456789)              # без аргумента — справка
assert any("сейчас" in t.lower() for t in said_g), said_g
said_g.clear()
bot.handle_gallery_command("ерунда", 123456789)        # мусор не ломает настройку
assert bot.gallery_preset() == "sources", "непонятный аргумент не должен менять выбор"

s = bot.load_settings(); s["gallery_preset"] = "auto"; bot.save_settings(s)

print("ТЕСТ ПРОЙДЕН")
