"""Owner-selected Telegram posts use the existing private draft flow."""

from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fps_girls_bot as bot


SOURCE = "https://t.me/test_channel/273"
CLIP = "https://cdn1.telesco.pe/file/clip.mp4?token=fixture"
PHOTO = "https://cdn4.telesco.pe/file/photo"


class TelegramLinkNewsTests(unittest.TestCase):
    def setUp(self):
        patches = self.enterContext(ExitStack())
        self.owner = bot.OWNER_CHAT_ID
        self.fetch = patches.enter_context(patch.object(bot.telegram_link, "fetch"))
        self.download = patches.enter_context(patch.object(bot.telegram_link, "download_media"))
        self.draft = patches.enter_context(patch.object(bot, "send_article_draft", return_value=274))
        self.journal = patches.enter_context(patch.object(bot, "capture_editorial_link", return_value="example"))
        self.generate = patches.enter_context(patch.object(bot, "ask_claude", return_value='{"title":"Набор в CS2","body":"Открыт набор в состав."}'))
        self.notify = patches.enter_context(patch.object(bot, "tg_send"))
        self.send = patches.enter_context(patch.object(bot, "tg_api"))
        self.page = patches.enter_context(patch.object(bot, "fetch_page_text"))
        patches.enter_context(patch.object(bot, "_pending_link", {}))

    def test_bare_telegram_link_uses_the_exact_caption_and_reusable_attachments(self):
        text = "Набор в состав CS2 открыт."
        self.fetch.return_value = {"url": SOURCE, "channel": "Тест", "text": text,
                                   "image": PHOTO, "video": CLIP}
        self.download.side_effect = [(b"photo", "image/jpeg"), (b"video", "video/mp4")]
        with patch.object(bot, "upload_photo_bytes", return_value="PHOTO_FILE_ID"), \
             patch.object(bot, "tg_api_multipart", return_value={"result": {
                 "message_id": 20, "video": {"file_id": "VIDEO_FILE_ID"}}}) as upload:
            bot.process_message(self.owner, "/newslink t.me/test_channel/273?single")
        self.fetch.assert_called_once_with(SOURCE + "?single")
        self.page.assert_not_called()
        self.assertEqual(self.generate.call_args.kwargs["extra_context"], text)
        self.journal.assert_called_with(SOURCE, self.owner, text, "telegram_post")
        self.assertEqual(upload.call_args.args[2]["video"], ("telegram.mp4", b"video", "video/mp4"))
        self.send.assert_called_once_with("deleteMessage", chat_id=self.owner, message_id=20)
        saved = self.draft.call_args.args[1]
        self.assertEqual(self.draft.call_args.kwargs, {"selected_source": True})
        self.assertEqual((saved["source_url"], saved["photo"], saved["video"]),
                         (SOURCE, "PHOTO_FILE_ID", "VIDEO_FILE_ID"))

    def test_media_only_post_is_a_draft_without_model_invention(self):
        self.fetch.return_value = {"url": SOURCE, "channel": "Тест", "text": "",
                                   "image": PHOTO, "video": ""}
        self.download.return_value = b"photo", "image/jpeg"
        with patch.object(bot, "upload_photo_bytes", return_value="PHOTO_FILE_ID"):
            self.assertEqual(bot.run_link_news(SOURCE, self.owner), 274)
        self.generate.assert_not_called()
        saved = self.draft.call_args.args[1]
        self.assertEqual((saved["body"], saved["photo"], saved["source_url"]),
                         ("", "PHOTO_FILE_ID", SOURCE))

    def forward(self, message):
        with patch.object(bot, "_submit", side_effect=lambda pool, fn, *args: fn(*args)), \
             patch.object(bot, "draft_chat", return_value=-1007000000002):
            return bot._accept_telegram_news_forward(message, self.owner, None)

    def test_unsolicited_public_clip_becomes_sourced_editorial_draft(self):
        channel = {"id": -1007000000001, "type": "channel", "username": "test_channel"}
        msg = {"message_id": 980, "forward_origin": {"type": "channel", "chat": channel, "message_id": 273},
               "caption": "эйсик", "video": {"file_id": "ORIGINAL_VIDEO"}}
        self.assertTrue(self.forward(msg))
        item = self.draft.call_args.args[1]
        self.assertEqual((item["video"], item["source_url"]), ("ORIGINAL_VIDEO", SOURCE))
        self.assertFalse(item.get("own"))
        self.assertIn(f"[Источник]({SOURCE})", bot.article.build_footer(item["source_url"], item["tags"]))
        self.assertEqual(self.generate.call_args.kwargs["extra_context"], "эйсик")
        self.assertEqual(self.draft.call_args.kwargs, {"selected_source": True})
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_legacy_forward_keeps_largest_original_photo_without_inventing_caption(self):
        msg = {"forward_from_chat": {"id": -1007000000001, "type": "channel", "username": "test_channel"},
               "forward_from_message_id": 273,
               "photo": [{"width": 90, "height": 60, "file_id": "small"},
                         {"width": 900, "height": 600, "file_id": "large"}]}
        self.assertTrue(self.forward(msg))
        item = self.draft.call_args.args[1]
        self.assertEqual((item["photo"], item["body"], item["source_url"]), ("large", "", SOURCE))
        self.generate.assert_not_called()

    def test_external_forward_exclusions_and_confirmation(self):
        channel = {"id": -1007000000001, "type": "channel", "username": "test_channel"}
        msg = {"message_id": 980, "forward_origin": {"chat": channel, "message_id": 273}, "text": "Текст"}
        for cid in (bot.CHANNEL_ID, -1007000000002):
            with self.subTest(cid=cid):
                self.assertFalse(self.forward({**msg, "forward_origin": {"chat": {**channel, "id": cid}, "message_id": 273}}))
        self.assertFalse(self.forward({**msg, "media_group_id": "album"}))
        private = {**msg, "forward_origin": {"chat": {**channel, "username": None}, "message_id": 273}}
        self.assertFalse(self.forward(private))
        self.assertTrue(bot.handle_forwarded(private, self.owner))
        rows = self.send.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertEqual([b["callback_data"] for row in rows for b in row], [f"dc:{channel['id']}"])
        self.assertTrue(self.forward({**msg, "has_protected_content": True}))
        self.assertTrue(self.forward({**msg, "text": "", "caption": "Файл", "document": {"file_id": "DOC"}}))
        self.draft.assert_not_called()
        self.generate.assert_not_called()

    def test_unavailable_post_waits_for_owner_forward_and_reuses_original_file(self):
        private = "https://t.me/c/12345678/99"
        self.fetch.return_value = None
        bot.run_link_news(private, self.owner)
        self.page.assert_not_called()
        self.draft.assert_not_called()
        self.assertEqual(bot._pending_link[self.owner], private)
        message = {"forward_origin": {"type": "channel", "chat": {"type": "channel", "title": "Закрытый канал"},
                                      "message_id": 99},
                   "caption": "Короткая подпись.", "video": {"file_id": "FORWARDED_FILE_ID"}}
        with patch.object(bot, "_submit", side_effect=lambda pool, fn, *args: fn(*args)):
            self.assertFalse(bot._accept_telegram_news_forward(message, self.owner + 1, None))
            self.assertTrue(bot._accept_telegram_news_forward(message, self.owner, None))
            self.assertFalse(bot._accept_telegram_news_forward(message, self.owner, None))
        self.assertNotIn(self.owner, bot._pending_link)
        self.download.assert_not_called()
        saved = self.draft.call_args.args[1]
        self.assertEqual((saved["source_url"], saved["video"]), ("", "FORWARDED_FILE_ID"))


if __name__ == "__main__":
    unittest.main()
