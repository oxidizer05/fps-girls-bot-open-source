"""Threads publishing is owner-confirmed, exact-text and durable across retries."""
import copy
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="threads-publish-test-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot
import reddit_post
import social_controls
import social_post
import threads_api as api
import requests

ENV = {"THREADS_ACCESS_TOKEN": "private-token", "THREADS_USER_ID": "123"}
PROFILE = {"id": "123", "username": "fps_girls_"}
QUOTA = {"data": [{"quota_usage": 0, "config": {"quota_total": 250}}]}
READY = {"id": "100", "status": "FINISHED"}
URL = "https://www.threads.com/@fps_girls_/post/ABC123"
RECEIPT = {"id": "200", "username": "fps_girls_", "permalink": URL}
TEXT = "FACEIT is testing a new format.\n\nSource: https://example.org/news"
VIDEO = "https://video.twimg.com/public/clip.mp4?tag=29"
POST = {"decision": "adapt", "format": "text", "reason": "Есть повод обсудить формат.",
        "text": "FACEIT is testing a new format."}


def response(value, status=200):
    result = Mock(status_code=status)
    result.json.return_value = copy.deepcopy(value)
    return result


def success():
    return [response(PROFILE), response(QUOTA), response({"id": "100"}),
            response(READY), response({"id": "200"}), response(RECEIPT)]


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory(); self.addCleanup(self.root.cleanup)
        self.session = Mock()
        self.sleep = Mock()
        self.now = 1000
        self.client = api.ThreadsPublisher(self.root.name, env=dict(ENV), session=self.session,
                                          sleep=self.sleep, clock=lambda: self.now)

    def state(self):
        with closing(sqlite3.connect(self.client.path)) as db:
            db.row_factory = sqlite3.Row
            return dict(db.execute("SELECT * FROM publications WHERE post_key='255'").fetchone())

    def posts(self):
        return [c for c in self.session.request.call_args_list if c.args[0] == "POST"]

    def test_read_only_access_check_never_creates_container_or_ledger(self):
        self.session.request.side_effect = [response(PROFILE), response(QUOTA)]
        self.assertEqual(self.client.check_access(), PROFILE)
        self.assertFalse(self.posts())
        self.assertFalse(self.client.path.exists())

    def test_text_is_sent_exactly_without_media_and_link_is_read_back(self):
        self.session.request.side_effect = success()
        guard = Mock()
        self.assertEqual(self.client.publish(255, TEXT, before_publish=guard), URL)
        self.assertEqual(self.posts()[0].kwargs["data"], {"media_type": "TEXT", "text": TEXT, "auto_publish_text": "false"})
        self.assertEqual(self.posts()[1].kwargs["data"], {"creation_id": "100"})
        self.sleep.assert_called_once_with(30)
        guard.assert_called_once()
        self.assertEqual(self.state()["state"], "sent")
        self.assertNotIn(TEXT, str(self.state()))
        for call in self.session.request.call_args_list:
            self.assertEqual(call.kwargs["headers"], {"Authorization": "Bearer private-token"})
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertNotIn("access_token", call.kwargs.get("params", {}))

    def test_success_is_durable_and_changed_text_does_not_repost(self):
        self.session.request.side_effect = success()
        self.client.publish(255, TEXT)
        count = self.session.request.call_count
        other = api.ThreadsPublisher(self.root.name, env={}, session=self.session, sleep=self.sleep)
        self.assertEqual(other.publish(255, TEXT), URL)
        with self.assertRaisesRegex(api.SocialAPIError, "уже опубликована"):
            other.publish(255, TEXT + " Updated")
        self.assertEqual(self.session.request.call_count, count)

    def test_native_poll_binds_choices_and_confirms_attachment(self):
        options = ["Play the percentages", "Trust the first read"]
        poll = {"option_a": options[0], "option_b": options[1]}
        self.session.request.side_effect = success()[:5] + [response({**RECEIPT, "poll_attachment": poll})]
        self.assertEqual(self.client.publish(255, TEXT, poll_options=options), URL)
        payload = self.posts()[0].kwargs["data"]
        self.assertEqual(json.loads(payload.pop("poll_attachment")), poll)
        self.assertEqual(payload, {"media_type": "TEXT", "text": TEXT, "auto_publish_text": "false"})
        self.assertIn("poll_attachment", self.session.request.call_args.kwargs["params"]["fields"])
        count = self.session.request.call_count
        self.assertEqual(self.client.publish(255, TEXT, poll_options=options), URL)
        for changed in (list(reversed(options)), None):
            with self.assertRaisesRegex(api.SocialAPIError, "уже опубликована"):
                self.client.publish(255, TEXT, poll_options=changed)
        self.assertEqual(self.session.request.call_count, count)

    def test_video_receipt_confirms_media_and_binds_exact_url(self):
        self.assertIsNone(self.client.confirmed_media(255))
        self.assertFalse(self.client.path.exists())
        self.session.request.side_effect = success()[:5] + [response({**RECEIPT, "media_type": "VIDEO"})]
        self.assertEqual(self.client.publish(255, TEXT, video_url=VIDEO), URL)
        self.assertEqual(self.posts()[0].kwargs["data"], {"media_type": "VIDEO", "text": TEXT, "video_url": VIDEO})
        self.assertIn("media_type", self.session.request.call_args.kwargs["params"]["fields"])
        count = self.session.request.call_count
        restored = api.ThreadsPublisher(self.root.name, env={}, session=self.session)
        self.assertEqual(restored.confirmed_media("255"), {"media_id": "200", "url": URL})
        self.assertEqual(restored.confirmed_media(255, text=TEXT, video_url=VIDEO), {"media_id": "200", "url": URL})
        self.assertIsNone(restored.confirmed_media(255, text=TEXT))
        self.assertIsNone(restored.confirmed_media(255, text=TEXT, video_url=VIDEO + "&version=2"))
        self.assertEqual(restored.publish(255, TEXT, video_url=VIDEO), URL)
        with self.assertRaisesRegex(api.SocialAPIError, "уже опубликована"):
            restored.publish(255, TEXT, video_url=VIDEO + "&version=2")
        self.assertEqual(self.session.request.call_count, count)

    def test_video_acknowledgement_requires_video_in_receipt_even_on_plain_retry(self):
        self.session.request.side_effect = success()
        with self.assertRaisesRegex(api.SocialAPIError, "ID поста"):
            self.client.publish(255, TEXT, video_url=VIDEO)
        self.assertIsNone(self.client.confirmed_media(255))
        self.session.request.side_effect = [response({**RECEIPT, "media_type": "VIDEO"})]
        with self.assertRaisesRegex(api.SocialAPIError, "ранее отправленный вариант"):
            self.client.publish(255, TEXT)
        self.assertIn("media_type", self.session.request.call_args.kwargs["params"]["fields"])
        self.assertEqual(self.client.confirmed_media(255), {"media_id": "200", "url": URL})
        self.assertEqual(len(self.posts()), 2)

    def test_poll_reply_binds_parent_to_request_and_container_fingerprint(self):
        options = ["Commit now", "Take a beat"]
        poll = {"option_a": options[0], "option_b": options[1]}
        self.session.request.side_effect = success()[:3] + [response({"id": "100", "status": "IN_PROGRESS"})]
        with self.assertRaises(api.ContainerPending):
            self.client.publish(255, TEXT, poll_options=options, reply_to_id="77")
        self.now += 61
        self.session.request.side_effect = [response(PROFILE), response(QUOTA), response({"id": "101"}),
                                            response({"id": "101", "status": "FINISHED"}), response({"id": "200"}),
                                            response({**RECEIPT, "poll_attachment": poll})]
        self.assertEqual(self.client.publish(255, TEXT, poll_options=options, reply_to_id="88"), URL)
        first, second, last = [call.kwargs["data"] for call in self.posts()]
        self.assertEqual(first["reply_to_id"], "77")
        self.assertEqual(second["reply_to_id"], "88")
        self.assertEqual(json.loads(second["poll_attachment"]), poll)
        self.assertEqual(second["media_type"], "TEXT")
        self.assertEqual(second["auto_publish_text"], "false")
        self.assertEqual(last, {"creation_id": "101"})
        count = self.session.request.call_count
        self.assertEqual(self.client.confirmed_media(255, text=TEXT, poll_options=options, reply_to_id=88),
                         {"media_id": "200", "url": URL})
        self.assertIsNone(self.client.confirmed_media(255, text=TEXT, poll_options=options, reply_to_id=77))
        with self.assertRaisesRegex(api.SocialAPIError, "уже опубликована"):
            self.client.publish(255, TEXT, poll_options=options, reply_to_id="77")
        self.assertEqual(self.session.request.call_count, count)

    def test_invalid_video_or_reply_never_calls_threads(self):
        for url in ("", "http://example.org/video.mp4", "https://127.0.0.1/video.mp4",
                    "https://[::1]/video.mp4", "https://localhost/video.mp4", "https://cdn.internal/video.mp4",
                    "https://user:password@example.org/clip.mp4", "https://example.org:80/stream.mp4",
                    "https://example.org/watch?file=a.mp4", "https://example.org/clip.mp4#fragment",
                    "https://api.telegram.org/file/bot1234:SECRET/videos/clip.mp4",
                    "https://api.telegram.org./anonymous.mp4", "https://example.org/file/bot1234%3ASECRET/clip.mp4",
                    "https://example.org/clip.mp4?access_token=secret"):
            with self.subTest(url=url), self.assertRaises(api.SocialAPIError):
                self.client.publish(255, TEXT, video_url=url)
        with self.assertRaises(api.SocialAPIError):
            self.client.publish(255, TEXT, video_url=VIDEO, poll_options=["Now", "Later"])
        for parent in ("0", "00", "77/threads", "-1", "1?fields=id", "77\n88"):
            with self.assertRaises(api.SocialAPIError):
                self.client.publish(255, TEXT, reply_to_id=parent)
        self.session.request.assert_not_called()

    def test_missing_poll_receipt_cannot_be_confirmed_by_a_plain_post_retry(self):
        options = ["Commit now", "Take a beat"]
        self.session.request.side_effect = success()
        with self.assertRaisesRegex(api.SocialAPIError, "ID поста"):
            self.client.publish(255, TEXT, poll_options=options)
        self.assertEqual(self.state()["state"], "unverified")
        self.session.request.side_effect = [response(RECEIPT)]
        with self.assertRaisesRegex(api.SocialAPIError, "ID"):
            self.client.publish(255, TEXT)
        self.assertIn("poll_attachment", self.session.request.call_args.kwargs["params"]["fields"])
        self.assertEqual(self.state()["state"], "unverified")
        self.session.request.side_effect = [response({**RECEIPT, "poll_attachment": {"option_a": options[0]}})]
        self.assertEqual(self.client.publish(255, TEXT, poll_options=options), URL)
        self.assertEqual(len(self.posts()), 2)

    def test_unpublished_container_is_reused_only_for_exact_poll(self):
        first = ["Commit now", "Take a beat"]
        second = ["Commit now", "Find a new angle"]
        self.session.request.side_effect = success()[:3] + [response({"id": "100", "status": "IN_PROGRESS"})]
        with self.assertRaises(api.ContainerPending):
            self.client.publish(255, TEXT, poll_options=first)
        self.now += 61
        self.session.request.side_effect = [
            response(PROFILE), response(QUOTA), response({"id": "101"}),
            response({"id": "101", "status": "FINISHED"}), response({"id": "200"}),
            response({**RECEIPT, "poll_attachment": {"option_a": second[0], "option_b": second[1]}}),
        ]
        self.assertEqual(self.client.publish(255, TEXT, poll_options=second), URL)
        self.assertEqual(self.posts()[-1].kwargs["data"], {"creation_id": "101"})
        self.assertEqual(sum(call.args[1].endswith("/threads") for call in self.posts()), 2)

    def test_invalid_poll_never_calls_threads(self):
        for options in ([], ["Same", "same"], ["yes\nmaybe", "no"], ["x" * 26, "keep"], ["😀" * 7, "keep"]):
            with self.assertRaises(api.SocialAPIError):
                self.client.publish(255, TEXT, poll_options=options)
        self.session.request.assert_not_called()

    def test_wrong_account_id_or_username_and_exhausted_quota_prevent_posts(self):
        for profile in ({"id": "999", "username": "fps_girls_"}, {"id": "123", "username": "other"}):
            self.session.reset_mock(); self.session.request.side_effect = [response(profile)]
            with self.assertRaises(api.SocialAPIError):self.client.publish(255, TEXT)
            self.assertFalse(self.posts())
        self.session.reset_mock()
        self.session.request.side_effect = [response(PROFILE), response({"data": [{"quota_usage": 250, "config": {"quota_total": 250}}]})]
        with self.assertRaisesRegex(api.SocialAPIError, "лимит"):
            self.client.publish(255, TEXT)
        self.assertFalse(self.posts())

    def test_missing_credentials_and_long_text_have_no_write_requests(self):
        for env in ({}, {**ENV, "THREADS_USER_ID": "not-an-id"}):
            client = api.ThreadsPublisher(self.root.name, env=env, session=self.session)
            with self.assertRaises(api.SocialAPIError):client.publish(255, TEXT)
        for text in ("", "x" * 501, "😀" * 126):
            with self.assertRaises(api.SocialAPIError):self.client.publish(255, text)
        self.assertFalse(self.posts())
        self.assertEqual(api.text_units("Русский"), 7)
        self.assertEqual(api.text_units("😀"), 4)

    def test_create_timeout_can_retry_because_auto_publish_is_disabled(self):
        self.session.request.side_effect = [response(PROFILE), response(QUOTA), requests.Timeout("private-token")]
        with self.assertRaises(api.SocialAPIError) as error:self.client.publish(255, TEXT)
        self.assertNotIn("private-token", str(error.exception))
        self.assertEqual(self.state()["state"], "failed")
        self.session.request.side_effect = success()
        self.assertEqual(self.client.publish(255, TEXT), URL)
        self.assertEqual(sum(c.args[1].endswith("/threads_publish") for c in self.posts()), 1)

    def test_publish_timeout_server_error_or_bad_ack_blocks_duplicate_after_restart(self):
        for failure in (requests.Timeout("private-token"), response({}, 503), response({}), response({"error": {"token": "private-token"}})):
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as root:
                client = api.ThreadsPublisher(root, env=ENV, session=self.session, sleep=self.sleep)
                self.session.reset_mock(); self.session.request.side_effect = success()[:4] + [failure]
                with self.assertRaises(api.SocialAPIError) as error:client.publish(255, TEXT)
                self.assertNotIn("private-token", str(error.exception))
                count = self.session.request.call_count
                other = api.ThreadsPublisher(root, env=ENV, session=self.session)
                with self.assertRaisesRegex(api.SocialAPIError, "заблокирован"):
                    other.publish(255, TEXT)
                self.assertEqual(self.session.request.call_count, count)

    def test_explicit_publish_rejection_can_retry_existing_container(self):
        self.session.request.side_effect = success()[:4] + [response({"error": {"message": "private-token"}}, 403)]
        with self.assertRaises(api.Rejected):self.client.publish(255, TEXT)
        self.assertEqual(self.state()["state"], "failed")
        self.session.request.side_effect = [response(PROFILE), response(QUOTA), response(READY), response({"id": "200"}), response(RECEIPT)]
        self.assertEqual(self.client.publish(255, TEXT), URL)
        self.assertEqual(sum(c.args[1].endswith("/threads") for c in self.posts()), 1)

    def test_missing_receipt_rechecks_only_get_and_survives_receipt_process_crash(self):
        self.session.request.side_effect = success()[:5] + [requests.Timeout("private-token")]
        with self.assertRaisesRegex(api.SocialAPIError, "ID поста"):
            self.client.publish(255, TEXT)
        self.assertEqual(self.state()["state"], "unverified")
        # A process stopped during a receipt GET must also be safe to resume.
        self.client._save(255, "publishing")
        count = len(self.posts())
        self.session.request.side_effect = [response(RECEIPT)]
        self.assertEqual(self.client.publish(255, TEXT), URL)
        self.assertEqual(len(self.posts()), count)

    def test_malicious_or_wrong_account_receipt_is_not_success(self):
        for change in ({"permalink": "https://evil.example/receipt"}, {"username": "other"}, {"id": "999"}):
            with tempfile.TemporaryDirectory() as root:
                client = api.ThreadsPublisher(root, env=ENV, session=self.session, sleep=self.sleep)
                self.session.request.side_effect = success()[:5] + [response({**RECEIPT, **change})]
                with self.assertRaisesRegex(api.SocialAPIError, "ID поста"):
                    client.publish(255, TEXT)

    def test_in_progress_waits_and_reuses_container_without_second_create(self):
        self.session.request.side_effect = success()[:3] + [response({"id": "100", "status": "IN_PROGRESS"})]
        with self.assertRaisesRegex(api.SocialAPIError, "готовит"):
            self.client.publish(255, TEXT)
        count = self.session.request.call_count
        with self.assertRaises(api.SocialAPIError):self.client.publish(255, TEXT)
        self.assertEqual(self.session.request.call_count, count)
        self.now += 61
        self.session.request.side_effect = [response(PROFILE), response(QUOTA), response(READY), response({"id": "200"}), response(RECEIPT)]
        self.assertEqual(self.client.publish(255, TEXT), URL)
        self.assertEqual(sum(c.args[1].endswith("/threads") for c in self.posts()), 1)

    def test_edit_during_container_preparation_stops_before_publish(self):
        self.session.request.side_effect = success()[:4]
        def stale():raise api.SocialAPIError("Текст изменился")
        with self.assertRaisesRegex(api.SocialAPIError, "изменился"):
            self.client.publish(255, TEXT, before_publish=stale)
        self.assertFalse(any(c.args[1].endswith("/threads_publish") for c in self.posts()))

    def test_receipt_ledger_write_failure_never_allows_a_second_publication(self):
        save = self.client._save
        def fail_once(key, state, **kwargs):
            if state == "unverified" and "media_id" in kwargs:raise OSError("disk")
            return save(key, state, **kwargs)
        self.session.request.side_effect = success()[:5]
        with patch.object(self.client, "_save", side_effect=fail_once), self.assertRaises(api.SocialAPIError):
            self.client.publish(255, TEXT)
        self.assertEqual(self.state()["state"], "uncertain")
        count = self.session.request.call_count
        with self.assertRaises(api.SocialAPIError):self.client.publish(255, TEXT)
        self.assertEqual(count, self.session.request.call_count)

    def test_concurrent_click_claims_only_one_publishing_request(self):
        start, finish = threading.Event(), threading.Event()
        def request(method, path, **kwargs):
            if path.endswith("/threads"):return {"id": "100"}
            if path.endswith("/100"):
                start.set(); self.assertTrue(finish.wait(5)); return READY
            if path.endswith("/threads_publish"):return {"id": "200"}
            return RECEIPT
        with patch.object(self.client, "check_access", return_value=PROFILE), patch.object(self.client, "_request", side_effect=request) as call:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.client.publish, 255, TEXT)
                self.assertTrue(start.wait(5))
                with self.assertRaises(api.SocialAPIError):self.client.publish(255, TEXT)
                finish.set(); self.assertEqual(first.result(), URL)
        self.assertEqual(sum(c.args[1].endswith("/threads_publish") for c in call.call_args_list), 1)


