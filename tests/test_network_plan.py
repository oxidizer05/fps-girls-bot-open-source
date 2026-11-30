"""Calendar approvals, durable receipts and no-repeat provider sends."""

from contextlib import closing, nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apify_x
import crosspost
import network_plan as plan
import reddit_post
import social_post
from social_api import SocialAPI, SocialAPIError, X_CAP


ENV = {
    "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/123/unit-test",
    "FACEBOOK_PAGE_ID": "111",
    "FACEBOOK_PAGE_ACCESS_TOKEN": "unit-test",
    "FACEBOOK_GRAPH_VERSION": "v25.0",
    "X_API_KEY": "unit-test",
    "X_API_SECRET": "unit-test",
    "X_ACCESS_TOKEN": "unit-test",
    "X_ACCESS_TOKEN_SECRET": "unit-test",
    "X_BILLING_LIMIT_CONFIRMED": "true",
}
POST_KEY = 51


class Bot:
    OWNER_CHAT_ID = 10
    CHANNEL_ID = -1002222
    os = os
    crosspost = crosspost

    def __init__(self, data_dir):
        self.DATA_DIR = data_dir
        self.drafts = {POST_KEY: {"title": "News", "body": "Draft body", "source_url": "https://example.org/news"}}
        self.day = "2026-11-20"
        self.tg_send = Mock()
        self.tg_file_url = Mock(return_value="https://api.telegram.org/file/botPRIVATE/photos/example.jpg")

    def get_draft(self, did):
        return deepcopy(self.drafts.get(did))

    def _network_draft_source(self, draft, platform):
        if not draft or draft.get("deleted"):
            raise social_post.SocialPostError("Черновик не найден.")
        return {"title": draft["title"], "body": draft["body"], "source_url": draft["source_url"],
                "awaits_telegram_url": not draft["source_url"], "current_date_msk": self.day, "region": "unclear",
                "media_hash": reddit_post.source_hash([draft.get("photo"), draft.get("localized_image")])}

    def channel_post_url(self, message_id):
        return f"https://t.me/fpsgirlschannel/{message_id}"

    def approve_preview(self, platform, mode="text", did=POST_KEY):
        d = self.drafts[did]
        d.setdefault("social_posts", {})[platform] = {
            "from_draft": True, "version": social_post.VERSION,
            "source_hash": reddit_post.source_hash(self._network_draft_source(d, platform)),
            "prepared": {"decision": "adapt", "format": "text", "reason": "Есть проверенные данные.",
                         "text": "Registration for the tournament has opened."},
        }
        return plan.draft_preview(self, platform, did, mode)[3]


def response(payload, status=200):
    result = Mock(status_code=status, text="opaque")
    result.json.return_value = payload
    return result


class NetworkScheduleTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="network-plan-"))
        self.bot = Bot(folder)
        self.due = (datetime.now(plan.MSK) + timedelta(hours=1)).replace(second=0, microsecond=0)
        self.session = Mock()
        self.publisher = SocialAPI(folder, env=dict(ENV), session=self.session, clock=lambda: self.due.timestamp())
        self.enterContext(patch.object(plan, "SocialAPI", return_value=self.publisher))
        self.enterContext(patch.dict(os.environ, ENV))
        self.transfer = self.enterContext(patch.object(crosspost.requests, "post"))

    def queue(self, platform, mode="text", did=POST_KEY):
        item = self.bot.approve_preview(platform, mode, did)
        plan.schedule_preview(self.bot, platform, did, item, self.due)
        return item

    def posts(self):
        return [request for request in self.session.request.call_args_list if request.args[0] == "POST"]

    def test_facebook_requires_identity_then_sends_exact_preview_once(self):
        self.session.request.side_effect = [response({"id": "111"}), response({"id": "111"}), response({"id": "111_222"})]
        item = self.queue("facebook")
        plan.tick(self.bot, self.due - timedelta(seconds=1))
        self.assertEqual(self.posts(), [])
        self.bot.day = "2026-11-21"
        plan.tick(self.bot, self.due)
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.posts()[0].kwargs["json"], {"message": item["text"]})
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sent")
        row, = plan.calendar_rows(self.bot)
        self.assertEqual((row["platform"], row["state"]), ("facebook", "sent"))
        self.assertIsNotNone(row["sent_at"])
        self.assertEqual(self.publisher.publish("facebook", POST_KEY, item["text"]), "https://www.facebook.com/111/posts/222")
        self.assertEqual(len(self.posts()), 1)

    def test_facebook_auth_failure_and_stale_final_guard_never_send(self):
        self.session.request.return_value = response({}, status=401)
        with self.assertRaisesRegex(SocialAPIError, "HTTP 401"):
            self.queue("facebook")
        self.assertIsNone(plan.entry(self.bot, "facebook", POST_KEY))

        def account(*args, **kwargs):
            if self.session.request.call_count > 2:
                self.bot.drafts[POST_KEY]["body"] = "New body"
            return response({"id": "111"})

        self.session.request.side_effect = account
        self.queue("facebook")
        plan.tick(self.bot, self.due)
        self.assertFalse(self.posts())
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "review")

    def test_facebook_uses_the_approved_clip_and_confirms_the_same_upload(self):
        clip = "https://video.twimg.com/example/clip.mp4"
        self.bot.drafts[POST_KEY]["video"] = clip
        local = Path(self.bot.DATA_DIR) / "clip.mp4"
        local.write_bytes(b"the approved clip")
        confirmed = {"id": "789", "status": {"video_status": "ready",
                     "publishing_phase": {"status": "complete", "publish_status": "published"}}}
        processing = {"id": "789", "status": {"video_status": "processing",
                      "publishing_phase": {"status": "not_started"}}}

        def upload(method, url, **kwargs):
            self.assertEqual((method, url), ("POST", "https://graph-video.facebook.com/v25.0/111/videos"))
            self.assertEqual(kwargs["data"], {"description": item["text"], "published": "true"})
            filename, content, mime = kwargs["files"]["source"]
            self.assertEqual((filename, content.read(), mime), ("clip.mp4", b"the approved clip", "video/mp4"))
            return response({"id": "789"})

        responses = iter([response({"id": "111"}), response({"id": "111"}), upload,
                          response(processing), response(confirmed)])

        def request(*args, **kwargs):
            result = next(responses)
            return result(*args, **kwargs) if result is upload else result

        self.session.request.side_effect = request
        item = self.queue("facebook", mode="video")
        self.assertEqual(item["videos"], [clip])
        with patch.object(plan.facebook_clip_media, "downloaded_clip", return_value=nullcontext(local)) as download:
            plan.tick(self.bot, self.due)
            self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sending")
            self.bot.tg_send.assert_not_called()
            plan.tick(self.bot, self.due + timedelta(seconds=35))
            self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sending")
            # A restart left the last attempt in "sending" after Meta returned its video ID.
            with plan._database(self.bot) as db:
                db.execute("UPDATE queue SET state='sending' WHERE platform='facebook'")
            plan.tick(self.bot, self.due + timedelta(minutes=20))
        download.assert_called_once_with(self.bot, clip)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.session.request.call_args.args, ("GET", "https://graph.facebook.com/v25.0/789"))
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sent")
        self.assertIn("https://www.facebook.com/watch/?v=789", self.bot.tg_send.call_args.args[1])

    def test_facebook_clip_review_never_falls_back_to_text(self):
        d = self.bot.drafts[POST_KEY]
        d["video"] = "https://video.twimg.com/example/clip.mp4"
        self.session.request.return_value = response({"id": "111"})
        old_preview = self.queue("facebook")
        d["social_posts"]["facebook"]["clip_revision"] = "confirmed-video-facts"
        with self.assertRaisesRegex(SocialAPIError, "Видео и текст"):
            plan.draft_preview(self.bot, "facebook", POST_KEY)
        with self.assertRaisesRegex(SocialAPIError, "Видео и текст"):
            plan.schedule_preview(self.bot, "facebook", POST_KEY, old_preview, self.due)
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "review")
        video = plan.draft_preview(self.bot, "facebook", POST_KEY, "video")[3]
        plan.schedule_preview(self.bot, "facebook", POST_KEY, video, self.due)
        with patch.object(plan.facebook_clip_media, "downloaded_clip",
                          side_effect=social_post.SocialPostError("Не удалось скачать клип.")):
            plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "review")
        self.assertFalse(self.posts())

    def test_facebook_repost_reuses_confirmed_text_and_preserves_original_receipt(self):
        d = self.bot.drafts[POST_KEY]
        d["video"] = "https://video.twimg.com/example/clip.mp4"
        self.session.request.side_effect = [response({"id": "111"}), response({"id": "111"}), response({"id": "111_222"})]
        original = self.queue("facebook")
        plan.tick(self.bot, self.due)
        self.bot.day = "2026-11-21"
        item = plan.facebook_repost_preview(self.bot, POST_KEY)
        self.assertEqual((item["text"], item["videos"], item["mode"]), (original["text"], [d["video"]], "video"))
        self.assertEqual(item["repost_of"], "https://www.facebook.com/111/posts/222")
        self.assertEqual(len(self.posts()), 1)

        due = self.due + timedelta(minutes=5)
        account = response({"id": "111"})
        self.session.request.side_effect = None
        self.session.request.return_value = account
        plan.schedule_preview(self.bot, "facebook", POST_KEY, item, due)
        self.assertIsNone(plan.facebook_repost_preview(self.bot, POST_KEY))
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "queued")
        self.assertEqual([row["state"] for row in plan.calendar_rows(self.bot)], ["queued"])
        with self.assertRaises(SocialAPIError):
            plan.schedule_preview(self.bot, "facebook", POST_KEY, item, due)
        plan.cancel(self.bot, "facebook", POST_KEY)
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sent")
        self.assertEqual([row["state"] for row in plan.calendar_rows(self.bot)], ["sent"])
        self.assertEqual(plan.facebook_repost_preview(self.bot, POST_KEY), item)

        plan.schedule_preview(self.bot, "facebook", POST_KEY, item, due)
        confirmed = {"id": "789", "status": {"video_status": "ready",
                     "publishing_phase": {"status": "complete", "publish_status": "published"}}}
        self.session.request.side_effect = [account, response({"id": "789"}), response(confirmed)]
        path = Path(self.bot.DATA_DIR) / "clip.mp4"
        path.write_bytes(b"clip")
        with patch.object(plan.facebook_clip_media, "downloaded_clip", return_value=nullcontext(path)):
            plan.tick(self.bot, due)
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sending")
        plan.tick(self.bot, due + timedelta(minutes=1))
        self.assertEqual(plan.entry(self.bot, "facebook", POST_KEY)["status"], "sent")
        self.assertEqual(plan._receipt(self.bot, "facebook", POST_KEY)["url"], item["repost_of"])
        self.assertIsNone(plan.facebook_repost_preview(self.bot, POST_KEY))
        self.assertEqual([post.args[1].rsplit("/", 1)[-1] for post in self.posts()], ["feed", "videos"])
        self.assertEqual(self.posts()[-1].kwargs["data"]["description"], original["text"])
        self.assertIn("https://www.facebook.com/watch/?v=789", self.bot.tg_send.call_args.args[1])
        self.assertEqual([row["state"] for row in plan.calendar_rows(self.bot)], ["sent"])

    def test_discord_strict_images_do_not_degrade_to_a_text_post(self):
        image = "TELEGRAM_IMAGE_ID"
        self.bot.drafts[POST_KEY]["photo"] = image
        with patch.object(plan.selected_publish, "media", return_value=[image]):
            self.queue("discord", mode="image")
        with patch.object(crosspost, "_download", side_effect=requests.Timeout("opaque")):
            plan.tick(self.bot, self.due)
        self.transfer.assert_not_called()
        self.assertEqual(plan.entry(self.bot, "discord", POST_KEY)["status"], "review")
        with patch.object(plan.selected_publish, "media", return_value=[image]):
            self.queue("discord", mode="image")
        self.transfer.return_value = response({}, status=413)
        with patch.object(crosspost, "_download", return_value=b"image"):
            plan.tick(self.bot, self.due)
        self.transfer.assert_called_once()
        self.assertTrue(self.transfer.call_args.kwargs["files"])
        self.assertEqual(plan.entry(self.bot, "discord", POST_KEY)["status"], "review")

    def test_discord_with_image_reports_receipt_only_if_post_was_accepted(self):
        image = "TELEGRAM_IMAGE_ID"
        self.bot.drafts[POST_KEY]["photo"] = image
        with patch.object(plan.selected_publish, "media", return_value=[image]):
            item = self.queue("discord", mode="image")
        self.transfer.return_value = response({"id": "787"})
        with patch.object(crosspost, "_download", return_value=b"image"):
            plan.tick(self.bot, self.due)
        self.assertIn(item["text"].split("\n")[0], self.transfer.call_args.kwargs["data"]["payload_json"])
        self.assertEqual(list(self.transfer.call_args.kwargs["files"]), ["files[0]"])
        self.assertEqual(plan.entry(self.bot, "discord", POST_KEY)["status"], "sent")

    def test_future_x_slot_rechecks_budget_before_a_paid_request(self):
        self.assertEqual(plan.budget(self.bot), {"remaining": 5.0, "limit": 5.0, "max_cost": 0.21})
        self.queue("x")
        with closing(self.publisher._db()) as db, db:
            db.execute("INSERT INTO budget VALUES (?,?)", (self.due.timestamp() - 1, X_CAP - 1000))
        plan.tick(self.bot, self.due)
        self.session.request.assert_not_called()
        self.assertEqual(plan.entry(self.bot, "x", POST_KEY)["status"], "review")
        with self.assertRaisesRegex(SocialAPIError, "бюджета"):
            self.queue("x")

    def test_apify_pending_verifies_existing_run_with_exact_outgoing_text(self):
        self.publisher.env["X_PUBLISH_PROVIDER"] = "apify"
        self.publisher.env["APIFY_TOKEN"] = "unit-test"
        self.publisher.env["X_AUTH_TOKEN"] = "unit-test"
        adapter = Mock()
        adapter.start.return_value = "existing-run"
        adapter.result.side_effect = [apify_x.StillRunning("Запущено"),
                                      {"url": "https://x.com/FPS_Girls_/status/321", "cost_usd": "0.001"}]
        with patch.object(apify_x, "ApifyX", return_value=adapter):
            item = self.queue("x")
            plan.tick(self.bot, self.due)
            self.assertEqual(plan.entry(self.bot, "x", POST_KEY)["status"], "sending")
            self.bot.drafts[POST_KEY]["body"] = "Changed after the request."
            plan.tick(self.bot, self.due + timedelta(seconds=35))
            plan.tick(self.bot, self.due + timedelta(minutes=1))
        adapter.start.assert_called_once_with(item["text"])
        self.assertEqual(adapter.result.call_count, 2)
        self.assertEqual(adapter.result.call_args.args, ("existing-run", item["text"]))
        self.assertEqual(plan.entry(self.bot, "x", POST_KEY)["status"], "sent")

    def test_unknown_official_x_write_stays_blocked_across_ticks(self):
        self.queue("x")
        self.session.request.side_effect = [response({"data": {"id": "33", "username": "FPS_Girls_"}}),
                                            requests.Timeout("opaque")]
        plan.tick(self.bot, self.due)
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(plan.entry(self.bot, "x", POST_KEY)["status"], "uncertain")
        with self.assertRaises(SocialAPIError):
            plan.cancel(self.bot, "x", POST_KEY)

    def test_telegram_source_is_only_inserted_after_publication_and_new_slot(self):
        self.bot.drafts[POST_KEY]["source_url"] = ""
        self.queue("x")
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, "x", POST_KEY)["status"], "waiting_telegram")
        self.assertFalse(self.posts())
        self.bot.drafts[POST_KEY]["published"] = {"chat_id": self.bot.CHANNEL_ID, "message_ids": [222]}
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertFalse(self.posts())
        self.due += timedelta(hours=1)
        self.queue("x")
        self.session.request.side_effect = [response({"data": {"id": "33", "username": "FPS_Girls_"}}),
                                            response({"data": {"id": "222"}})]
        plan.tick(self.bot, self.due)
        self.assertEqual(self.posts()[0].kwargs["json"], {
            "text": "Registration for the tournament has opened.\n\nSource: https://t.me/fpsgirlschannel/222",
        })

    def test_same_post_has_separate_platform_dates_and_can_cancel_one(self):
        self.session.request.return_value = response({"id": "111"})
        self.queue("facebook")
        self.queue("discord")
        self.assertEqual(plan.active_draft_ids(self.bot), {POST_KEY})
        plan.cancel(self.bot, "facebook", POST_KEY)
        self.assertEqual([(row["platform"], row["state"]) for row in plan.calendar_rows(self.bot)],
                         [("discord", "queued")])


if __name__ == "__main__":
    unittest.main()
