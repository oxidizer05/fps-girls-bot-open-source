"""Manual calendar work is delivered privately without calling either platform."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock, RLock
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import manual_publication_plan as plan
import reddit_post
import social_post
from social_api import SocialAPIError


REDDIT = {"title": "The Finals are open", "body": "Teams may register until Friday.",
          "cover_headline": "Open Finals", "cover_subline": "Team registration"}
INSTAGRAM = {"decision": "adapt", "reason": "Есть понятный повод.", "format": "image",
             "caption": "Team registration is open.", "slides": [{"headline": "Open Finals", "text": "Register as a team"}],
             "video_script": "", "asset_notes": "Проверить исходное изображение."}
ORIGINAL = "https://www.example.org/tournament"
CANONICAL = "https://t.me/FPSGirls/912"
PHOTO = "EN_APPROVED_PHOTO_ID"


class Bot:
    OWNER_CHAT_ID = 5
    CHANNEL_ID = -10
    BOT_TOKEN = "testing:token"
    client = None

    def __init__(self, folder):
        self.DATA_DIR = folder
        self.DRAFTS_PATH = Path(folder) / "drafts.json"
        self._drafts_lock = RLock()
        self._reddit_post_lock = Lock()
        self.events = {31: {"id": 31, "title": "Finals", "body": "Teams can register.", "source_url": ORIGINAL}}
        self.tg_api_multipart = Mock(return_value={"ok": True, "result": {"message_id": 17}})
        self.tg_send = Mock(return_value=[18])
        self.tg_api = Mock(return_value={"ok": True})
        self.channel_post_url = Mock(return_value=CANONICAL)

    def get_draft(self, did):
        return deepcopy(self.events.get(did))

    def load_drafts(self):
        return deepcopy(list(self.events.values()))

    def _save_json(self, path, drafts):
        self.events = {draft["id"]: deepcopy(draft) for draft in drafts}

    def _network_draft_source(self, draft, platform):
        if not draft or draft.get("deleted"):
            raise social_post.SocialPostError("Черновик недоступен.")
        url = draft.get("source_url", "")
        return {"title": draft["title"], "body": draft["body"], "source_url": url,
                "awaits_telegram_url": not url, "media_hash": draft.get("photo", ""), "region": "unclear"}


class ManualPlanTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.bot = Bot(folder)
        self.did = 31
        self.due = (datetime.now(plan.MSK) + timedelta(days=1)).replace(second=0, microsecond=0)

    def entry(self, platform):
        return plan.entry(self.bot, platform, self.did)

    def preview(self, platform, mode="text"):
        return plan.draft_preview(self.bot, platform, self.did, mode)[3]

    def prepare_instagram(self):
        draft = self.bot.events[self.did]
        source = self.bot._network_draft_source(draft, "instagram")
        draft["social_posts"] = {"instagram": {"from_draft": True, "version": social_post.VERSION,
                                                "source_hash": reddit_post.source_hash(source), "prepared": deepcopy(INSTAGRAM)}}

    def prepare_reddit(self):
        with patch.object(plan.reddit_post, "prepare", return_value=REDDIT) as prepare:
            self.assertEqual(plan.prepare_reddit(self.bot, self.did), REDDIT)
            self.assertEqual(plan.prepare_reddit(self.bot, self.did), REDDIT)
            prepare.assert_called_once()

    def test_reddit_exact_private_document_and_completion_after_due(self):
        self.prepare_reddit()
        item = self.preview("reddit")
        self.assertEqual(item["text"], "The Finals are open\n\nTeams may register until Friday.\n\n[Source](" + ORIGINAL + ")")
        plan.schedule_preview(self.bot, "reddit", self.did, item, self.due)
        with self.assertRaises(SocialAPIError):
            plan.mark_published(self.bot, "reddit", self.did, now=self.due - timedelta(seconds=1))
        plan.tick(self.bot, now=self.due - timedelta(seconds=1))
        self.bot.tg_api_multipart.assert_not_called()
        plan.tick(self.bot, now=self.due)
        plan.tick(self.bot, now=self.due + timedelta(minutes=1))
        self.bot.tg_api_multipart.assert_called_once()
        method, params, file = self.bot.tg_api_multipart.call_args.args
        self.assertEqual((method, params["chat_id"]), ("sendDocument", str(self.bot.OWNER_CHAT_ID)))
        self.assertEqual(json.loads(params["reply_markup"])["inline_keyboard"][0][0]["url"], reddit_post.SUBMIT_URL)
        self.assertEqual(file["document"][1].decode(), item["text"] + "\n\n-----\n" + item["notes"])
        self.assertEqual(self.entry("reddit")["status"], "manual_due")
        self.assertEqual(plan.delivered_material(self.bot, "reddit", self.did)["text"], item["text"])
        plan.mark_published(self.bot, "reddit", self.did, now=self.due)
        self.assertEqual(self.entry("reddit")["status"], "manual_done")
        self.assertEqual(plan.calendar_rows(self.bot)[0]["sent_at"], self.due.isoformat())
        self.assertNotIn(self.did, plan.active_draft_ids(self.bot))
        with self.assertRaises(SocialAPIError):
            plan.cancel(self.bot, "reddit", self.did)

    def test_instagram_resolves_source_and_cancel_clears_due_reminder(self):
        self.bot.events[self.did]["source_url"] = ""
        self.prepare_instagram()
        item = self.preview("instagram")
        self.assertTrue(item["awaits_telegram_url"])
        plan.schedule_preview(self.bot, "instagram", self.did, item, self.due)
        self.bot.events[self.did]["published"] = {"chat_id": self.bot.CHANNEL_ID, "message_ids": [912]}
        plan.tick(self.bot, now=self.due)
        self.bot.channel_post_url.assert_called_once_with(912)
        payload = plan.delivered_material(self.bot, "instagram", self.did)
        self.assertEqual(payload["text"], "Team registration is open.\n\nSource: " + CANONICAL)
        self.assertFalse(payload["awaits_telegram_url"])
        self.assertIn("Текст карточек", payload["notes"])
        self.assertEqual(self.entry("instagram")["status"], "manual_due")
        plan.cancel(self.bot, "instagram", self.did)
        self.assertIsNone(self.entry("instagram"))
        self.assertIsNone(plan.delivered_material(self.bot, "instagram", self.did))

    def test_missing_link_and_later_edit_require_explicit_review(self):
        self.bot.events[self.did]["source_url"] = ""
        with self.assertRaises(SocialAPIError):
            plan.prepare_reddit(self.bot, self.did)
        self.prepare_instagram()
        plan.schedule_preview(self.bot, "instagram", self.did, self.preview("instagram"), self.due)
        plan.tick(self.bot, now=self.due)
        self.assertEqual(self.entry("instagram")["status"], "waiting_telegram")
        self.bot.tg_api_multipart.assert_not_called()
        self.bot.events[self.did]["published"] = {"chat_id": self.bot.CHANNEL_ID, "message_ids": [912]}
        plan.tick(self.bot, now=self.due + timedelta(minutes=1))
        self.bot.tg_api_multipart.assert_not_called()
        next_due = self.due + timedelta(hours=1)
        plan.schedule_preview(self.bot, "instagram", self.did, self.preview("instagram"), next_due)
        self.bot.events[self.did]["body"] = "Registration closed."
        plan.tick(self.bot, now=next_due)
        self.assertEqual(self.entry("instagram")["status"], "review")
        self.bot.tg_api_multipart.assert_not_called()

    def test_approved_photo_and_duplicate_guard_with_other_platform_independent(self):
        self.bot.events[self.did]["photo"] = PHOTO
        self.prepare_reddit()
        self.prepare_instagram()
        with patch.object(plan.distribution, "image_id", return_value=PHOTO):
            item = self.preview("instagram", "image")
            self.assertEqual(item["images"], [PHOTO])
            plan.schedule_preview(self.bot, "instagram", self.did, item, self.due)
            with self.assertRaises(SocialAPIError):
                plan.schedule_preview(self.bot, "instagram", self.did, item, self.due)
            plan.schedule_preview(self.bot, "reddit", self.did, self.preview("reddit"), self.due)
        plan.tick(self.bot, now=self.due)
        plan.tick(self.bot, now=self.due)
        self.assertEqual(self.bot.tg_api_multipart.call_count, 2)
        self.bot.tg_api.assert_called_once_with("sendPhoto", chat_id=self.bot.OWNER_CHAT_ID, photo=PHOTO,
                                               caption=f"Instagram · #{self.did}: обложка из предпросмотра.")

    def test_unacknowledged_notification_has_no_automatic_retry(self):
        self.prepare_reddit()
        self.bot.tg_api_multipart.return_value = {}
        plan.schedule_preview(self.bot, "reddit", self.did, self.preview("reddit"), self.due)
        plan.tick(self.bot, now=self.due)
        plan.tick(self.bot, now=self.due + timedelta(minutes=60))
        self.assertEqual(self.entry("reddit")["status"], "uncertain")
        self.bot.tg_api_multipart.assert_called_once()


if __name__ == "__main__":
    unittest.main()
