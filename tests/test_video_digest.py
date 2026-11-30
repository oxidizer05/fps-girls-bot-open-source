"""Тесты дайджеста клипов как статьи с РЕАЛЬНЫМ видео (18.08.2026).

Контекст: владелец пожаловался, что дайджест клипов приходит обычным текстом
(а не статьёй) и все видео — ссылками на сторонние сайты. Разобрано живыми
запросами к Apify и Telegram (без угадывания, как требует CLAUDE.md):
  - X (altimis/scweet) не отдаёт вообще никакой прямой ссылки на видео;
  - Instagram даёт videoUrl, но CDN отвечает 403 на любой сторонний запрос
    (проверено и с этого компа, и с самого Railway);
  - YouTube нельзя скачивать (нарушение ToS);
  - TikTok — единственный источник, где актор МОЖЕТ отдать реальный mp4
    (платный add-on shouldDownloadVideos, ~$0.001/видео), но файл лежит в
    приватном KV-store Apify — Telegram по ссылке его не заберёт;
  - зато sendRichMessage ПРИНИМАЕТ видео ЗАГРУЖЕННЫМ ФАЙЛОМ через
    multipart + attach://, что подтверждено живым тестовым постом в канал
    черновиков (удалён сразу после проверки) — оба механизма: загрузка
    файла И повторное использование готового file_id.

Поэтому: бот сам скачивает mp4 у Apify (токеном) и грузит его в Telegram
как файл — а не отдаёт Telegram голую ссылку.

Сеть не используется — всё здесь подменено заглушками.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_video_digest.py
"""
from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="video_digest_test_")
os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402
import fps_girls_bot as bot  # noqa: E402

# Даты в тестовых постах — относительно «сейчас»: бот берёт посты не старше
# 14 дней, и зашитые даты августа 2026 через две недели делали тест красным.
def _ago(hours=0, days=1, ms=False):
    t = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%S") + (".000Z" if ms else "Z")


OWNER = 123456789
# настоящая функция: ниже её подменяют заглушки, а секции 13-14 нужен
# именно оригинал — иначе тест проверял бы сам себя
REAL_SEND_RICH_ARTICLE = bot.send_rich_article

# ── 1. article.clip_blocks / build_article_blocks ───────────────────────────

assert article.clip_blocks([]) == []
assert article.clip_blocks(None) == []
# клип без ref (ещё не загружен/не удалось) не должен попасть в статью
assert article.clip_blocks([{"caption": "нет ref"}]) == []

clips = [{"ref": "attach://clip0", "caption": "👤 @a  ❤ 100"},
        {"ref": "file123", "caption": "👤 @b  ❤ 200"}]
blocks = article.clip_blocks(clips)
assert blocks[0] == {"type": "divider"}
assert blocks[1]["type"] == "heading" and "TELEGRAM" in blocks[1]["text"]
vids = [b for b in blocks if b.get("type") == "video"]
assert len(vids) == 2, blocks
assert vids[0]["video"]["media"] == "attach://clip0", vids[0]
assert vids[1]["video"]["media"] == "file123", vids[1]
# подпись — обычный текст (не HTML-ссылка) тоже проходит через caption_nodes
assert vids[0]["caption"]["text"] == ["👤 @a  ❤ 100"], vids[0]

# без клипов build_article_blocks ведёт себя ТОЧНО как раньше (регрессия)
plain = article.build_article_blocks("Заголовок", "Текст поста", footer="#tag")
with_empty_clips = article.build_article_blocks("Заголовок", "Текст поста",
                                                 footer="#tag", video_clips=())
assert plain == with_empty_clips, (plain, with_empty_clips)

# с клипами — секция встаёт ПОСЛЕ тела (и после спойлера, если он есть),
# но ПЕРЕД футером — источник и хештеги остаются видны сразу
short_body = "Всё в одном абзаце, спойлера не будет."
b = article.build_article_blocks("Клипы недели", short_body, footer="#clip #fpsgirls",
                                 video_clips=clips)
