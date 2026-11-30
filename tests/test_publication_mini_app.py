import hashlib
import hmac
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import publication_mini_app as mini


TOKEN = "test-bot-token"
OWNER = 420001
ORIGIN = "https://calendar.example.com"
NOW = 1_800_000_000


def signed_data(user_id=OWNER, auth_date=NOW, **overrides):
    fields = {"auth_date": str(auth_date), "query_id": "fixture", "signature": "fixture-telegram-signature",
              "user": json.dumps({"id": user_id, "first_name": "Мария & Лёва"}, ensure_ascii=False)}
    fields.update(overrides)
    message = "\n".join(key + "=" + fields[key] for key in sorted(fields))
    key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class TelegramAuthentication(unittest.TestCase):
    def check(self, data):
        return mini.authorized(data, TOKEN, OWNER, now=NOW)

    def test_owner_is_accepted_and_tampered_or_missing_data_is_rejected(self):
        data = signed_data()
        self.assertTrue(self.check(data))
        self.assertFalse(self.check(data.replace("fixture-telegram-signature", "edited")))
        self.assertFalse(self.check(data.replace("420001", "420000")))
        for invalid in (None, "", "a=%fe", "a=%zz", "a=b&", data + "&auth_date=" + str(NOW),
                        data + "&signature=second", signed_data(signature="unescaped\nline")):
            self.assertFalse(self.check(invalid))

    def test_time_bounds_and_exact_owner_id(self):
        self.assertTrue(self.check(signed_data(auth_date=NOW - 3600)))
        self.assertTrue(self.check(signed_data(auth_date=NOW + 30)))
        for data in (signed_data(auth_date=NOW - 3601), signed_data(auth_date=NOW + 31),
                     signed_data(auth_date=f" {NOW}"), signed_data(user_id=OWNER + 1),
                     signed_data(user_id=str(OWNER)), signed_data(user_id=float(OWNER)),
                     signed_data(user=f'{{"id":0,"id":{OWNER}}}'), signed_data(user="null")):
            self.assertFalse(self.check(data))
        self.assertFalse(mini.authorized(signed_data(user_id=True), TOKEN, 1, now=NOW))

    def test_launch_is_optional_and_requires_a_valid_https_url(self):
        with patch.dict(mini.os.environ, {}, clear=True):
            self.assertIsNone(mini.start(None))
            self.assertIsNone(mini.button())
        with patch.dict(mini.os.environ, {"PUBLICATION_MINI_APP_URL": ORIGIN + "/calendar"}):
            self.assertEqual(mini._public_url(), (ORIGIN + "/calendar", ORIGIN))
        for url in ("http://calendar.example.com/", ORIGIN + "/private", ORIGIN + "/?a=b",
                    "https://user@calendar.example.com/", ORIGIN + "/#fragment"):
            with patch.dict(mini.os.environ, {"PUBLICATION_MINI_APP_URL": url}):
                with self.assertRaises(ValueError):
                    mini._public_url()


class CalendarHTTP(unittest.TestCase):
    def setUp(self):
        self.bot = SimpleNamespace(BOT_TOKEN=TOKEN, OWNER_CHAT_ID=OWNER)
        self.title = "<img src=missing>Открытие"
        self.snapshot = {"timezone": "Europe/Moscow", "rows": [
            {"platform": "vk", "draft_id": 3, "title": self.title, "status": "queued",
             "scheduled_at": "2026-12-01T14:00:00+03:00", "published_at": None,
             "private_field": TOKEN}]
        }
        self.server = mini.ThreadingHTTPServer(("127.0.0.1", 0), mini._handler(self.bot, ORIGIN))
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: thread.join(timeout=5))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, *, body=None, origin=ORIGIN):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            headers = {"Content-Type": "application/json"}
            if origin is not None:
                headers["Origin"] = origin
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def request_calendar(self, data, origin=ORIGIN):
        return self.request("POST", mini._DATA_PATH, body=json.dumps({"initData": data}), origin=origin)

    def test_static_shell_only_and_script_uses_text_nodes(self):
        status, headers, body = self.request("GET", "/calendar")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertNotIn("'unsafe-inline'", headers.get("Content-Security-Policy", ""))
        self.assertIn(b"telegram-web-app.js", body)
        self.assertNotIn(TOKEN.encode(), body)
        self.assertNotIn(self.title.encode(), body)
        status, headers, script = self.request("GET", "/publication-calendar.js")
        self.assertEqual(status, 200)
        self.assertIn(b"item.textContent = text", script)
        self.assertNotIn(b"innerHTML", script)
        self.assertEqual(self.request("GET", mini._DATA_PATH)[0], 404)
        self.assertEqual(self.request("GET", "/../../drafts.json")[0], 404)

    def test_only_a_signed_owner_from_the_app_can_read_the_projection(self):
        owner = signed_data(auth_date=int(time.time()))
        backend = SimpleNamespace(snapshot=lambda bot, now: self.snapshot)
        with patch.dict(sys.modules, {"publication_calendar": backend}):
            status, headers, payload = self.request_calendar(owner)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertNotIn(TOKEN.encode(), payload)
        row = json.loads(payload)["rows"][0]
        self.assertEqual(row["title"], self.title)
        self.assertEqual(set(row), set(mini._ROW_FIELDS))
        for data, origin in ((owner, None), (owner, "https://another.example"),
                             (signed_data(), ORIGIN), ("", ORIGIN)):
            status, _, payload = self.request_calendar(data, origin)
            self.assertEqual(status, 403)
            self.assertNotIn(self.title.encode(), payload)

    def test_transport_validation_and_read_failure_are_generic(self):
        status, _, payload = self.request("POST", mini._DATA_PATH, body='{"initData":"a","initData":"b"}')
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload), {"error": "invalid_request"})
        self.assertEqual(self.request("POST", mini._DATA_PATH, body="x" * 16_385)[0], 400)
        self.assertEqual(self.request("POST", "/schedule", body="{}")[0], 404)
        backend = SimpleNamespace(snapshot=lambda bot, now: None)
        with patch.dict(sys.modules, {"publication_calendar": backend}):
            status, _, payload = self.request_calendar(signed_data(auth_date=int(time.time())))
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(payload), {"error": "unavailable"})


if __name__ == "__main__":
    unittest.main()
