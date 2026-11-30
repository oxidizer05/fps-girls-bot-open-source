"""English single Reddit package: no Reddit publishing or live network."""
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from pathlib import Path

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="reddit_single_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_provider
import covers
import reddit_post as rp
import reddit_package
import fps_girls_bot as bot

CHANNEL = bot.CHANNEL_ID
SOURCE = "https://cctour.gg/cct-2026-contenders-europe-11/"
PREPARED = {"title": "CCT Contenders Europe 11 registration closes November 5",
    "body": "Registration for CCT Contenders Europe 11 closes on November 5, 2026. The online qualifiers run on November 7 and 8.",
    "cover_headline": "CCT Contenders Europe 11", "cover_subline": "Register by November 5"}


def draft():
    return {"id": 240, "title": "CCT: регистрация до 5 ноября", "body": "Регистрация до 5 ноября. [Источник]("+SOURCE+")",
        "format": "article", "source_url": SOURCE, "published": {"chat_id": CHANNEL, "message_ids": [5001]}}


class SinglePostTests(unittest.TestCase):
    def test_published_news_only(self):
        self.assertTrue(rp.is_published_news(draft(), CHANNEL))
        for extra in ({"published": {}}, {"own": True}, {"gallery": "sources"}, {"deleted": True},
                      {"format": "text"}, {"published": {"chat_id": -1, "message_ids": [5]}}):
            self.assertFalse(rp.is_published_news({**draft(), **extra}, CHANNEL))

    def test_translation_and_cover_text_must_be_english_and_links_are_added_by_code(self):
        self.assertEqual(rp.validate(PREPARED), PREPARED)
        for field in PREPARED:
            with self.assertRaises(rp.RedditPostError): rp.validate({**PREPARED, field: "Русский текст"})
        for bad in ("See https://github.com/user/repo", "[Source](bad)", "```post```", "x"*6001):
            with self.assertRaises(rp.RedditPostError): rp.validate({**PREPARED, "body": bad})
        source = rp.snapshot("Новость", "Факты", SOURCE)
        self.assertTrue(rp.body_markdown(PREPARED, source).endswith("[Source]("+SOURCE+")"))
        self.assertNotIn("Регистрация", rp.cover_item(PREPARED, source)["title"])
        self.assertNotEqual(rp.source_hash(source), rp.source_hash({**source, "body": "Новые факты"}))

    def test_secret_and_github_source_links_are_not_exposed(self):
        for url in ("https://github.com/org/repo", "https://raw.githubusercontent.com/o/r/main/doc", "https://api.telegram.org/file/botSECRET/image.jpg",
                    "https://user:password@example.com/news", "javascript:alert(1)", "http://127.0.0.1/a", "https://localhost/a"):
            with self.assertRaises(rp.RedditPostError): rp.source_url(url)
        self.assertEqual(rp.source_url("https://x.com/tournament/status/123"), "https://x.com/tournament/status/123")

    def test_model_uses_schema_and_unmodified_source_data(self):
        calls = []
        def fake(**kwargs):
            calls.append(kwargs)
            return NS(status="completed", output=[], output_text=json.dumps(PREPARED))
        source = rp.snapshot("Русский заголовок", "Достоверные факты", SOURCE)
        with patch.object(ai_provider, "generate", side_effect=fake):
            self.assertEqual(rp.prepare(source), PREPARED)
        self.assertEqual(calls[0]["schema"], rp.SCHEMA)
        self.assertEqual(json.loads(calls[0]["input"])["body"], source["body"])
        self.assertNotIn(SOURCE, calls[0]["input"])

    def test_offer_is_private_and_does_not_start_translation(self):
        with patch.object(bot, "get_draft", return_value=draft()), \
             patch.object(bot, "tg_api") as api, patch.object(rp, "prepare") as translate:
            bot.offer_reddit_post(240)
            self.assertEqual(api.call_args.kwargs["chat_id"], bot.OWNER_CHAT_ID)
            self.assertEqual(api.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "rp:240")
            translate.assert_not_called()

    def test_publication_offers_reddit_only_after_telegram_success(self):
        with patch.object(bot,"send_rich_article",return_value=(5044,"article")) as publish, \
             patch.object(bot,"tg_api",return_value={"ok":True}) as api, \
             patch.object(bot,"tg_send",return_value=[1]), \
             patch.object(bot,"channel_post_url",return_value="https://t.me/fpsgirlschannel/5044"), \
             patch.object(bot,"_update_stats"), patch.object(bot,"_run_crosspost") as cross, \
             patch.object(rp,"prepare") as translate:
            did=bot.add_draft("Русская новость", "Подробности новости", format="article", source_url=SOURCE)
            bot.publish_draft(did,bot.OWNER_CHAT_ID)
            offers=[c for c in api.call_args_list if c.args[0]=="sendMessage" and "Reddit" in c.kwargs.get("text","")]
            self.assertEqual(len(offers),0)  # offer follows the crosspost result
            self.assertTrue(bot.get_draft(did).get("published"))
            cross.assert_called_once();translate.assert_not_called()
            queued = cross.call_args.args
            with patch.object(bot.crosspost,"crosspost",return_value={}), \
                 patch.object(bot,"_report_crosspost",return_value=True), \
                 patch.object(bot,"save_cross_entry"), patch.object(bot,"_set_sync_control"):
                queued[0](*queued[1:])
            offers=[c for c in api.call_args_list if c.args[0]=="sendMessage" and "Reddit" in c.kwargs.get("text","")]
            self.assertEqual(len(offers),1)
            self.assertEqual(offers[0].kwargs["chat_id"],bot.OWNER_CHAT_ID)
            api.reset_mock();cross.reset_mock();publish.return_value=(0,"article")
            did=bot.add_draft("Не отправилось", "Текст новости", format="article", source_url=SOURCE)
            bot.publish_draft(did,bot.OWNER_CHAT_ID)
            self.assertFalse(any(c.args[0]=="sendMessage" and "Reddit" in c.kwargs.get("text","") for c in api.call_args_list))
            cross.assert_not_called()

    def test_existing_post_command_and_callback_authorization(self):
        with patch.object(bot, "load_drafts", return_value=[draft(), {**draft(), "id": 241, "published": {"chat_id": CHANNEL,"message_ids":[5010]}}]), \
             patch.object(bot, "prepare_single_reddit_post") as prepare, patch.object(bot, "tg_api"):
            bot.handle_reddit_post_command("", bot.OWNER_CHAT_ID)
            prepare.assert_called_with(241, bot.OWNER_CHAT_ID)
            bot.handle_callback({"from": {"id": bot.OWNER_CHAT_ID}, "data": "rp:240", "message": {"chat": {"id": -777}}})
            prepare.assert_called_with(240, bot.OWNER_CHAT_ID)
            prepare.reset_mock()
            bot.handle_callback({"from": {"id": -1}, "data": "rp:240"})
            prepare.assert_not_called()

    def test_package_downloads_english_cover_and_reuses_translation_without_modifying_russian(self):
        d = draft(); original = json.loads(json.dumps(d)); sent = []; documents = []
        def save(path, value): d.clear(); d.update(value[0])
        def multipart(method, data, files):
            documents.append((method, data, files)); return {"ok": True}
        with patch.object(bot, "get_draft", side_effect=lambda did: dict(d)), \
             patch.object(bot, "load_drafts", side_effect=lambda: [dict(d)]), \
             patch.object(bot, "find_cross_entry", return_value=(None, None)), \
             patch.object(bot, "_save_json", side_effect=save), \
             patch.object(rp, "prepare", return_value=PREPARED) as translate, \
             patch.object(covers, "localized_cover", return_value=b"English JPEG") as picture, \
             patch.object(bot, "tg_send", side_effect=lambda chat,text,**kw: sent.append((chat,text)) or [1]), \
             patch.object(bot, "tg_api_multipart", side_effect=multipart), patch.object(bot, "tg_api") as api:
            bot.prepare_single_reddit_post(240, bot.OWNER_CHAT_ID)
            bot.prepare_single_reddit_post(240, bot.OWNER_CHAT_ID)
            self.assertEqual(translate.call_count, 1)
            self.assertEqual(d["body"], original["body"])
            self.assertEqual(d["title"], original["title"])
            self.assertEqual(d["published"], original["published"])
            self.assertEqual(documents[0][0], "sendDocument")
            self.assertEqual(documents[0][2]["document"][0], "fpsgirls_reddit_240_en.html")
            self.assertEqual(documents[1][2]["document"][0], "fpsgirls_reddit_240_en.jpg")
            self.assertEqual(picture.call_args.args[1]["title"], "CCT Contenders Europe 11: Register by November 5")
            self.assertIn("[Source]", " ".join(text for _,text in sent))
            self.assertEqual(api.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["url"], rp.SUBMIT_URL)

    def test_missing_text_delivery_does_not_claim_complete_package(self):
        d = draft()
        stamp = rp.source_hash(rp.snapshot(d["title"], d["body"], SOURCE))
        d["reddit_post"]={"version":1,"source_hash":stamp,"prepared":PREPARED}
        sent=[]
        def send(chat,text,**kw):
            sent.append(text)
            return [] if text.startswith("<b>Reddit title") else [1]
        with patch.object(bot,"get_draft",return_value=d), \
             patch.object(bot,"find_cross_entry",return_value=(None,None)), \
             patch.object(covers,"localized_cover",return_value=b"jpeg"), \
             patch.object(bot,"tg_send",side_effect=send), \
             patch.object(bot,"tg_api_multipart",return_value={"ok":True}), patch.object(bot,"tg_api") as api:
            bot.prepare_single_reddit_post(240,bot.OWNER_CHAT_ID)
            self.assertIn("Не удалось доставить заголовок",sent[-1])
            api.assert_not_called()

    def test_failed_package_delivery_does_not_claim_success_or_send_remaining_files(self):
        d = draft()
        stamp = rp.source_hash(rp.snapshot(d["title"], d["body"], SOURCE))
        d["reddit_post"] = {"version": 1, "source_hash": stamp, "prepared": PREPARED}
        with patch.object(bot, "get_draft", return_value=d), \
             patch.object(bot, "find_cross_entry", return_value=(None, None)), \
             patch.object(covers, "localized_cover", return_value=b"jpeg"), \
             patch.object(bot, "tg_send", return_value=[1]) as send, \
             patch.object(bot, "tg_api_multipart", return_value={"ok": False}) as upload, \
             patch.object(bot, "tg_api") as api:
            bot.prepare_single_reddit_post(240, bot.OWNER_CHAT_ID)
            self.assertIn("Не удалось доставить страницу", send.call_args.args[1])
            self.assertEqual(upload.call_count, 1)
            api.assert_not_called()

    def test_offline_package_renders_formatting_escapes_content_and_embeds_original_image(self):
        import base64
        from html.parser import HTMLParser
        class Audit(HTMLParser):
            def __init__(self): super().__init__(); self.tags = []
            def handle_starttag(self, tag, attrs): self.tags.append((tag, dict(attrs)))
        prepared = {**PREPARED, "title": '</textarea><script>alert("x")</script>',
                    "body": '**Results**\n\n- **A & B** won\n- C finished second\n\n<img src=x onerror=alert(1)>\n\n</div><script>alert(2)</script>'}
        source = rp.snapshot("Original", "Body", SOURCE + '?a=1&b=2')
        png = b'\x89PNG\r\n\x1a\nexample'
        page = reddit_package.build(240, prepared, source, png).decode()
        audit = Audit(); audit.feed(page)
        self.assertIn('<strong>Results</strong>', page)
        self.assertIn('<li><strong>A &amp; B</strong> won</li>', page)
        self.assertIn('href="' + SOURCE + '?a=1&amp;b=2"', page)
        self.assertEqual(sum(tag == 'script' for tag, _ in audit.tags), 1)
        self.assertFalse(any('onerror' in attrs for _, attrs in audit.tags))
        images = [attrs for tag, attrs in audit.tags if tag == 'img']
        self.assertEqual(len(images), 1)
        self.assertEqual(base64.b64decode(images[0]['src'].split(',')[1]), png)
        self.assertIn('fpsgirls_reddit_240_en.png', page)
        self.assertIn('u/FPSGirls', page)
        empty = reddit_package.build(240, PREPARED, source).decode()
        self.assertIn('EN-обложка пока не готова', empty)
        self.assertNotIn('download=', empty)

    def test_edited_source_invalidates_translation_and_stale_result_is_not_sent(self):
        d=draft(); edits={}
        def translate(source, **kwargs): edits["edited_text"]="Changed title\nChanged body";return PREPARED
        sent=[]
        with patch.object(bot,"get_draft",side_effect=lambda did:dict(d)), \
             patch.object(bot,"load_drafts",return_value=[d]), \
             patch.object(bot,"find_cross_entry",side_effect=lambda mid:("5001",edits)), \
             patch.object(rp,"prepare",side_effect=translate), patch.object(bot,"_save_json") as save, \
             patch.object(bot,"tg_send",side_effect=lambda chat,text,**kw:sent.append(text)), \
             patch.object(bot,"tg_api_multipart") as upload:
            bot.prepare_single_reddit_post(240,bot.OWNER_CHAT_ID)
            self.assertIn("изменился",sent[-1]);save.assert_not_called();upload.assert_not_called()

    def test_masked_source_edit_survives_sync_and_replaces_original_source(self):
        d = draft()
        text = "Updated CCT news\nCorrected details.\nSource"
        replacement = "https://x.com/CCT/status/12345"
        offset = len(text.rsplit("Source", 1)[0].encode("utf-16-le")) // 2
        with tempfile.TemporaryDirectory() as root, \
             patch.object(bot, "CROSSMAP_PATH", str(Path(root)/"crossmap.json")):
            bot._save_json(bot.CROSSMAP_PATH, {"5001":{"tg_ids":[5001],"text_tg_id":5001}})
            bot.mark_cross_edited(5001, text, [{"type":"text_link", "offset":offset,"length":6,"url":replacement}])
            bot.clear_pending_edit("5001")
            self.assertNotIn("pending_edit", bot.load_crossmap()["5001"])
            snapshot = bot._single_reddit_source(d)
            self.assertEqual(snapshot["source_url"], replacement)
            self.assertIn("Corrected details", snapshot["body"])


if __name__ == "__main__": unittest.main()
