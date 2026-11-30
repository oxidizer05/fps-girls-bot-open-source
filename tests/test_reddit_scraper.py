"""Reddit authentication, durable run gate and safe failure handling; no network."""
import contextlib
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("OPENAI_API_KEY", "offline-test")
import requests
import reddit_scraper as rs

ENV = {"APIFY_TOKEN": "apify-secret", "REDDIT_SESSION_TOKEN": "reddit-secret"}
PAYLOAD = {"startUrls": [{"url": "https://www.reddit.com/r/GlobalOffensive/new/"}],
           "maxItems": 3, "maxPostCount": 3, "skipComments": True, "skipCommunity": True}


def response(status=200, value=None):
    return Mock(status_code=status, json=Mock(return_value=value))


def run_data(status="SUCCEEDED", **kw):
    return {"id": "Run123", "status": status, "defaultDatasetId": "Dataset123", **kw}


class ScraperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.http = Mock()
        self.client = rs.Scraper(self.tmp.name, env=ENV, http=self.http)

    def tearDown(self): self.tmp.cleanup()

    def success(self):
        self.http.request.side_effect = [response(201, {"data": run_data("READY")}),
                                        response(value={"data": run_data()}), response(value=[{"title": "News"}])]

    def test_credentials_only_go_to_apify_header_and_request_body(self):
        self.success()
        before = dict(PAYLOAD)
        self.assertEqual(self.client.run(PAYLOAD), [{"title": "News"}])
        call = self.http.request.call_args_list[0]
        self.assertEqual(call.args[0], "POST")
        self.assertEqual(call.kwargs["json"]["sessionToken"], ENV["REDDIT_SESSION_TOKEN"])
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer apify-secret")
        self.assertEqual(call.kwargs["params"]["build"], "6.0.7")
        self.assertEqual(call.kwargs["params"]["memory"], 2048)
        self.assertLessEqual(call.kwargs["params"]["maxTotalChargeUsd"], 0.08)
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertFalse(call.kwargs["json"]["debugMode"])
        self.assertTrue(call.kwargs["json"]["includeMediaLinks"])
        self.assertEqual(PAYLOAD, before)
        raw = self.client.path.read_bytes()
        for secret in ENV.values(): self.assertNotIn(secret.encode(), raw)

    def test_missing_session_never_starts_or_reserves(self):
        for env in ({"APIFY_TOKEN": "x"}, {"REDDIT_SESSION_TOKEN": "y"}):
            with self.assertRaises(rs.ScraperError): rs.Scraper(self.tmp.name, env=env, http=self.http).run(PAYLOAD)
        self.http.request.assert_not_called()
        self.assertFalse(self.client.path.exists())

    def test_unknown_post_is_not_retried_even_after_restart_and_error_is_sanitized(self):
        self.http.request.side_effect = requests.Timeout("reddit-secret apify-secret")
        with self.assertRaises(rs.ScraperError) as error: self.client.run(PAYLOAD)
        self.assertNotIn("secret", str(error.exception))
        self.http.reset_mock()
        other = rs.Scraper(self.tmp.name, env=ENV, http=self.http)
        with self.assertRaisesRegex(rs.ScraperError, "не подтверждён"): other.run(PAYLOAD)
        self.http.request.assert_not_called()

    def test_rejected_auth_does_not_leave_an_unknown_run(self):
        self.http.request.return_value = response(401, {"error": "reddit-secret"})
        with self.assertRaisesRegex(rs.ScraperError, "HTTP 401"): self.client.run(PAYLOAD)
        self.success()
        self.assertEqual(self.client.run(PAYLOAD), [{"title": "News"}])

    def test_server_error_or_malformed_start_response_blocks_duplicate_post(self):
        for value in (response(500, {}), response(201, {"data": {}})):
            with tempfile.TemporaryDirectory() as root:
                c = rs.Scraper(root, env=ENV, http=self.http)
                self.http.request.side_effect = None
                self.http.request.return_value = value
                with self.assertRaises(rs.ScraperError): c.run(PAYLOAD)
                self.http.reset_mock()
                with self.assertRaisesRegex(rs.ScraperError, "не подтверждён"): c.run(PAYLOAD)
                self.http.request.assert_not_called()

    def test_timeout_retains_run_and_same_request_resumes_with_get_only(self):
        c = rs.Scraper(self.tmp.name, env=ENV, http=self.http, clock=Mock(side_effect=[0, 2]))
        self.http.request.side_effect = [response(201, {"data": run_data("READY")}),
                                        response(value={"data": run_data("RUNNING")})]
        with self.assertRaisesRegex(rs.ScraperError, "ещё не завершено"): c.run(PAYLOAD, timeout=1)
        self.http.reset_mock()
        self.http.request.side_effect = [response(value={"data": run_data()}), response(value=[{"title": "Recovered"}])]
        self.assertEqual(self.client.run(PAYLOAD), [{"title": "Recovered"}])
        self.assertEqual([x.args[0] for x in self.http.request.call_args_list], ["GET", "GET"])

    def test_different_query_cannot_use_active_run_or_its_results(self):
        self.client._claim("different")
        self.client._save_id("Run123")
        self.http.request.return_value = response(value={"data": run_data("RUNNING")})
        with self.assertRaisesRegex(rs.ScraperError, "ещё не завершено"): self.client.run(PAYLOAD)
        self.assertEqual(self.http.request.call_count, 1)
        self.assertEqual(self.http.request.call_args.args[0], "GET")
        self.http.reset_mock()
        self.http.request.side_effect = [response(value={"data": run_data()}),
            response(201, {"data": run_data("READY")}), response(value={"data": run_data()}), response(value=[{"title": "New query"}])]
        self.assertEqual(self.client.run(PAYLOAD), [{"title": "New query"}])

    def test_dataset_failure_is_resumable_without_new_start(self):
        self.http.request.side_effect = [response(201, {"data": run_data("READY")}),
            response(value={"data": run_data()}), response(503)]
        with self.assertRaisesRegex(rs.ScraperError, "то же задание"): self.client.run(PAYLOAD)
        self.http.reset_mock()
        self.http.request.side_effect = [response(value={"data": run_data()}), response(value=[])]
        self.assertEqual(self.client.run(PAYLOAD), [])
        self.assertTrue(all(x.args[0] == "GET" for x in self.http.request.call_args_list))

    def test_malformed_ids_do_not_become_request_urls(self):
        self.http.request.return_value = response(201, {"data": run_data(id="../secrets")})
        with self.assertRaises(rs.ScraperError): self.client.run(PAYLOAD)
        self.assertEqual(self.http.request.call_count, 1)

    def test_another_process_sees_prepost_fence(self):
        self.assertIsNone(self.client._claim("one"))
        other = rs.Scraper(self.tmp.name, env=ENV, http=self.http)
        self.assertEqual(other._claim("two")["fingerprint"], "one")

    def test_parallel_thread_never_starts_second_run(self):
        entered, release = threading.Event(), threading.Event()
        def request(method, url, **kw):
            if method == "POST": entered.set(); release.wait(5); return response(201, {"data": run_data("READY")})
            return response(value=[] if "/datasets/" in url else {"data": run_data()})
        self.http.request.side_effect = request
        errors = []
        def first():
            try: self.client.run(PAYLOAD)
            except Exception as e: errors.append(e)
        thread = threading.Thread(target=first); thread.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(rs.ScraperError, "уже идёт"): self.client.run(PAYLOAD)
        finally: release.set(); thread.join(5)
        self.assertFalse(errors)
        self.assertEqual(sum(c.args[0] == "POST" for c in self.http.request.call_args_list), 1)

    def test_dispatch_only_changes_reddit_and_never_logs_secret_errors(self):
        import fps_girls_bot as bot
        with patch.object(rs, "Scraper") as factory:
            factory.return_value.run.return_value = [{"title": "Test"}]
            self.assertEqual(bot.apify_run("trudax/reddit-scraper-lite", PAYLOAD), [{"title": "Test"}])
            self.assertEqual(bot.apify_run("trudax~reddit-scraper-lite", PAYLOAD), [{"title": "Test"}])
            factory.return_value.run.side_effect = RuntimeError("reddit-secret")
            output = io.StringIO()
            with contextlib.redirect_stdout(output): self.assertEqual(bot.apify_run(rs.ACTOR, PAYLOAD), [])
            self.assertNotIn("secret", output.getvalue())
            factory.reset_mock()
            with patch.dict(os.environ, {"APIFY_TOKEN": ""}): bot.apify_run("another/actor", {})
            factory.assert_not_called()

    def test_v6_and_legacy_images_keep_original_before_thumbnail(self):
        import fps_girls_bot as bot
        original = "https://external-i.redd.it/sample.jpeg"
        thumb = "https://example.com/thumb.png"
        self.assertEqual(bot._reddit_image({"imageUrls": [None, "self", original], "thumbnailUrl": thumb}), original)
        self.assertEqual(bot._reddit_image({"thumbnailUrl": thumb}), thumb)
        self.assertEqual(bot._reddit_image({"preview": {"images": [{"source": {"url": original}}]}}), original)
        self.assertEqual(bot._reddit_image({"html": '<img src="https://i.redd.it/sample.jpg">'}), "https://i.redd.it/sample.jpg")
        self.assertEqual(bot._reddit_image({"imageUrls": [None, {}, "self"], "thumbnailUrl": "nsfw"}), "")


if __name__ == '__main__': unittest.main()
