"""Owner video + caption survives routing, templates, preview and publication."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = tempfile.mkdtemp(prefix="own_video_tests_")
os.environ["DATA_DIR"] = ROOT
os.environ.setdefault("OPENAI_API_KEY", "offline-test-key")
os.environ["OWNER_CHAT_ID"] = "123456789"
os.environ["CHANNEL_ID"] = "-1007000000003"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot

OWNER, CHANNEL = bot.OWNER_CHAT_ID, bot.CHANNEL_ID
SRC = {"message_id": 400, "chat": {"id": OWNER, "type": "private"},
       "from": {"id": OWNER}, "caption": "Наш матч\nПолный исходный текст #CS2",
       "video": {"file_id": "VIDEO_FILE", "file_unique_id": "stable", "duration": 20}}
ALBUM_PHOTO = {"message_id": 399, "chat": SRC["chat"], "from": SRC["from"],
               "media_group_id": "mixed-1", "caption": SRC["caption"],
               "photo": [{"file_id": "SMALL", "file_size": 10}, {"file_id": "COVER", "file_size": 40}]}
ALBUM_VIDEO = {**SRC, "media_group_id": "mixed-1", "caption": ""}


class OwnVideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(bot, "DRAFTS_PATH", str(Path(self.temp.name)/"drafts.json")),
            patch.object(bot, "OWN_ALBUM_OFFERS_PATH", str(Path(self.temp.name)/"own_album_offers.json")),
            patch.object(bot, "archive_editorial_draft"), patch.object(bot, "remember_seen", return_value=0),
            patch.object(bot, "_send_control"), patch.object(bot, "_update_stats"),
            patch.object(bot, "_remember_own_posts"), patch.object(bot, "_close_control"),
            patch.object(bot, "_run_crosspost"), patch.object(bot, "channel_post_url", return_value="https://t.me/example/1"),
            patch.object(bot, "tg_file_url", return_value=""),
        ]
        self.mocks = [p.start() for p in self.patches]
        self.calls = []
        self.fail_video = False
        self.fail_article = False
        def api(method, **kw):
            self.calls.append((method, kw))
            if (self.fail_video and method in ("sendVideo", "sendMediaGroup")) or (self.fail_article and method == "sendRichMessage"):
                return {"ok": False}
            if method == "sendMediaGroup":
                return {"ok": True, "result": [{"message_id": 800 + i} for i, _ in enumerate(kw["media"])]}
            return {"ok": True, "result": {"message_id": 700 + len(self.calls)}}
        self.api = patch.object(bot, "tg_api", side_effect=api); self.api.start()
        self.send = patch.object(bot, "tg_send", return_value=[900]); self.sender = self.send.start()
        bot._own_taken.clear()

    def tearDown(self):
        self.send.stop(); self.api.stop()
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()

    def test_video_offer_has_five_templates_and_replies_to_video(self):
        bot.offer_own_post(SRC)
        method, kw = self.calls[-1]
        self.assertEqual(kw["reply_parameters"]["message_id"], SRC["message_id"])
        buttons = [b for row in kw["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual([b["callback_data"] for b in buttons], ["own:d", "own:t", "own:a", "own:n", "own:s"])
        self.assertIn("Видео", buttons[1]["text"])

    def test_video_with_caption_creates_draft_once_and_keeps_both(self):
        cb = {"data": "own:d", "message": {"reply_to_message": SRC}}
        bot.handle_own_callback(cb, OWNER, 401)
        bot.handle_own_callback(cb, OWNER, 401)
        drafts = bot.load_drafts()
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["body"], SRC["caption"])
        self.assertEqual(drafts[0]["video"], "VIDEO_FILE")
        self.assertFalse(drafts[0]["photos"])

    def test_private_album_batches_keep_caption_cover_and_video_through_publish(self):
        batches = iter(([{"update_id": 1, "message": ALBUM_PHOTO}],
                        [{"update_id": 2, "message": ALBUM_VIDEO}], []))

        def get_updates(*args, **kwargs):
            batch = next(batches, None)
            if batch is None:
                raise KeyboardInterrupt
            self.assertFalse(self.calls)
            return batch

        def submit(pool, fn, *args):
            if fn in (bot.offer_own_album, bot.offer_own_post):
                fn(*args)

        with patch.object(bot, "tg_get_updates", side_effect=get_updates), \
             patch.object(bot, "discussion_chat", return_value=None), \
             patch.object(bot, "due_scheduled_drafts", return_value=[]), \
             patch.object(bot, "_submit", side_effect=submit), \
             patch.object(bot, "time") as clock:
            clock.time.side_effect = [0, 0, 2, 2, 6]
            with self.assertRaises(KeyboardInterrupt):
                bot._run_loop(None, {}, None, None)

        self.assertEqual(len(self.calls), 1)
        offer = self.calls[0][1]
        self.assertEqual(offer["reply_parameters"]["message_id"], 399)
        button = offer["reply_markup"]["inline_keyboard"][0][0]
        bot.handle_own_callback({"data": button["callback_data"],
                                 "message": {"reply_to_message": ALBUM_PHOTO}}, OWNER, 401)
        draft, = bot.load_drafts()
        self.assertEqual((draft["body"], draft["photos"], draft["video"]),
                         (SRC["caption"], [["COVER", ""]], "VIDEO_FILE"))
        self.calls.clear()
        bot.publish_draft(draft["id"], OWNER)
        method, payload = self.calls[0]
        self.assertEqual(method, "sendMediaGroup")
        self.assertEqual(payload["media"], [{"type": "photo", "media": "COVER", "caption": SRC["caption"], "parse_mode": "HTML"},
                                             {"type": "video", "media": "VIDEO_FILE"}])
        self.assertEqual(bot.get_draft(draft["id"])["published"]["message_ids"], [800, 801])

    def test_mixed_article_can_take_its_caption_from_the_video(self):
        video = {**ALBUM_VIDEO, "caption": SRC["caption"]}
        bot.offer_own_album([video, {**ALBUM_PHOTO, "caption": ""}])
        markup = self.calls[0][1]["reply_markup"]
        button = markup["inline_keyboard"][1][1]
        with patch.object(bot, "draft_chat", return_value=None):
            bot.handle_own_callback({"data": button["callback_data"]}, OWNER, 402)
        draft, = bot.load_drafts()
        self.assertEqual((draft["body"], draft["photo"], draft["video"]),
                         (SRC["caption"], "COVER", "VIDEO_FILE"))
        blocks = next(kw["rich_message"]["blocks"] for m, kw in self.calls if m == "sendRichMessage")
        self.assertEqual([block["type"] for block in blocks if block["type"] in ("photo", "video")], ["photo", "video"])

    def test_rejected_mixed_album_keeps_unpublished_draft(self):
        did = bot.make_own_draft({**ALBUM_PHOTO, "video": ALBUM_VIDEO["video"]}, OWNER)
        self.fail_video = True
        bot.publish_draft(did, OWNER)
        self.assertEqual([m for m, _ in self.calls], ["sendMediaGroup"])
        self.assertFalse(bot.get_draft(did).get("published"))
        self.assertFalse(bot.get_draft(did).get("publishing"))

    def test_tagged_video_preserves_body_and_adds_footer(self):
        did = bot.make_own_draft(SRC, OWNER, tagged=True)
        d = bot.get_draft(did)
        self.assertEqual(d["video"], "VIDEO_FILE")
        self.assertIn("Полный исходный текст", d["body"])
        self.assertIn("fpsgirls.com", d["own_footer"])
        bot.publish_draft(did, OWNER)
        video = [kw for method, kw in self.calls if method == "sendVideo"][-1]
        self.assertIn("fpsgirls.com", video["caption"])

    def test_publish_plain_video_uses_same_file_and_caption_in_single_post(self):
        did = bot.make_own_draft(SRC, OWNER)
        bot.publish_draft(did, OWNER)
        videos = [kw for method, kw in self.calls if method == "sendVideo"]
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["video"], SRC["video"]["file_id"])
        self.assertEqual(videos[0]["caption"], SRC["caption"])
        self.assertEqual(videos[0]["chat_id"], CHANNEL)
        d = bot.get_draft(did)
        self.assertEqual(len(d["published"]["message_ids"]), 1)
        self.assertFalse(any(c.args[0] == CHANNEL for c in self.sender.call_args_list))
        bot.publish_draft(did, OWNER)
        self.assertEqual(sum(m == "sendVideo" for m, _ in self.calls), 1)

    def test_caption_over_utf16_limit_is_not_truncated(self):
        src = {**SRC, "caption": "😀"*600}
        did = bot.make_own_draft(src, OWNER)
        bot.publish_draft(did, OWNER)
        video = [kw for method, kw in self.calls if method == "sendVideo"][-1]
        self.assertNotIn("caption", video)
        self.assertTrue(any(c.args[:2] == (CHANNEL, src["caption"]) for c in self.sender.call_args_list))
        self.assertTrue(bot.get_draft(did).get("published"))

    def test_failed_video_never_publishes_only_text_or_marks_success(self):
        for caption in (SRC["caption"], "x"*1100):
            did = bot.make_own_draft({**SRC, "caption": caption}, OWNER)
            self.fail_video = True
            bot.publish_draft(did, OWNER)
            self.assertFalse(bot.get_draft(did).get("published"))
            self.assertFalse(bot.get_draft(did).get("publishing"))
        self.assertFalse(any(c.args[0] == CHANNEL for c in self.sender.call_args_list))
        self.mocks[7].assert_not_called()

    def test_video_without_caption_is_not_dropped(self):
        did = bot.make_own_draft({**SRC, "caption": ""}, OWNER)
        self.assertIsNotNone(did)
        bot.publish_draft(did, OWNER)
        self.assertTrue(bot.get_draft(did).get("published"))

    def test_all_article_templates_preserve_video_in_preview_and_published_blocks(self):
        for layout in ("title", "plain", "spoiler"):
            with patch.object(bot, "draft_chat", return_value=-100777), patch.object(bot, "draft_format", return_value="rich"):
                did = bot.make_own_article(SRC, OWNER, layout)
            self.assertEqual(bot.get_draft(did)["video"], "VIDEO_FILE")
            self.calls.clear()
            bot.publish_draft(did, OWNER)
            article = [kw for method, kw in self.calls if method == "sendRichMessage"][-1]
            self.assertTrue(any(b.get("type") == "video" and b["video"]["media"] == "VIDEO_FILE"
                                for b in article["rich_message"]["blocks"]))
            self.assertTrue(bot.get_draft(did).get("published"))

    def test_rejected_native_article_does_not_fall_back_to_text_only(self):
        did = bot.add_draft("Title", "Body", own=True, format="article", video="VIDEO_FILE")
        self.fail_article = True
        bot.publish_draft(did, OWNER)
        self.assertFalse(bot.get_draft(did).get("published"))
        self.assertEqual([m for m, _ in self.calls], ["sendRichMessage"])
        self.assertFalse(any(c.args[0] == CHANNEL for c in self.sender.call_args_list))

    def test_video_only_article_preview_is_valid(self):
        with patch.object(bot, "draft_chat", return_value=-100777), patch.object(bot, "draft_format", return_value="rich"):
            did = bot.make_own_article({**SRC, "caption": ""}, OWNER, "plain")
        self.assertIsNotNone(did)
        self.assertEqual(bot.get_draft(did)["video"], "VIDEO_FILE")

    def test_long_single_line_cannot_be_silently_cut_into_title(self):
        src = {**SRC, "caption": "слово "*70}
        self.assertIsNone(bot.make_own_article(src, OWNER, "title"))
        self.assertFalse(bot.load_drafts())
        self.assertIn("шаблон 4", self.sender.call_args.args[1])
        with patch.object(bot, "draft_chat", return_value=-100777), patch.object(bot, "draft_format", return_value="rich"):
            did = bot.make_own_article(src, OWNER, "plain")
        self.assertEqual(bot.get_draft(did)["body"], src["caption"].strip())
        self.assertEqual(bot.get_draft(did)["video"], "VIDEO_FILE")

    def test_editable_preview_sends_video_and_complete_text(self):
        did = bot.make_own_draft(SRC, OWNER)
        mid, how = bot._render_existing_draft(did, bot.get_draft(did), OWNER)
        self.assertIsNotNone(mid)
        self.assertEqual([m for m, _ in self.calls], ["sendVideo", "sendMessage"])
        self.assertEqual(self.calls[0][1]["video"], "VIDEO_FILE")
        self.assertIn(SRC["caption"], self.calls[1][1]["text"])
        self.calls.clear(); self.fail_video = True
        self.assertEqual(bot._render_existing_draft(did, bot.get_draft(did), OWNER), (None, "editable"))
        self.assertEqual([m for m, _ in self.calls], ["sendVideo"])

    def test_long_editable_video_preview_does_not_silently_truncate_text(self):
        mid = bot._send_editable_draft(OWNER, 1, "Title", "&"*1000, "", video="VIDEO_FILE")
        self.assertIsNone(mid)
        self.assertFalse(self.calls)

    def test_vk_chat_does_not_silently_drop_native_video(self):
        did = bot.make_own_draft(SRC, OWNER)
        with patch.object(bot.crosspost, "send_to_vk_chat") as send:
            bot.send_draft_to_vk_chat(did, OWNER)
            send.assert_not_called()
        self.assertIn("вручную", self.sender.call_args.args[1])
        self.assertFalse(bot.get_draft(did).get("vk_chat"))

    def test_private_video_reaches_offer_but_other_users_do_not(self):
        batches = [[{"update_id": 1, "message": copy.deepcopy(SRC)},
                    {"update_id": 2, "message": {**copy.deepcopy(SRC), "chat": {"id": -123, "type": "private"}}}]]
        def updates(*a, **kw):
            if batches: return batches.pop()
            raise KeyboardInterrupt
        class Pool:
            def submit(self, fn): fn()
        with patch.object(bot, "tg_get_updates", side_effect=updates), \
             patch.object(bot, "offer_own_post") as offer, \
             patch.object(bot, "due_scheduled_drafts", return_value=[]), \
             patch.object(bot, "_submit", side_effect=lambda pool, fn, *args: fn(*args) if fn == offer else None):
            with self.assertRaises(KeyboardInterrupt): bot._run_loop(None, {}, Pool(), Pool())
            offer.assert_called_once_with(SRC)


if __name__ == "__main__": unittest.main()