types = [x.get("type") for x in b]
assert types[-1] == "paragraph" and "#clip" in b[-1]["text"][0], b  # футер последний
assert "video" in types, types
assert types.index("video") < len(b) - 1, "видео должно быть перед футером"

# длинный текст со спойлером — клипы тоже снаружи спойлера (не прячем то,
# ради чего пост вообще открывают)
long_body = ("Первая новость дня про клатчи и хайлайты недели.\n\n"
            "## Заголовок раздела\nЕщё текста побольше, чтобы влез спойлер.\n\n"
            "И ещё один абзац для верности объёма текста под капотом.")
b2 = article.build_article_blocks("Клипы недели", long_body, footer="#clip",
                                  video_clips=clips)
details_idx = next(i for i, x in enumerate(b2) if x.get("type") == "details")
video_idx = next(i for i, x in enumerate(b2) if x.get("type") == "video")
assert video_idx > details_idx, "клипы должны идти ПОСЛЕ спойлера, не внутри"

# ── 2. tg_api_multipart ──────────────────────────────────────────────────────

sent_multipart = []


def _fake_post_multipart(url, data=None, files=None, timeout=None):
    sent_multipart.append((url, data, files))

    class R:
        headers = {"content-type": "application/json"}

        def json(self):
            return {"ok": True, "result": {"message_id": 42}}
    return R()


import requests as _requests  # noqa: E402
_real_post = _requests.post
_requests.post = _fake_post_multipart
try:
    resp = bot.tg_api_multipart("sendVideo", {"chat_id": "1"}, {"video": ("a.mp4", b"123", "video/mp4")})
finally:
    _requests.post = _real_post
assert resp == {"ok": True, "result": {"message_id": 42}}
assert sent_multipart[0][1] == {"chat_id": "1"}
assert sent_multipart[0][2]["video"][0] == "a.mp4"

# ── 3. send_rich_article: multipart-загрузка и захват file_id ───────────────

captured_requests = []


def _stub_multipart(method, data, files):
    captured_requests.append((method, data, files))
    if method != "sendRichMessage":
        return {"ok": True, "result": {"message_id": 1}}
    import json as _json
    blocks = _json.loads(data["rich_message"])["blocks"]
    # эмулируем ответ Telegram: у каждого video-блока — настоящий file_id,
    # имя файла эхом (как в живом тесте 18.08.2026)
    out_blocks = []
    for b in blocks:
        if b.get("type") == "video":
            name = files[[n for n in files if b["video"]["media"] == f"attach://{n}"][0]][0]
            out_blocks.append({"type": "video",
                               "video": {"file_id": f"FILEID_{name}", "file_name": name}})
        else:
            out_blocks.append(b)
    return {"ok": True, "result": {"message_id": 900,
                                   "rich_message": {"blocks": out_blocks}}}


bot.tg_api_multipart = _stub_multipart
bot.tg_api = lambda method, **params: (_ for _ in ()).throw(
    AssertionError(f"с files= должен уйти multipart, а не JSON tg_api({method})"))

video_clips = [{"ref": "attach://clip0", "caption": "первый"},
              {"ref": "attach://clip1", "caption": "второй"}]
files = {"clip0": b"video-bytes-0", "clip1": b"video-bytes-1"}
mid, how = bot.send_rich_article(OWNER, "Клипы недели", "Текст дайджеста",
                                 footer="#clip #fpsgirls",
                                 video_clips=video_clips, files=files)