class ControlsTests(unittest.TestCase):
    def setUp(self):
        self.d = {"id": 255, "format": "article", "title": "FACEIT format", "body": "FACEIT is testing a format.",
                  "source_url": "https://example.org/news", "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [700]}}
        for p in [patch.object(bot, "get_draft", side_effect=lambda did: copy.deepcopy(self.d)),
                  patch.object(bot, "find_cross_entry", return_value=(None, None)),
                  patch.object(bot, "tg_api", return_value={"ok": True}), patch.object(bot, "tg_send", return_value=[1])]:
            p.start(); self.addCleanup(p.stop)
        source = bot._single_social_source(self.d)
        self.stamp = reddit_post.source_hash(source)
        self.d["social_posts"] = {"threads": {"version": social_post.VERSION, "source_hash": self.stamp, "prepared": POST}}

    def test_offer_has_owner_button_and_does_not_publish(self):
        with patch.object(api.ThreadsPublisher, "publish") as publish:
            social_controls.offer_publish(bot, 255, "threads", self.stamp)
            publish.assert_not_called()
        args = bot.tg_api.call_args.kwargs
        self.assertEqual(args["chat_id"], bot.OWNER_CHAT_ID)
        self.assertEqual(args["reply_markup"]["inline_keyboard"][0][0]["text"], "Опубликовать в Threads")
        self.assertLessEqual(len(args["reply_markup"]["inline_keyboard"][0][0]["callback_data"].encode()), 64)

    def test_failed_button_delivery_is_not_reported_as_available(self):
        with patch.object(bot, "tg_api", return_value={"ok": False}), patch.object(api.ThreadsPublisher, "publish") as publish:
            self.assertFalse(social_controls.offer_publish(bot, 255, "threads", self.stamp))
            publish.assert_not_called()

    def test_owner_callback_publishes_exact_preview_and_returns_link(self):
        def publish(did, text, **kwargs):
            kwargs["before_publish"]()
            self.assertEqual(did, 255)
            self.assertEqual(text, social_post.publishable_text(POST, "threads", bot._single_social_source(self.d)))
            return URL
        data = f"spub:threads:255:{self.stamp[:16]}"
        with patch.object(api.ThreadsPublisher, "publish", side_effect=publish) as send:
            bot.handle_callback({"from": {"id": -1}, "data": data}); send.assert_not_called()
            bot.handle_callback({"from": {"id": bot.OWNER_CHAT_ID}, "data": data})
            send.assert_called_once()
        self.assertIn(URL, bot.tg_send.call_args.args[1])

    def test_stale_button_does_not_publish(self):
        self.d["body"] += " Updated"
        with patch.object(api.ThreadsPublisher, "publish") as publish:
            social_controls.publish_callback(bot, f"threads:255:{self.stamp[:16]}")
            publish.assert_not_called()

    def test_post_changed_after_click_is_caught_by_final_guard(self):
        def publish(did, text, **kwargs):
            self.d["body"] += " Updated"
            kwargs["before_publish"]()
            self.fail("Must stop before platform publish")
        with patch.object(api.ThreadsPublisher, "publish", side_effect=publish):
            social_controls.publish_callback(bot, f"threads:255:{self.stamp[:16]}")
        self.assertIn("Отправка остановлена", bot.tg_send.call_args.args[1])


if __name__ == "__main__":unittest.main()
