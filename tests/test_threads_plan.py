"""Calendar and existing Threads publisher share one durable publication ledger."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reddit_post
import social_post
import threads_discussion_alt
from social_api import SocialAPIError
from threads_api import ThreadsPublisher
import threads_plan as plan


VIDEO_URL = "https://video.twimg.com/example/v.mp4?tag=21"
MAIN_URL = "https://www.threads.com/@fps_girls_/post/ABC"
POLL_URL = "https://www.threads.com/@fps_girls_/post/DEF"


class Bot:
    OWNER_CHAT_ID = 1
    CHANNEL_ID = -100101

    def __init__(self, data_dir):
        self.DATA_DIR = data_dir
        self.draft = {"title": "News", "body": "Draft body", "source_url": "https://example.org/news"}
        self.region = "international"
        self.day = "2026-11-20"
        self.tg_send = Mock()

    def get_draft(self, did):
        return deepcopy(self.draft)

    def _threads_draft_source(self, draft):
        return {"title": draft["title"], "body": draft["body"], "source_url": draft["source_url"],
                "awaits_telegram_url": not draft["source_url"], "region": self.region,
                "current_date_msk": self.day, "routing_advice": []}

    def channel_post_url(self, message_id):
        return f"https://t.me/fpsgirlschannel/{message_id}"

    def approve_preview(self):
        source = self._threads_draft_source(self.draft)
        self.draft["social_posts"] = {"threads": {
            "from_draft": True, "version": social_post.VERSION,
            "source_hash": reddit_post.source_hash(source),
            "prepared": {"decision": "adapt", "format": "text", "reason": "Есть повод обсудить формат.",
                         "text": "A tournament announced its new format."},
        }}
        return plan.draft_preview(self, 51)[3]

    def approve_discussion(self):
        source = self._threads_draft_source(self.draft)
        self.draft["threads_discussion_alt"] = {
            "version": threads_discussion_alt.VERSION, "source": plan.stable_source(source),
            "region": self.region, "skip_reason": "Материалу не хватает контекста.",
            "prepared": {"lead": "A clip at the end of a round raises a pressure dilemma.",
                         "question": "In a tense 1v1, would you push now or take one beat to reread?",
                         "options": ["Commit now", "Take a beat"]},
        }
        return plan.discussion_preview(self, 51)[3]


def response(value):
    result = Mock(status_code=200)
    result.json.return_value = value
    return result


def successful_responses():
    return [response({"id": "123", "username": "fps_girls_"}), response({"data": []}),
            response({"id": "100"}), response({"id": "100", "status": "FINISHED"}),
            response({"id": "200"}),
            response({"id": "200", "username": "fps_girls_", "permalink": "https://www.threads.com/@fps_girls_/post/ABC"})]


def video_responses():
    result = successful_responses()
    result[-1].json.return_value["media_type"] = "VIDEO"
    return result


def reply_responses():
    return [*successful_responses()[:2], response({"id": "101"}), response({"id": "101", "status": "FINISHED"}),
            response({"id": "201"}), response({"id": "201", "username": "fps_girls_", "permalink": POLL_URL,
                                                "poll_attachment": {"option_a": "Commit now", "option_b": "Take a beat"}})]


class ThreadsScheduleTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="threads-calendar-"))
        self.bot = Bot(folder)
        self.due = datetime.now(plan.MSK) + timedelta(hours=1)
        self.session = Mock()
        self.publisher = ThreadsPublisher(folder, env={"THREADS_USER_ID": "123", "THREADS_ACCESS_TOKEN": "test"},
                                          session=self.session, sleep=Mock(), clock=lambda: self.due.timestamp())
        self.enterContext(patch.object(plan, "ThreadsPublisher", return_value=self.publisher))

    def queue(self):
        item = self.bot.approve_preview()
        plan.schedule_preview(self.bot, 51, item, self.due)
        return item

    def posted(self):
        return [call for call in self.session.request.call_args_list if call.args[0] == "POST"]

    def queue_video(self):
        self.bot.draft["video"] = VIDEO_URL
        self.bot.approve_discussion()
        item = plan.video_discussion_preview(self.bot, 51)[3]
        plan.schedule_preview(self.bot, 51, item, self.due)
        return item

    def test_queue_exact_text_once_and_reconcile_provider_receipt(self):
        item = self.queue()
        self.assertEqual(plan.active_draft_ids(self.bot), {51})
        self.assertEqual(plan.entry(self.bot, 51)["status"], "queued")
        with self.assertRaisesRegex(SocialAPIError, "уже есть"):
            plan.schedule_preview(self.bot, 51, item, self.due + timedelta(hours=1))
        plan.tick(self.bot, self.due - timedelta(seconds=1))
        self.assertFalse(self.posted())
        self.bot.day = "2026-11-21"
        self.bot.region = "cis"
        self.session.request.side_effect = successful_responses()
        plan.tick(self.bot, self.due)
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertEqual(self.posted()[0].kwargs["data"]["text"], item["text"])
        self.assertEqual(len(self.posted()), 2)
        self.assertEqual(self.publisher.publish(51, item["text"]), "https://www.threads.com/@fps_girls_/post/ABC")
        self.assertEqual(len(self.posted()), 2)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sent")
        self.assertEqual(list(plan.calendar_rows(self.bot))[0]["sent_at"], self.due.isoformat())
        self.assertEqual(plan.active_draft_ids(self.bot), set())

    def test_missing_telegram_link_requires_new_slot_then_substitutes_real_permalink(self):
        self.bot.draft["source_url"] = ""
        item = self.queue()
        plan.tick(self.bot, self.due)
        self.assertFalse(self.posted())
        self.assertEqual(plan.entry(self.bot, 51)["status"], "waiting_telegram")
        self.bot.draft["published"] = {"message_ids": [159], "chat_id": self.bot.CHANNEL_ID}
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertFalse(self.posted())
        self.due += timedelta(minutes=30)
        plan.schedule_preview(self.bot, 51, item, self.due)
        self.session.request.side_effect = successful_responses()
        plan.tick(self.bot, self.due)
        self.assertEqual(self.posted()[0].kwargs["data"]["text"],
                         "A tournament announced its new format.\n\nSource: https://t.me/fpsgirlschannel/159")

    def test_change_while_container_is_prepared_prevents_publish(self):
        self.queue()
        calls = iter(successful_responses()[:4])

        def request(method, path, **kwargs):
            if path.endswith("/100"):
                self.bot.draft["body"] = "Edited body"
            return next(calls)

        self.session.request.side_effect = request
        plan.tick(self.bot, self.due)
        self.assertEqual(len(self.posted()), 1)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "review")

    def test_stale_worker_claim_cannot_publish_or_overwrite_recovered_state(self):
        self.queue()
        calls = iter(successful_responses()[:4])

        def request(method, path, **kwargs):
            if path.endswith("/100"):
                # Simulate another worker recovering this stalled job after restart.
                self.assertEqual(plan._claim(self.bot, self.due + timedelta(minutes=11))[1], [(51, "uncertain")])
            return next(calls)

        self.session.request.side_effect = request
        plan.tick(self.bot, self.due)
        self.assertEqual(len(self.posted()), 1)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "uncertain")

    def test_unknown_final_response_blocks_repeat(self):
        item = self.queue()
        self.session.request.side_effect = [*successful_responses()[:4], requests.Timeout("opaque")]
        plan.tick(self.bot, self.due)
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertEqual(len(self.posted()), 2)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "uncertain")
        with self.assertRaises(SocialAPIError):
            plan.schedule_preview(self.bot, 51, item, self.due + timedelta(hours=1))
        with self.assertRaises(SocialAPIError):
            plan.cancel(self.bot, 51)

    def test_container_ready_retry_reuses_existing_container(self):
        self.queue()
        self.session.request.side_effect = [*successful_responses()[:3], response({"id": "100", "status": "IN_PROGRESS"})]
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "queued")
        plan.tick(self.bot, self.due + timedelta(seconds=64))
        self.assertEqual(len(self.posted()), 1)
        good = successful_responses()
        self.session.request.side_effect = [*good[:2], *good[3:]]
        self.due += timedelta(seconds=65)
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sent")
        self.assertEqual(len(self.posted()), 2)
        self.assertTrue(self.posted()[1].args[1].endswith("/threads_publish"))

    def test_cancel_leaves_no_due_job_or_calendar_row(self):
        self.queue()
        plan.cancel(self.bot, 51)
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.active_draft_ids(self.bot), set())
        self.assertIsNone(plan.entry(self.bot, 51))
        self.assertFalse(list(plan.calendar_rows(self.bot)))
        self.assertFalse(self.posted())

    def test_poll_snapshot_sends_exact_approved_options_after_resolving_source(self):
        self.bot.draft["source_url"] = ""
        item = self.bot.approve_discussion()
        plan.schedule_preview(self.bot, 51, item, self.due)
        self.bot.draft["published"] = {"message_ids": [159], "chat_id": self.bot.CHANNEL_ID}
        self.bot.region = "cis"
        self.bot.day = "2026-11-21"
        responses = successful_responses()
        responses[-1].json.return_value["poll_attachment"] = {"option_a": "Commit now", "option_b": "Take a beat"}
        self.session.request.side_effect = responses
        plan.tick(self.bot, self.due)
        self.assertEqual(len(self.posted()), 2)
        payload = self.posted()[0].kwargs["data"]
        self.assertEqual(json.loads(payload["poll_attachment"]), {"option_a": "Commit now", "option_b": "Take a beat"})
        self.assertIn(item["prepared"]["question"], payload["text"])
        self.assertTrue(payload["text"].endswith("Source: https://t.me/fpsgirlschannel/159"))
        self.assertNotIn("link_attachment", payload)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sent")

    def test_edited_poll_options_stop_publish_after_container_creation(self):
        item = self.bot.approve_discussion()
        plan.schedule_preview(self.bot, 51, item, self.due)
        calls = iter(successful_responses()[:4])

        def changed_poll(method, path, **kwargs):
            if path.endswith("/100"):
                self.bot.draft["threads_discussion_alt"]["prepared"]["options"][1] = "Reread the situation"
            return next(calls)

        self.session.request.side_effect = changed_poll
        plan.tick(self.bot, self.due)
        self.assertEqual(len(self.posted()), 1)
        self.assertTrue(self.posted()[0].args[1].endswith("/threads"))
        self.assertEqual(plan.entry(self.bot, 51)["status"], "review")

    def test_video_discussion_selects_public_media_and_binds_original(self):
        self.bot.draft.update(video="telegram-file-id", video_clips=[
            {"ref": "https://api.telegram.org/file/bot123:secret/video.mp4"}, {"ref": VIDEO_URL}])
        self.bot.approve_discussion()
        item = plan.video_discussion_preview(self.bot, 51)[3]
        self.assertEqual(item["videos"], [VIDEO_URL])
        self.assertEqual(item["text"], "A clip at the end of a round raises a pressure dilemma.\n\n"
                         "Poll in the first reply.\n\nSource: https://example.org/news")
        self.bot.draft["video_clips"].pop()
        with self.assertRaisesRegex(SocialAPIError, "MP4 или MOV"):
            plan.video_discussion_preview(self.bot, 51)
        self.bot.draft["source_url"] = ""
        self.bot.approve_discussion()
        with self.assertRaisesRegex(SocialAPIError, "ссылка на оригинал"):
            plan.video_discussion_preview(self.bot, 51)

    def test_video_and_poll_use_exact_order_and_two_confirmed_receipts_once(self):
        item = self.queue_video()
        self.session.request.side_effect = video_responses() + reply_responses()
        plan.tick(self.bot, self.due - timedelta(seconds=1))
        self.assertFalse(self.posted())
        plan.tick(self.bot, self.due)
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        video, publish_video, poll, publish_poll = self.posted()
        self.assertEqual(video.kwargs["data"], {"text": item["video_caption"], "media_type": "VIDEO", "video_url": VIDEO_URL})
        self.assertEqual(publish_video.kwargs["data"], {"creation_id": "100"})
        self.assertEqual(poll.kwargs["data"]["reply_to_id"], "200")
        self.assertEqual(poll.kwargs["data"]["text"], item["poll_text"])
        self.assertEqual(json.loads(poll.kwargs["data"]["poll_attachment"]),
                         {"option_a": "Commit now", "option_b": "Take a beat"})
        self.assertEqual(publish_poll.kwargs["data"], {"creation_id": "101"})
        self.assertEqual(plan.entry(self.bot, 51), {"status": "sent", "scheduled_at": self.due.isoformat(),
                                                   "main_url": MAIN_URL, "poll_url": POLL_URL})
        self.assertEqual(list(plan.calendar_rows(self.bot))[0]["state"], "sent")

    def test_unknown_reply_after_confirmed_video_is_partial_and_never_retried(self):
        self.queue_video()
        self.session.request.side_effect = video_responses() + reply_responses()[:4] + [requests.Timeout("opaque")]
        plan.tick(self.bot, self.due)
        self.assertEqual(plan.entry(self.bot, 51), {"status": "partial", "scheduled_at": self.due.isoformat(),
                                                   "main_url": MAIN_URL, "can_retry_poll": False})
        self.assertEqual(list(plan.calendar_rows(self.bot))[0]["state"], "partial")
        with self.assertRaises(SocialAPIError):
            plan.retry_poll(self.bot, 51)
        with self.assertRaises(SocialAPIError):
            plan.cancel(self.bot, 51)
        plan.tick(self.bot, self.due + timedelta(minutes=30))
        self.assertEqual(len(self.posted()), 4)

    def test_rejected_reply_can_be_requeued_without_sending_another_video(self):
        self.queue_video()
        rejected = Mock(status_code=400)
        self.session.request.side_effect = video_responses() + reply_responses()[:2] + [rejected]
        plan.tick(self.bot, self.due)
        self.assertTrue(plan.entry(self.bot, 51)["can_retry_poll"])
        plan.retry_poll(self.bot, 51)
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sending")
        self.session.request.side_effect = reply_responses()
        plan.tick(self.bot, self.due + timedelta(minutes=1))
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sent")
        self.assertEqual(sum(call.kwargs["data"].get("media_type") == "VIDEO" for call in self.posted()), 1)

    def test_crash_after_video_receipt_recovers_only_reply(self):
        item = self.queue_video()
        self.session.request.side_effect = video_responses()
        self.publisher.publish(51, item["video_caption"], video_url=item["video_url"])
        with plan._database(self.bot) as db:
            db.execute("UPDATE queue SET state='sending',attempt_at=?,attempts=1 WHERE did=51", (self.due.isoformat(),))
        self.assertEqual(list(plan.calendar_rows(self.bot))[0]["state"], "sending")
        self.session.request.side_effect = reply_responses()
        plan.tick(self.bot, self.due + timedelta(minutes=11))
        self.assertEqual(plan.entry(self.bot, 51)["status"], "sent")
        self.assertEqual(sum(call.kwargs["data"].get("media_type") == "VIDEO" for call in self.posted()), 1)


if __name__ == "__main__":
    unittest.main()