assert (mid, how) == (900, "article")
# ГЛАВНОЕ: после успешной отправки в САМИ переданные словари подставлены
# настоящие file_id — их сохранит черновик, и повторная публикация
# не будет заново грузить файл
assert video_clips[0]["ref"] == "FILEID_clip0.mp4", video_clips
assert video_clips[1]["ref"] == "FILEID_clip1.mp4", video_clips
# запрос ушёл ИМЕННО multipart-ом (data — строки, files — файлы)
method, data, mp_files = captured_requests[-1]
assert method == "sendRichMessage"
assert isinstance(data["rich_message"], str), "rich_message должен быть JSON-строкой"
assert set(mp_files) == {"clip0", "clip1"}, mp_files

# ── 4. send_rich_article БЕЗ файлов: video_clips по готовым ref (публикация) ─

json_calls = []
bot.tg_api = lambda method, **params: (
    json_calls.append((method, params)) or
    {"ok": True, "result": {"message_id": 901, "rich_message": {"blocks": []}}})
bot.tg_api_multipart = lambda *a, **kw: (_ for _ in ()).throw(
    AssertionError("без files не должно быть multipart-запроса"))

published_clips = [{"ref": "FILEID_clip0.mp4", "caption": "первый"}]
mid2, how2 = bot.send_rich_article(-100123, "Клипы недели", "Текст", footer="#clip",
                                   video_clips=published_clips)
assert (mid2, how2) == (901, "article")
method, params = json_calls[-1]
assert method == "sendRichMessage"
blocks = params["rich_message"]["blocks"]
video_block = next(b for b in blocks if b.get("type") == "video")
assert video_block["video"]["media"] == "FILEID_clip0.mp4", video_block

# ── 5. _capture_clip_file_ids: устойчивость к чужим/лишним видео-блокам ─────

clip_a = {"ref": "attach://a", "caption": "x"}
files_a = {"a": b"123"}
rich_message = {"blocks": [
    {"type": "video", "video": {"file_id": "OTHER", "file_name": "не наш файл.mp4"}},
    {"type": "video", "video": {"file_id": "FID_A", "file_name": "a.mp4"}},
    {"type": "paragraph", "text": ["текст"]},
]}
bot._capture_clip_file_ids([clip_a], files_a, rich_message)
assert clip_a["ref"] == "FID_A", clip_a  # совпало по имени, чужой блок не тронул

# без files ничего не меняет (публикация по готовому file_id не должна
# случайно затереть ref из-за пустого/None files)
clip_b = {"ref": "FID_KEEP"}
bot._capture_clip_file_ids([clip_b], None, {"blocks": [
    {"type": "video", "video": {"file_id": "SHOULD_NOT_APPLY", "file_name": "keep"}}]})
assert clip_b["ref"] == "FID_KEEP", clip_b

print("ТЕСТ ПРОЙДЕН (часть 1/2 — механика статьи)")

# ── 6. apify_download_bytes: скачивание и потолок размера ───────────────────


