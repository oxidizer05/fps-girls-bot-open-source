"""Selected YouTube Shorts use Apify and the existing draft flow."""

from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fps_girls_bot as bot


VIDEO_ID = "ImT902GtpUY"
SOURCE = f"https://www.youtube.com/shorts/{VIDEO_ID}"
PHOTO = f"https://i.ytimg.com/vi/{VIDEO_ID}/hqdefault.jpg"


class YouTubeShortNewsTests(unittest.TestCase):
    def setUp(self):
        mocks = self.enterContext(ExitStack())
        self.owner = bot.OWNER_CHAT_ID
        self.actor = mocks.enter_context(patch.object(bot, "apify_run"))
        self.model = mocks.enter_context(patch.object(bot, "ask_claude", return_value=(
            '{"title":"Демонстрация 3D","body":"Автор показывает работу с 3D-сценой."}'
        )))
        self.notify = mocks.enter_context(patch.object(bot, "tg_send"))
        self.journal = mocks.enter_context(patch.object(bot, "capture_editorial_link"))
        self.save = mocks.enter_context(patch.object(bot, "add_draft", return_value=41))
        self.preview = mocks.enter_context(patch.object(bot, "send_rich_article", return_value=(20, "rich")))
        self.page = mocks.enter_context(patch.object(bot, "fetch_page_text"))
        mocks.enter_context(patch.object(bot, "draft_chat", return_value=0))
        mocks.enter_context(patch.object(bot, "update_draft"))
        mocks.enter_context(patch.object(bot, "draft_keyboard"))
        mocks.enter_context(patch.object(bot, "_pending_link", {}))
        self.row = {
            "id": VIDEO_ID, "title": "Claude goes 3D", "channelName": "Futurepedia",
            "text": "Описание ролика", "thumbnailUrl": PHOTO,
            "subtitles": [
                {"type": "auto_generated", "language": "ru", "plaintext": "Автоматический трек"},
                {"type": "user_generated", "language": "en", "plaintext": "Creator captions"},
            ],
        }
        self.actor.return_value = [self.row]

    def test_command_sends_one_capped_actor_request_and_previews_sourced_draft(self):
        bot.process_message(self.owner, f"/newslink {SOURCE}?si=share")

        self.actor.assert_called_once_with(
            "streamers/youtube-scraper",
            {
                "startUrls": [{"url": f"https://www.youtube.com/watch?v={VIDEO_ID}"}],
                "transcriptionAndSubtitle": "ALWAYS_SUBTITLES",
                "subtitlesLanguage": "any", "subtitlesFormat": "plaintext",
            },
            timeout=90, dataset_limit=1, run_options={"maxTotalChargeUsd": 0.01, "timeout": 75},
        )
        self.page.assert_not_called()
        context = self.model.call_args.kwargs["extra_context"]
        self.assertIn("Канал: Futurepedia", context)
        self.assertIn("Описание ролика", context)
        self.assertIn("Creator captions", context)
        self.assertNotIn("Автоматический трек", context)
        self.journal.assert_called_once_with(SOURCE, self.owner, context, "youtube_shorts")
        saved = self.save.call_args.kwargs
        self.assertEqual((saved["source_url"], saved["photo"], saved["video"]), (SOURCE, PHOTO, ""))
        self.assertIn(f"[Смотреть оригинал на YouTube]({SOURCE})", self.preview.call_args.args[3])
        self.assertEqual(self.preview.call_args.kwargs["images"], [{"type": "photo", "url": PHOTO}])

    def test_bare_link_keeps_description_if_subtitles_and_model_are_unavailable(self):
        self.row["subtitles"] = None
        self.row["thumbnailUrl"] = None
        self.model.side_effect = RuntimeError("test failure")

        bot.process_message(self.owner, f"https://m.youtube.com/shorts/{VIDEO_ID}")

        self.assertEqual(self.save.call_args.args, ("Claude goes 3D", "Описание ролика"))
        self.assertEqual(self.save.call_args.kwargs["photo"], PHOTO)
        self.assertTrue(any("Субтитры недоступны" in call.args[1] for call in self.notify.call_args_list))

    def test_missing_result_accepts_owner_text_next_and_preserves_original_link(self):
        self.actor.return_value = [dict(self.row, id="SomeOtherId")]
        bot.process_message(self.owner, SOURCE)
        self.assertEqual(bot._pending_link[self.owner], SOURCE)
        self.save.assert_not_called()
        self.model.assert_not_called()

        bot.process_message(self.owner, "Моя расшифровка")

        self.actor.assert_called_once()
        self.assertNotIn(self.owner, bot._pending_link)
        self.assertEqual(self.model.call_args.kwargs["extra_context"], "Моя расшифровка")
        self.assertEqual(self.save.call_args.kwargs["source_url"], SOURCE)

    def test_nonowner_cannot_start_actor(self):
        bot.process_message(self.owner + 1, SOURCE)
        self.actor.assert_not_called()
        self.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
