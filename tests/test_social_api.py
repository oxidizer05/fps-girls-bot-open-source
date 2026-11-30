"""Paid request limits, durable delivery claims and owner-only publication."""
import copy
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="social_api_bot_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot
import reddit_post
import social_api as api
import social_controls as controls
import social_post
import requests

ENV = {"FACEBOOK_PAGE_ID": "123", "FACEBOOK_PAGE_ACCESS_TOKEN": "secret-fb",
       "FACEBOOK_GRAPH_VERSION": "v25.0", "X_BILLING_LIMIT_CONFIRMED": "true",
       "X_API_KEY": "key", "X_API_SECRET": "secret", "X_ACCESS_TOKEN": "token",
       "X_ACCESS_TOKEN_SECRET": "token-secret"}
X_ACCOUNT = {"data": {"id": "456", "username": "FPS_Girls_", "name": "FPS Girls",
                      "public_metrics": {"followers_count": 40}}}
FB_ACCOUNT = {"id": "123", "name": "FPS Girls", "followers_count": 15}
TEXT = "CS2 tournament registration is open.\n\nSource: https://example.org/cup"
POST = {"decision": "adapt", "format": "text", "reason": "Новость полезна.",
        "text": "CS2 tournament registration is open."}


def response(data, status=200):
    value = Mock(status_code=status)
    value.json.return_value = data
    return value


class APITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session = Mock()
        self.now = 1_793_790_000
        self.client = api.SocialAPI(self.temp.name, env=dict(ENV), session=self.session,
                                    clock=lambda: self.now)

    def used(self):
        with closing(sqlite3.connect(self.client.path)) as db:
            return db.execute("SELECT coalesce(sum(cost),0) FROM budget").fetchone()[0]

    def test_config_gates_and_status_never_call_platforms_or_show_secrets(self):
        self.client.env = {}
        for platform in api.LABELS:
            with self.assertRaises(api.SocialAPIError):
                self.client.stats(platform)
            with self.assertRaises(api.SocialAPIError):
                self.client.publish(platform, 1, TEXT)
        text = self.client.status()
        self.assertIn("FACEBOOK_PAGE_ID", text)
        self.session.request.assert_not_called()
        self.client.env = dict(ENV, X_BILLING_LIMIT_CONFIRMED="false")
        with self.assertRaises(api.SocialAPIError):
            self.client.stats("x")
        for secret in ("secret-fb", "token-secret"):
            self.assertNotIn(secret, self.client.status())

    def test_official_selection_ignores_legacy_cookie_and_never_starts_actor(self):
        self.client.env.update(X_PUBLISH_PROVIDER="official", X_AUTH_TOKEN="legacy-cookie",
                               APIFY_TOKEN="legacy-apify", X_APIFY_PAUSED="true")
        self.session.request.side_effect = [response(X_ACCOUNT), response({"data": {"id": "789"}})]
        with patch.object(api.apify_x, "ApifyX") as actor:
            self.assertTrue(self.client.publish("x", 241, TEXT).endswith("/789"))
            actor.assert_not_called()
        self.assertEqual(self.used(), 210_000)
        calls = self.session.request.call_args_list
        self.assertEqual([call.args[:2] for call in calls], [
            ("GET", "https://api.x.com/2/users/me"),
            ("POST", "https://api.x.com/2/tweets")])
        self.assertEqual(calls[1].kwargs["json"], {"text": TEXT})

    def test_official_missing_credentials_or_billing_never_falls_back_to_cookie(self):
        selected = dict(ENV, X_PUBLISH_PROVIDER="official", X_AUTH_TOKEN="legacy-cookie",
                        APIFY_TOKEN="legacy-apify", X_APIFY_PAUSED="true")
        for key in (*api.REQUIRED["x"], "X_BILLING_LIMIT_CONFIRMED"):
            with self.subTest(missing=key):
                self.client.env = dict(selected)
                self.client.env.pop(key)
                with patch.object(api.apify_x, "ApifyX") as actor:
                    with self.assertRaises(api.SocialAPIError):
                        self.client.publish("x", 242, TEXT)
                    with self.assertRaises(api.SocialAPIError):
                        self.client.stats("x")
                    actor.assert_not_called()
                self.session.request.assert_not_called()
                self.assertEqual(self.used(), 0)

    def test_x_identity_auth_budget_and_cached_stats(self):
        self.session.request.side_effect = [response(X_ACCOUNT), response({"data": [
            {"id": "7", "public_metrics": {"like_count": 3}}]})]
        result = self.client.stats("x")
        self.assertEqual(result["account"]["id"], "456")
        self.assertEqual(self.used(), 60_000)
        self.assertEqual(self.client.stats("x"), result)
        other = api.SocialAPI(self.temp.name, env=ENV, session=self.session, clock=lambda: self.now)
        self.assertEqual(other.stats("x"), result)
        self.assertEqual(self.session.request.call_count, 2)
        call = self.session.request.call_args_list[0]
        self.assertIn("OAuth1", type(call.kwargs["auth"]).__name__)
        self.assertFalse(call.kwargs["allow_redirects"])
        report = api.format_stats(result)
        self.assertIn("Подписчики: 40", report)
        self.assertIn("ответы нет данных", report)
        self.assertIn("Охват", report)

    def test_facebook_page_and_counts_without_invented_zeroes(self):
        self.session.request.side_effect = [response(FB_ACCOUNT), response({"data": [
            {"id": "123_9", "reactions": {"summary": {"total_count": 2}}}]})]
        result = self.client.stats("facebook")
        self.assertEqual(self.used(), 0)
        self.assertIn("реакции 2", api.format_stats(result))
        self.assertIn("комментарии нет данных", api.format_stats(result))
        self.assertEqual(self.session.request.call_args_list[0].kwargs["headers"],
                         {"Authorization": "Bearer secret-fb"})
        self.assertNotIn("access_token", self.session.request.call_args_list[0].kwargs["params"])

    def test_wrong_accounts_cannot_publish(self):
        for platform, account in [("x", {"data": {"id": "456", "username": "other"}}),
                                  ("facebook", {"id": "999"})]:
            self.session.reset_mock()
            self.session.request.side_effect = [response(account)]
            with self.assertRaises(api.SocialAPIError):
                self.client.publish(platform, 1, TEXT)
            self.assertEqual(self.session.request.call_count, 1)
            self.assertEqual(self.session.request.call_args.args[0], "GET")

    def test_success_is_durable_and_repeat_never_posts_or_charges_again(self):
        for platform, account, result in [("x", X_ACCOUNT, {"data": {"id": "789"}}),
                                           ("facebook", FB_ACCOUNT, {"id": "123_789"})]:
            self.session.request.side_effect = [response(account), response(result)]
            url = self.client.publish(platform, 240, TEXT)
            self.assertIn("789", url)
            calls, used = self.session.request.call_count, self.used()
            other = api.SocialAPI(self.temp.name, env=ENV, session=self.session, clock=lambda: self.now)
            self.assertEqual(other.publish(platform, 240, TEXT + " Changed text"), url)
            self.assertEqual(self.session.request.call_count, calls)
            self.assertEqual(self.used(), used)
        self.assertEqual(self.used(), 210_000)

    def test_post_timeout_bad_json_and_server_failure_block_retry_after_restart(self):
        for index, failure in enumerate([requests.Timeout("secret-token"), response({}, 503),
                                          response({}), response({"errors": [{"token": "secret"}]})]):
            self.session.request.side_effect = [response(X_ACCOUNT), failure]
            with self.assertRaises(api.SocialAPIError) as caught:
                self.client.publish("x", index, TEXT)
            self.assertNotIn("secret", str(caught.exception))
            calls = self.session.request.call_count
            other = api.SocialAPI(self.temp.name, env=ENV, session=self.session, clock=lambda: self.now)
            with self.assertRaisesRegex(api.SocialAPIError, "повтор заблокирован"):
                other.publish("x", index, TEXT)
            self.assertEqual(self.session.request.call_count, calls)

    def test_explicit_rejection_can_retry_but_reservation_remains(self):
        self.session.request.side_effect = [response(X_ACCOUNT), response({"secret": "hidden"}, 403),
                                            response(X_ACCOUNT), response({"data": {"id": "9"}})]
        with self.assertRaises(api.Rejected):
            self.client.publish("x", 1, TEXT)
        self.assertTrue(self.client.publish("x", 1, TEXT).endswith("/9"))
        self.assertEqual(self.used(), 420_000)

    def test_concurrent_budget_claims_cannot_exceed_five_dollars(self):
        def attempt(i):
            client = api.SocialAPI(self.temp.name, env=ENV, clock=lambda: self.now)
            with patch.object(client, "_identity", return_value=X_ACCOUNT["data"]), \
                 patch.object(client, "_request", return_value={"data": {"id": str(100 + i)}}):
                try:
                    return client.publish("x", i, TEXT)
                except api.SocialAPIError:
                    return None
        # Initialize schema before threads; all monetary claims are transactional.
        self.client.status()
        with ThreadPoolExecutor(max_workers=8) as pool:
            values = list(pool.map(attempt, range(30)))
        self.assertEqual(sum(bool(value) for value in values), 23)
        self.assertEqual(self.used(), 4_830_000)
        self.assertLessEqual(self.used(), api.X_CAP)
        with self.assertRaises(api.SocialAPIError):
            self.client.publish("x", 31, TEXT)
        self.session.request.assert_not_called()
        self.now += 32 * 86400
        self.session.request.side_effect = [response(X_ACCOUNT), response({"data": {"id": "999"}})]
        self.assertTrue(self.client.publish("x", 32, TEXT).endswith("/999"))

    def test_concurrent_same_post_is_claimed_only_once(self):
        start, finish = threading.Event(), threading.Event()
        def request(*args, **kwargs):
            start.set()
            self.assertTrue(finish.wait(5))
            return {"data": {"id": "99"}}
        with patch.object(self.client, "_identity", return_value=X_ACCOUNT["data"]), \
             patch.object(self.client, "_request", side_effect=request):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.client.publish, "x", 1, TEXT)
                self.assertTrue(start.wait(5))
                with self.assertRaises(api.SocialAPIError):
                    self.client.publish("x", 1, TEXT)
                finish.set()
                self.assertTrue(first.result().endswith("/99"))
        self.assertEqual(self.used(), 210_000)

    def test_concurrent_stats_do_not_duplicate_paid_reads(self):
        start, finish = threading.Event(), threading.Event()
        def identity(platform):
            start.set()
            self.assertTrue(finish.wait(5))
            return X_ACCOUNT["data"]
        with patch.object(self.client, "_identity", side_effect=identity), \
             patch.object(self.client, "_request", return_value={"data": []}):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.client.stats, "x")
                self.assertTrue(start.wait(5))
                with self.assertRaisesRegex(api.SocialAPIError, "обновляется"):
                    self.client.stats("x")
                finish.set()
                first.result()
        self.assertEqual(self.used(), 60_000)

    def test_changed_credentials_invalidate_snapshot_and_read_failure_can_retry(self):
        self.session.request.side_effect = [requests.Timeout("token-secret")]
        with self.assertRaises(api.Uncertain):
            self.client.stats("x")
        self.session.request.side_effect = [response(X_ACCOUNT), response({"data": []})]
        self.client.stats("x")
        self.client.env["X_ACCESS_TOKEN"] = "new-token"
        self.session.request.side_effect = [response(X_ACCOUNT), response({"data": []})]
        self.client.stats("x")
        self.assertEqual(self.used(), 180_000)


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.draft = {"id": 240, "format": "article", "source_url": "https://example.org/cup",
                      "title": "Турнир CS2", "body": "Регистрация открыта для женских команд.",
                      "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [100]}}
        self.patches = [patch.object(bot, "get_draft", side_effect=lambda n: copy.deepcopy(self.draft)),
                        patch.object(bot, "find_cross_entry", return_value=(None, None)),
                        patch.object(bot, "tg_send", return_value=[1]), patch.object(bot, "tg_api")]
        for value in self.patches:
            value.start()
            self.addCleanup(value.stop)

    def cache(self, platform):
        source = bot._single_social_source(self.draft)
        stamp = reddit_post.source_hash(source)
        self.draft["social_posts"] = {platform: {"source_hash": stamp,
            "version": social_post.VERSION, "prepared": POST}}
        return stamp

    def test_prepare_never_publishes_and_button_shows_cost_without_media(self):
        with patch.object(api.SocialAPI, "publish") as publish:
            controls.offer_publish(bot, 240, "x", "a" * 64)
            publish.assert_not_called()
        call = bot.tg_api.call_args.kwargs
        self.assertEqual(call["chat_id"], bot.OWNER_CHAT_ID)
        self.assertIn("$0,21", call["text"])
        self.assertIn("не прикрепляются", call["text"])
        self.assertLessEqual(len(call["reply_markup"]["inline_keyboard"][0][0]["callback_data"].encode()), 64)

    def test_owner_only_callback_publishes_exact_preview_and_delivers_private_receipt(self):
        stamp = self.cache("x")
        data = f"spub:x:240:{stamp[:16]}"
        with patch.object(api.SocialAPI, "publish", return_value="https://x.com/FPS_Girls_/status/99") as publish:
            bot.handle_callback({"from": {"id": -1}, "data": data})
            publish.assert_not_called()
            bot.handle_callback({"from": {"id": bot.OWNER_CHAT_ID}, "data": data,
                                 "message": {"chat": {"id": -100}}})
            publish.assert_called_once_with("x", 240, social_post.publishable_text(
                POST, "x", bot._single_social_source(self.draft)))
        self.assertEqual(bot.tg_send.call_args.args[0], bot.OWNER_CHAT_ID)

    def test_edit_or_cache_change_invalidates_publish_button(self):
        stamp = self.cache("facebook")
        self.draft["body"] += " Обновление."
        with patch.object(api.SocialAPI, "publish") as publish:
            controls.publish_callback(bot, f"facebook:240:{stamp[:16]}")
            publish.assert_not_called()
        self.assertIn("изменился", bot.tg_send.call_args.args[1])

    def test_stats_commands_are_owner_only_and_menu_routes_work(self):
        with patch.object(api.SocialAPI, "stats") as stats, patch.object(api.SocialAPI, "status", return_value="Status"):
            controls.handle_command(bot, "/socialstats", "x", -1)
            controls.handle_command(bot, "/socialstats", "", bot.OWNER_CHAT_ID)
            stats.assert_not_called()
            bot.process_message(bot.OWNER_CHAT_ID, "/social")
            self.assertIn("Status", bot.tg_send.call_args.args[1])
        with patch.object(bot, "handle_social_post_command") as prepare:
            bot.process_message(bot.OWNER_CHAT_ID, "/facebookpost 240")
            prepare.assert_called_once_with("240", "facebook", bot.OWNER_CHAT_ID)
            bot.process_message(bot.OWNER_CHAT_ID, "/xpost 240")
            prepare.assert_called_with("240", "x", bot.OWNER_CHAT_ID)

    def test_x_weighted_limits_include_full_source_and_emoji(self):
        source = bot._single_social_source(self.draft)
        self.assertEqual(social_post.weighted_units("https://example.org/" + "x" * 500), 23)
        self.assertEqual(social_post.weighted_units("😀"), 2)
        self.assertEqual(social_post.weighted_units("中文"), 4)
        for platform in ("facebook", "x"):
            self.assertEqual(social_post.validate(POST, platform, source), POST)
            limit = social_post.text_budget(platform, source)
            with self.assertRaises(social_post.SocialPostError):
                social_post.validate({**POST, "text": "a" * (limit + 1)}, platform, source)
        with self.assertRaises(social_post.SocialPostError):
            social_post.validate({**POST, "text": "😀" * 140}, "x", source)


if __name__ == "__main__":
    unittest.main()