class _FakeStreamResp:
    def __init__(self, chunks, status=200):
        self._chunks = chunks
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def iter_content(self, chunk_size=65536):
        return iter(self._chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_get_stream(url, params=None, stream=None, timeout=None):
    assert params and params.get("token"), "токен Apify должен уходить в запросе"
    if "big" in url:
        return _FakeStreamResp([b"x" * 5_000_000 for _ in range(5)])  # 25 МБ > потолка
    if "broken" in url:
        return _FakeStreamResp([], status=500)
    return _FakeStreamResp([b"abc", b"def"])


os.environ["APIFY_TOKEN"] = "test-token"
import requests as _r2  # noqa: E402
_real_requests_get = _r2.get
_r2.get = _fake_get_stream
try:
    data = bot.apify_download_bytes("https://kv/small")
    assert data == b"abcdef", data
    big = bot.apify_download_bytes("https://kv/big", cap=20_000_000)
    assert big is None, "файл больше потолка должен быть отброшен"
    broken = bot.apify_download_bytes("https://kv/broken")
    assert broken is None
finally:
    _r2.get = _real_requests_get

# ── 7. apify_tiktok(download_videos=True) просит платный add-on ─────────────

captured_input = {}
bot.apify_run = lambda actor, run_input, **kw: (
    captured_input.update(run_input) or [])
bot.apify_tiktok(["valorant"], 5, download_videos=True)
assert captured_input.get("shouldDownloadVideos") is True, captured_input

captured_input.clear()
bot.apify_tiktok(["valorant"], 5)   # по умолчанию — без add-on'а, дешевле
assert "shouldDownloadVideos" not in captured_input, captured_input

# ── 8. tiktok_clips_digest: текст как раньше + скачанные клипы ──────────────

FAKE_ITEMS = [
    {"createTimeISO": _ago(hours=1, ms=True), "text": "лучший клатч",
     "authorMeta": {"nickName": "star1"}, "webVideoUrl": "https://tiktok.com/@star1/video/1",
     "diggCount": 5000, "playCount": 90000, "mediaUrls": ["https://kv/clip1.mp4"]},
    {"createTimeISO": _ago(hours=2, ms=True), "text": "ace раунд",
     "authorMeta": {"nickName": "star2"}, "webVideoUrl": "https://tiktok.com/@star2/video/2",
     "diggCount": 3000, "playCount": 50000, "mediaUrls": ["https://kv/clip2.mp4"]},
    # без mediaUrls — попадёт в текст, но НЕ в скачанные клипы
    {"createTimeISO": _ago(hours=3, ms=True), "text": "без видео-файла",
     "authorMeta": {"nickName": "star3"}, "webVideoUrl": "https://tiktok.com/@star3/video/3",
     "diggCount": 1000, "playCount": 10000, "mediaUrls": []},
]
bot.apify_tiktok = lambda hashtags, n, profiles=None, download_videos=False: list(FAKE_ITEMS)
downloaded = {"https://kv/clip1.mp4": b"BYTES1", "https://kv/clip2.mp4": b"BYTES2"}
bot.apify_download_bytes = lambda url, cap=None: downloaded.get(url)

text, clips = bot.tiktok_clips_digest(["valorant"], max_results=5, download_limit=3)
assert "лучший клатч" in text and "ace раунд" in text and "без видео-файла" in text, text
assert len(clips) == 2, clips  # только те, у кого реально скачался файл
assert clips[0]["bytes"] == b"BYTES1" and clips[0]["url"].endswith("/1")
assert "star1" in clips[0]["caption"], clips[0]

# download_limit ограничивает число СКАЧИВАНИЙ, а не число строк в тексте
text2, clips2 = bot.tiktok_clips_digest(["valorant"], max_results=5, download_limit=1)
assert len(clips2) == 1, clips2
assert "star3" in text2, "текст всё равно перечисляет все клипы"

# неудачное скачивание (актор вернул mediaUrls, а файл не забрался) —
# клип просто пропускается, а не роняет весь дайджест
bot.apify_download_bytes = lambda url, cap=None: None
_, clips3 = bot.tiktok_clips_digest(["valorant"], max_results=5, download_limit=3)
assert clips3 == [], clips3

print("ТЕСТ ПРОЙДЕН (часть 2/2 — сбор клипов)")

# ── 9. _video_context: TikTok-клипы собираются через свою копилку задачи ────

import threading  # noqa: E402
import time  # noqa: E402

bot.apify_youtube = lambda queries, n: ""
bot.apify_reddit = lambda subs, n: ""
bot.apify_x_clips = lambda game, n: ""
bot.ig_accounts = lambda game, *roles, **kw: []
context_clips = [{"url": "https://tiktok.com/@a/video/1", "caption": "a", "bytes": b"x"}]
bot.tiktok_clips_digest = lambda hashtags, n, profiles=None, download_limit=3: (
    "### клип\nссылка\n\n", context_clips)

ctx, game_name, clips = bot._video_context("cs2")
assert "TIKTOK" in ctx, ctx
assert game_name == "CS2", game_name
assert clips == context_clips, clips

# источник без данных не мешает остальным (падение одного не роняет сбор)


def _boom(*a, **kw):
    raise RuntimeError("актор упал")


bot.apify_youtube = _boom
ctx2, _, clips2 = bot._video_context("cs2")
assert "TIKTOK" in ctx2, "остальные источники не должны пострадать"
assert clips2 == context_clips

# ── 10. send_video_digest_article: черновик и статья с клипами ──────────────

sent_articles = []


def _fake_send_rich_article(chat_id, title, body, footer=None, images=(),
                            reply_markup=None, gallery=False, video_clips=(),
                            files=None):
    sent_articles.append({"chat_id": chat_id, "title": title, "footer": footer,
                          "video_clips": list(video_clips), "files": files})
    # эмулируем то, что реально делает send_rich_article: подменяет ref
    # на "выданные Telegram" file_id прямо в переданных словарях
    for i, c in enumerate(video_clips):
        c["ref"] = f"REAL_FILEID_{i}"
    return 555, "article"


bot.send_rich_article = _fake_send_rich_article
bot.tg_send = lambda chat_id, text, use_html=False: None
bot.tg_api = lambda method, **params: {"ok": True, "result": {"message_id": 1}}

body = "### Клип 1\nтекст\nссылка1\n\n### Клип 2\nтекст\nссылка2\n"
clips_for_article = [{"url": "https://tiktok.com/@a/video/1", "caption": "👤 @a",
                      "bytes": b"AAA"},
                     {"url": "https://tiktok.com/@b/video/2", "caption": "👤 @b",
                      "bytes": b"BBB"}]
did = bot.send_video_digest_article(OWNER, body, clips_for_article)
d = bot.get_draft(did)
assert d["format"] == "article" and d["label"] == "клипы", d
assert d["footer"] == bot.gallery_footer("клипы", body), d["footer"]
# именно ЭТОТ футер (посчитанный при создании) должен уйти в send_rich_article —
# не пересчитанный заново
call = sent_articles[-1]
assert call["footer"] == d["footer"], (call["footer"], d["footer"])
# файлы ушли на отправку (два клипа — два имени)
assert set(call["files"]) == {"clip0", "clip1"}, call["files"]
# после отправки в ЧЕРНОВИКЕ лежат уже НАСТОЯЩИЕ file_id, а не attach://
assert d["video_clips"][0]["ref"] == "REAL_FILEID_0", d["video_clips"]
assert d["video_clips"][1]["ref"] == "REAL_FILEID_1", d["video_clips"]
assert d["video_clips"][0]["external_url"] == "https://tiktok.com/@a/video/1"

# без клипов — files не передаётся вовсе (пусто, не {})
did_empty = bot.send_video_digest_article(OWNER, "Просто текст без видео", [])
call2 = sent_articles[-1]
assert call2["files"] is None, call2["files"]
assert call2["video_clips"] == [], call2["video_clips"]

# отправка не удалась — черновик всё равно создан, владелец предупреждён
said = []
bot.tg_send = lambda chat_id, text, use_html=False: said.append(text)
bot.send_rich_article = lambda *a, **kw: (None, "fail")
did_fail = bot.send_video_digest_article(OWNER, "Текст", [])
assert bot.get_draft(did_fail) is not None, "черновик должен остаться"
assert any("не удалось" in t for t in said), said

# ── 11. run_video_digest: "ничего не нашли" не создаёт черновик ─────────────

bot.send_rich_article = _fake_send_rich_article
sent_articles.clear()
bot._video_context = lambda game="": ("", "", [])
bot.video_digest_body = lambda ctx, game_name="": ""
said.clear()
bot.run_video_digest("cs2", OWNER)
assert not sent_articles, "без контекста и клипов статья не должна создаваться"
assert any("Не нашёл" in t for t in said), said

# нашли клипы, но Claude не написал текст (сбой) — контент не теряем
bot._video_context = lambda game="": ("что-то было", "", clips_for_article[:1])
bot.video_digest_body = lambda ctx, game_name="": ""
sent_articles.clear()
bot.run_video_digest("cs2", OWNER)
assert sent_articles, "клипы есть — статья должна была уйти, даже без текста Claude"

# SYSTEM_PROMPT теперь просит Claude при полном отсутствии материала честно
# писать «Ничего не нашлось» (18.08.2026, вместо «Привет! 👋 Проанализировала
# данные, но...») — эта фраза НЕ должна стать текстом поста
said.clear()
sent_articles.clear()
bot._video_context = lambda game="": ("", "", [])
bot.video_digest_body = lambda ctx, game_name="": "Ничего не нашлось"
bot.run_video_digest("cs2", OWNER)
assert not sent_articles, "фраза-отказ Claude не должна стать черновиком"
assert any("Не нашёл" in t for t in said), said

# та же фраза, но клипы всё-таки нашлись — публикуем клипы, а не текст-отказ
sent_articles.clear()
bot._video_context = lambda game="": ("что-то было", "", clips_for_article[:1])
bot.video_digest_body = lambda ctx, game_name="": "Ничего не нашлось"
bot.run_video_digest("cs2", OWNER)
assert sent_articles, "клипы есть — их не следует терять из-за фразы-отказа"
assert sent_articles[-1]["title"] != "Ничего не нашлось",     "заголовком статьи не должна становиться фраза-отказ"

print("ТЕСТ ПРОЙДЕН (часть 3/4 — сборка дайджеста)")

# ── 12. publish_draft: video_clips и футер уходят как в черновике ───────────
# (регрессия: раньше footer выбирался по d.get("gallery"), а у видео-дайджеста
# этого поля нет вообще — терялся посчитанный футер с #clip)

bot.send_rich_article = _fake_send_rich_article
bot.tg_send = lambda chat_id, text, use_html=False: [1]
bot._run_crosspost = lambda fn, *a: None
sent_articles.clear()

video_did = bot.send_video_digest_article(OWNER, "Текст дайджеста клипов",
                                          [{"url": "https://tiktok.com/@c/video/3",
                                            "caption": "👤 @c", "bytes": b"CCC"}])
draft_before = bot.get_draft(video_did)
stored_footer = draft_before["footer"]
stored_ref = draft_before["video_clips"][0]["ref"]
assert stored_ref.startswith("REAL_FILEID"), stored_ref

sent_articles.clear()
bot.publish_draft(video_did, OWNER)
pub_call = sent_articles[-1]
assert pub_call["chat_id"] == bot.CHANNEL_ID, pub_call
# ГЛАВНОЕ: футер публикации — тот же, что хранился, а не общий build_footer
assert pub_call["footer"] == stored_footer and "#clip" in stored_footer, \
    (pub_call["footer"], stored_footer)
# при публикации клип уходит по УЖЕ готовому file_id — без files (не грузим заново)
assert pub_call["files"] is None, pub_call["files"]
assert pub_call["video_clips"][0]["ref"] == stored_ref, pub_call["video_clips"]

# кросспост: article_flat_text отдаёт внешнюю ссылку клипа для Discord/VK
flat = bot.article_flat_text(bot.get_draft(video_did))
assert "https://tiktok.com/@c/video/3" in flat, flat
assert "#clip" in flat, flat

print("ТЕСТ ПРОЙДЕН (часть 4/4 — публикация и кросспост)")

# ── 13. ФОЛБЭК НЕ ТЕРЯЕТ МЕДИА (19.08.2026, реальная потеря контента) ───────
# /art по CS2 нашёл 8 работ, Telegram отверг статью
# (RICH_MESSAGE_CONTENT_REQUIRED из-за пустого pre-блока от ``` в ответе
# Claude) — и владелец получил пост БЕЗ ЕДИНОЙ КАРТИНКИ. Сам фолбэк слал
# только текст. Теперь медиа уходят отдельными сообщениями.

bot.send_rich_article = REAL_SEND_RICH_ARTICLE

albums = []
videos = []
mp_videos = []
plain_msgs = []

bot.tg_send_media_group = lambda chat_id, photos, caption="": (
    albums.append((chat_id, list(photos), caption)) or
    [{"message_id": 10}])


def _api_capture(method, **params):
    if method == "sendRichMessage":
        return {"ok": False, "description": "RICH_MESSAGE_CONTENT_REQUIRED"}
    if method == "sendVideo":
        videos.append(params.get("video"))
        return {"ok": True, "result": {"message_id": 11}}
    if method == "sendMessage":
        plain_msgs.append(params.get("text", ""))
        return {"ok": True, "result": {"message_id": 12}}
    return {"ok": True, "result": {"message_id": 13}}


bot.tg_api = _api_capture
bot.tg_api_multipart = lambda method, data, files: (
    mp_videos.append((method, sorted(files))) or {"ok": False, "description": "нет"})

gallery_images = [{"type": "photo", "url": "http://a/1.jpg", "caption": "📌 автор 1"},
                  {"type": "photo", "url": "http://a/2.jpg", "caption": "📌 автор 2"}]
mid, how = bot.send_rich_article(OWNER, "Подборка артов", "Текст подборки",
                                 footer="#art #cs2", images=gallery_images,
                                 gallery="separate")
assert how == "html", how          # статью не приняли — ушли в фолбэк
assert albums, "картинки подборки ОБЯЗАНЫ уйти альбомом, а не пропасть"
assert [u for u, _ in albums[-1][1]] == ["http://a/1.jpg", "http://a/2.jpg"], albums
assert plain_msgs, "текст поста тоже должен уйти"

# видео статьи (обложка новости) фолбэк тоже не теряет
albums.clear(); videos.clear()
bot.send_rich_article(OWNER, "Новость", "Текст",
                      images=[{"type": "video", "url": "http://a/clip.mp4"}])
assert videos == ["http://a/clip.mp4"], videos

# клипы дайджеста, ещё НЕ загруженные в Telegram, уходят файлами
albums.clear(); videos.clear(); mp_videos.clear()
bot.send_rich_article(OWNER, "Клипы", "Текст",
                      video_clips=[{"ref": "attach://clip0", "caption": "@a"}],
                      files={"clip0": b"BYTES"})
# фолбэк дослал клип ОТДЕЛЬНЫМ sendVideo (первый multipart — это была
# сама попытка статьи, она не удалась)
assert ("sendVideo", ["video"]) in mp_videos, mp_videos

# а уже загруженные (публикация черновика) — по готовому file_id, без загрузки
albums.clear(); videos.clear(); mp_videos.clear()
bot.send_rich_article(OWNER, "Клипы", "Текст",
                      video_clips=[{"ref": "REAL_FILEID", "caption": "@a"}])
assert videos == ["REAL_FILEID"], videos
assert not any(m == "sendVideo" for m, _ in mp_videos), \
    "уже загруженный клип не нужно грузить файлом заново"

# ── 14. пустая статья не отправляется вообще ────────────────────────────────
# (иначе Telegram точно ответит RICH_MESSAGE_CONTENT_REQUIRED — не тратим запрос)

rich_attempts = []


def _api_count(method, **params):
    rich_attempts.append(method)
    if method == "sendMessage":
        return {"ok": True, "result": {"message_id": 14}}
    return {"ok": True, "result": {"message_id": 15}}


bot.tg_api = _api_count
bot.send_rich_article(OWNER, "", "", footer=None)
assert "sendRichMessage" not in rich_attempts, rich_attempts

print("ТЕСТ ПРОЙДЕН (часть 5/5 — фолбэк не теряет медиа)")
