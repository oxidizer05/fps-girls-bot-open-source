"""Rewrite keeps the draft's media, destination and a usable previous version."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="rewrite_tests_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot

OWNER = bot.OWNER_CHAT_ID
TARGET = -1007000000005


class RewriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patchers = []
        for name, file in [("DRAFTS_PATH", "drafts.json"), ("SETTINGS_PATH", "settings.json")]:
            p = patch.object(bot, name, str(Path(self.temp.name) / file))
            p.start(); self.addCleanup(p.stop)
        self.d = {"id": 245, "title": "astram сыграет за сборную Франции", "body": "Прежний текст",
                  "source_url": "https://x.com/astramcs/status/123", "format": "article", "photos": [],
                  "photo": "saved-photo-file-id", "video": "", "cover_origin": "manual",
                  "control_chat": TARGET, "control_message": 100, "preview_format": "article"}
        bot._save_json(bot.DRAFTS_PATH, [self.d])
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": TARGET, "draft_format": "rich"})
        self.calls = []; self.messages = []
        p = patch.object(bot, "tg_api", side_effect=self.api)
        p.start(); self.addCleanup(p.stop)
        p = patch.object(bot, "tg_send", side_effect=lambda chat, text, **kw: self.messages.append((chat, text)) or [1])
        p.start(); self.addCleanup(p.stop)
        p = patch.object(bot, "ask_claude", return_value="Исправленный текст")
        self.model = p.start(); self.addCleanup(p.stop)

    def api(self, method, **params):
        self.calls.append((method, copy.deepcopy(params)))
        return {"ok": True, "result": {"message_id": 901}}

    def get(self):
        return bot.get_draft(245)

    def rich(self):
        return next(p for method, p in self.calls if method == "sendRichMessage")

    def test_header_toggle_keeps_title_and_survives_rewrite(self):
        self.assertTrue(bot.set_draft_header(245, False, OWNER))
        self.assertTrue(self.get()["hide_title"])
        self.assertEqual(self.get()["title"], self.d["title"])
        self.assertNotIn("heading", [b["type"] for b in self.rich()["rich_message"]["blocks"]])
        self.calls.clear()
        bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertNotIn("heading", [b["type"] for b in self.rich()["rich_message"]["blocks"]])
        self.calls.clear()
        self.assertTrue(bot.set_draft_header(245, True, OWNER))
        self.assertEqual(self.rich()["rich_message"]["blocks"][0]["text"], self.d["title"])

    def test_failed_header_preview_does_not_change_saved_choice(self):
        with patch.object(bot, "_render_existing_draft", return_value=(None, "fail")):
            self.assertFalse(bot.set_draft_header(245, False, OWNER))
        self.assertNotIn("hide_title", self.get())

    def test_hidden_header_manual_edit_keeps_first_line_in_body(self):
        bot.update_draft(245, hide_title=True)
        bot.handle_draft_edit({"chat": {"id": TARGET}, "message_id": 100,
                              "text": "Первая строка\nВторая строка"})
        self.assertEqual(self.get()["body"], "Первая строка\nВторая строка")
        self.assertEqual(self.get()["title"], self.d["title"])

    def test_article_returns_to_draft_channel_with_photo_and_no_private_body_copy(self):
        bot.rewrite_draft(245, "Уточни формулировку", OWNER)
        sent = self.rich()
        self.assertEqual(sent["chat_id"], TARGET)
        self.assertNotIn("reply_markup", sent)
        serialized = str(sent["rich_message"])
        self.assertIn("saved-photo-file-id", serialized)
        self.assertIn("Исправленный текст", serialized)
        saved = self.get()
        self.assertEqual(saved["body"], "Исправленный текст")
        self.assertEqual(saved["photo"], self.d["photo"])
        self.assertEqual(saved["source_url"], self.d["source_url"])
        self.assertEqual(saved["title"], self.d["title"])
        self.assertEqual(saved["control_chat"], TARGET)
        self.assertEqual(saved["control_message"], 901)
        self.assertEqual(saved["edit_message"], 901)
        self.assertEqual(saved["edit_history"][-1]["previous_body"], self.d["body"])
        self.assertEqual(saved["edit_history"][-1]["body"], "Исправленный текст")
        self.assertTrue(all(chat == OWNER for chat, text in self.messages))
        self.assertFalse(any(text == "Исправленный текст" for chat, text in self.messages))

    def test_misrouted_record_prefers_configured_channel_and_preview_needs_no_model(self):
        bot.update_draft(245, control_chat=OWNER, control_message=1331)
        self.assertTrue(bot.show_draft_preview(245, OWNER))
        self.model.assert_not_called()
        self.assertEqual(self.rich()["chat_id"], TARGET)
        self.assertEqual(self.get()["body"], self.d["body"])
        self.assertEqual(self.get()["edit_history"][-1]["operation"], "preview")
        self.assertTrue(any(method == "editMessageReplyMarkup" and p["chat_id"] == OWNER and p["message_id"] == 1331
                            for method, p in self.calls))

    def test_requested_startup_repair_is_targeted_and_not_repeated(self):
        bot.update_draft(245, control_chat=OWNER, control_message=1331)
        with patch.dict(os.environ, {"DRAFT_PREVIEW_REPAIR_IDS": "245,invalid,999"}):
            bot.restore_requested_draft_previews()
            self.assertEqual(self.get()["control_chat"], TARGET)
            self.calls.clear()
            bot.restore_requested_draft_previews()
            self.assertFalse(self.calls)
        self.model.assert_not_called()

    def test_buttons_enabled_only_after_new_body_is_persisted(self):
        enabled = []
        def api(method, **params):
            if method == "editMessageReplyMarkup" and params["message_id"] == 901:
                enabled.append(self.get()["body"])
            return self.api(method, **params)
        with patch.object(bot, "tg_api", side_effect=api):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(enabled, ["Исправленный текст"])

    def test_failure_does_not_store_body_or_close_previous_controls(self):
        with patch.object(bot, "tg_api", return_value={"ok": False}):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.get(), self.d)
        self.assertIn("Прежний текст и кнопки сохранены", self.messages[-1][1])

    def test_failed_native_preview_does_not_turn_into_partial_text_fallback(self):
        def api(method, **params):
            self.calls.append((method, params))
            return {"ok": False} if method == "sendRichMessage" else {"ok": True, "result": {"message_id": 901}}
        with patch.object(bot, "tg_api", side_effect=api):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.get(), self.d)
        self.assertEqual([m for m, _ in self.calls], ["sendRichMessage"])

    def test_editable_photo_failure_does_not_enable_buttons_or_replace_body(self):
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": TARGET, "draft_format": "text"})
        def api(method, **params):
            self.calls.append((method, params))
            return {"ok": False} if method == "sendPhoto" else {"ok": True, "result": {"message_id": 901}}
        with patch.object(bot, "tg_api", side_effect=api):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.get(), self.d)
        self.assertEqual([m for m, _ in self.calls], ["sendPhoto"])

    def test_preview_cannot_send_to_publication_channel(self):
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": bot.CHANNEL_ID, "draft_format": "rich"})
        self.assertFalse(bot.show_draft_preview(245, OWNER))
        self.assertFalse(self.calls)
        self.assertEqual(self.get(), self.d)

    def test_empty_or_failure_output_never_replaces_text(self):
        for output in ("", "   ", "Ничего не нашлось", None):
            self.model.return_value = output
            bot.rewrite_draft(245, "Уточни", OWNER)
            self.assertEqual(self.get(), self.d)
        self.assertFalse(self.calls)

    def test_manual_edit_while_generating_is_not_overwritten(self):
        def generate(*args, **kwargs):
            bot.update_draft(245, body="Ручная правка")
            return "Ответ модели"
        self.model.side_effect = generate
        bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.get()["body"], "Ручная правка")
        self.assertFalse(self.calls)

    def test_source_change_while_sending_leaves_new_preview_without_buttons(self):
        def api(method, **params):
            if method == "sendRichMessage":
                bot.update_draft(245, body="Параллельная правка")
            return self.api(method, **params)
        with patch.object(bot, "tg_api", side_effect=api):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.get()["body"], "Параллельная правка")
        self.assertEqual(self.get()["control_message"], 100)
        self.assertFalse(any(method == "editMessageReplyMarkup" for method, _ in self.calls))

    def test_published_deleted_publishing_and_non_owner_do_not_generate(self):
        bot.rewrite_draft(245, "Уточни", -1)
        for flags in ({"published": {"message_ids": [5001]}}, {"deleted": True}, {"publishing": True}):
            bot._save_json(bot.DRAFTS_PATH, [{**self.d, **flags}])
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.model.assert_not_called()
        self.assertFalse(self.calls)

    def test_schedule_footer_and_video_survive(self):
        when = bot.datetime.now(bot.MSK) + bot.timedelta(days=1)
        footer = "[FPS Girls](https://t.me/fpsgirlschannel)\n#CS2"
        clips = [{"ref": "saved-video-file-id", "caption": "Клип", "external_url": "https://example.com/clip"}]
        bot.update_draft(245, scheduled_at=when.isoformat(), footer=footer, video_clips=clips,
                         video="https://example.com/video.mp4")
        bot.rewrite_draft(245, "Уточни", OWNER)
        saved = self.get()
        self.assertEqual(saved["scheduled_at"], when.isoformat())
        self.assertEqual(saved["footer"], footer)
        self.assertEqual(saved["video_clips"], clips)
        self.assertIn("saved-video-file-id", str(self.rich()))
        self.assertIn("https://example.com/video.mp4", str(self.rich()))

    def test_gallery_keeps_all_images(self):
        photos = [["https://example.com/a.jpg", "A"], ["https://example.com/b.jpg", "B"]]
        bot.update_draft(245, photos=photos, gallery="sources", footer="#art")
        bot.rewrite_draft(245, "Уточни", OWNER)
        for url, caption in photos:
            self.assertIn(url, str(self.rich()))
        self.assertEqual(self.get()["photos"], photos)

    def test_editable_preview_sends_photo_then_text_then_buttons(self):
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": TARGET, "draft_format": "text"})
        bot.rewrite_draft(245, "Уточни", OWNER)
        methods = [method for method, _ in self.calls]
        self.assertEqual(methods[:2], ["sendPhoto", "sendMessage"])
        text = self.calls[1][1]
        self.assertIn("Исправленный текст", text["text"])
        self.assertNotIn("reply_markup", text)
        self.assertEqual(text["chat_id"], TARGET)
        self.assertEqual(self.get()["preview_format"], "editable")

    def test_no_channel_keeps_existing_chat(self):
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": None, "draft_format": "rich"})
        bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertEqual(self.rich()["chat_id"], TARGET)

    def test_busy_and_model_error_leave_original_and_release_lock(self):
        bot._rewrite_lock.acquire()
        try:
            bot.rewrite_draft(245, "Уточни", OWNER)
        finally:
            bot._rewrite_lock.release()
        self.model.assert_not_called()
        self.model.side_effect = RuntimeError("model failed")
        with self.assertRaises(RuntimeError):
            bot.rewrite_draft(245, "Уточни", OWNER)
        self.assertFalse(bot._rewrite_lock.locked())
        self.assertEqual(self.get(), self.d)


if __name__ == "__main__":
    unittest.main()
