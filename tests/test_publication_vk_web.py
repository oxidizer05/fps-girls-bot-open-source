"""Exercise VK calendar scheduling through the signed Mini App HTTP handler."""

from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta
from email.message import Message
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("OPENAI_API_KEY", "test")

import fps_girls_bot as bot
import publication_mini_app as mini
import vk_plan
from test_publication_mini_app import ORIGIN, OWNER, TOKEN, signed_data


SOURCE = "https://example.org/tournament"
VK_TEXT = "Открыта регистрация на турнир по CS2."
PREPARED = {"decision": "adapt", "format": "text", "reason": "Подходит для VK", "text": VK_TEXT}
PHOTO_ID = "TELEGRAM_PHOTO_ID"
FILE_URL = f"https://api.telegram.org/file/bot{TOKEN}/photos/example.png"
PNG = b"\x89PNG\r\n\x1a\n" + b"preview fixture"


class VKCalendarHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory(prefix="vk_web_"))
        directory = Path(temp)
        patches = self.enterContext(ExitStack())
        replacements = {"BOT_TOKEN": TOKEN, "OWNER_CHAT_ID": OWNER, "DATA_DIR": temp,
                        "CHANNEL_ID": -1001234, "_seen_cache": [None]}
        replacements.update({
            attribute: str(directory / name) for attribute, name in {
                "DRAFTS_PATH": "drafts.json", "CROSSMAP_PATH": "crossmap.json", "SEEN_PATH": "seen.json",
                "NEWS_HISTORY_PATH": "history.json", "EDITORIAL_EXAMPLES_PATH": "examples.sqlite3",
            }.items()
        })
        for attribute, value in replacements.items():
            patches.enter_context(patch.object(bot, attribute, value))
        self.generate = patches.enter_context(patch.object(bot.ai_provider, "generate", return_value=SimpleNamespace(
            status="completed", output=[], output_text=json.dumps(PREPARED, ensure_ascii=False))))
        self.network = patches.enter_context(patch.object(bot.requests.sessions.Session, "request",
                                                          side_effect=AssertionError("Unexpected network call")))
        self.sender = patches.enter_context(patch.object(bot.crosspost, "send_to_vk"))
        patches.enter_context(patch.object(bot, "tg_send"))
        self.tg_file = patches.enter_context(patch.object(bot, "tg_file_url", return_value=FILE_URL))
        self.handler_type = mini._handler(bot, ORIGIN)
        self.due = (datetime.now(vk_plan.MSK) + timedelta(days=2)).replace(hour=18, minute=30, second=0, microsecond=0)
        self.tg_due = self.due - timedelta(hours=2)

    def request(self, did, action, *, user=OWNER, origin=ORIGIN, path=mini._VK_PATH, upload=None, **extra):
        request = self.handler_type.__new__(self.handler_type)
        request.command = "POST"
        request.path = path
        request.requestline = f"POST {request.path} HTTP/1.1"
        request.request_version = "HTTP/1.1"
        request.client_address = ("127.0.0.1", 0)
        body = json.dumps({"initData": signed_data(user_id=user, auth_date=int(time.time())),
                           "draftId": did, "action": action, **extra}).encode()
        request.headers = Message()
        request.headers["Origin"] = origin
        request.headers["Content-Type"] = "application/json"
        if upload is not None:
            body = upload
            request.path = mini._VK_PATH + "/clip"
            request.headers.replace_header("Content-Type", "application/octet-stream")
            request.headers["X-Telegram-Init-Data"] = signed_data(user_id=user, auth_date=int(time.time()))
            request.headers["X-Draft-Id"] = str(did)
            request.headers["X-Approval"] = extra["approval"]
            request.headers["X-Clip-Index"] = "0"
        request.headers["Content-Length"] = str(len(body))
        request.rfile = io.BytesIO(body)
        request.wfile = io.BytesIO()
        request.do_POST()
        raw_headers, _, response = request.wfile.getvalue().partition(b"\r\n\r\n")
        status = int(raw_headers.splitlines()[0].split()[1])
        return status, raw_headers, response

    def json(self, did, action, **extra):
        status, _, body = self.request(did, action, **extra)
        return status, json.loads(body)

    def post(self, **extra):
        return bot.add_draft("Регистрация CS2", "Открыта запись на турнир.",
                             format="article", source_url=SOURCE,
                             scheduled_at=self.tg_due.isoformat(), **extra)

    def pending_jobs(self):
        with vk_plan.database(bot) as db:
            return [dict(row) for row in db.execute("SELECT * FROM queue ORDER BY did")]

    def choice(self, did, mode="text"):
        bot.prepare_vk_calendar_post(did)
        status, response = self.json(did, "read")
        self.assertEqual(status, 200)
        self.assertEqual(response["state"], "ready")
        self.assertEqual(response["telegram_at"], self.tg_due.isoformat())
        return next(choice for choice in response["preview"]["choices"] if choice["mode"] == mode)

    def schedule(self, did, choice, *, date=None, clock=None, **extra):
        request = {"mode": choice["mode"], "approval": choice["approval"],
                   "date": date or self.due.date().isoformat(), "time": clock or self.due.strftime("%H:%M"), **extra}
        return self.json(did, "schedule", **request)

    def test_owner_prepares_then_confirms_the_exact_moscow_slot(self):
        did = self.post()
        self.assertEqual(self.json(did, "read")[1]["state"], "unprepared")
        # Existing calendar drafts may already have a matching cached VK refusal.
        source = bot._vk_draft_source(bot.get_draft(did))
        bot._store_social_adaptation(did, "vk", bot.reddit_post.source_hash(source),
                                     {"decision": "skip", "format": "skip", "reason": "Мало контекста.", "text": ""},
                                     from_draft=True)
        self.assertEqual(self.json(did, "read")[1]["state"], "unprepared")
        ready, release = Event(), Event()
        model_reply = self.generate.return_value

        def prepare_model(**kwargs):
            ready.set()
            release.wait(timeout=3)
            return model_reply

        self.generate.side_effect = prepare_model
        try:
            self.assertEqual(self.json(did, "prepare")[1]["state"], "preparing")
            self.assertTrue(ready.wait(timeout=1))
            self.assertEqual(self.json(did, "prepare")[1]["state"], "preparing")
            self.assertEqual(self.json(did, "read")[1]["state"], "preparing")
            self.assertEqual(self.pending_jobs(), [])
            self.sender.assert_not_called()
        finally:
            release.set()
        for _ in range(100):
            status, snapshot = self.json(did, "read")
            if snapshot["state"] == "ready":
                break
            time.sleep(0.01)
        self.assertEqual((status, snapshot["state"]), (200, "ready"))
        self.generate.assert_called_once()
        preview = snapshot["preview"]
        self.assertEqual(preview["text"], f"{VK_TEXT}\n\nИсточник: {SOURCE}")
        self.assertFalse(preview["needs_telegram"])
        self.assertEqual(self.pending_jobs(), [])
        status, queued = self.schedule(did, preview["choices"][0])
        self.assertEqual(status, 200)
        self.assertEqual(queued["job"], {"status": "queued", "scheduled_at": self.due.isoformat()})
        self.assertEqual(self.json(did, "read")[1]["job"], queued["job"])
        stored, = self.pending_jobs()
        self.assertEqual(stored["due"], self.due.isoformat())
        item = json.loads(stored["snapshot"])
        self.assertEqual(item["text"], preview["text"])
        self.assertEqual((item["mode"], item["images"], item["videos"]), ("text", [], []))
        bot.vk_plan.tick(bot, self.due - timedelta(seconds=1))
        self.sender.assert_not_called()
        self.network.assert_not_called()

    def test_rejects_non_owner_invalid_time_and_stale_approval(self):
        did = self.post()
        choice = self.choice(did)
        self.assertEqual(self.json(did, "read", user=OWNER + 1)[0], 403)
        self.assertEqual(self.json(did, "prepare", origin="https://other.example")[0], 403)
        self.assertEqual(self.schedule(did, choice, user=OWNER + 1)[0], 403)
        self.assertEqual(self.schedule(did, choice, clock="6:04")[0], 400)
        self.assertIn(self.schedule(did, choice, clock="24:00")[0], (400, 409))
        self.assertEqual(self.schedule(did, choice, date="2001-01-01")[0], 409)
        self.assertEqual(self.schedule(did, {**choice, "approval": "0" * 64})[0], 409)
        bot.update_draft(did, body="Текст изменился после просмотра.")
        self.assertEqual(self.schedule(did, choice)[0], 409)
        self.assertEqual(self.pending_jobs(), [])
        self.sender.assert_not_called()

    def test_rejects_repeat_and_date_collision_without_replacing_existing_job(self):
        first, second = self.post(), self.post()
        choice_first, choice_second = self.choice(first), self.choice(second)
        self.assertEqual(self.schedule(first, choice_first)[0], 200)
        self.assertEqual(self.schedule(first, choice_first, clock="19:00")[0], 409)
        self.assertEqual(self.schedule(second, choice_second)[0], 409)
        stored, = self.pending_jobs()
        self.assertEqual(stored["did"], first)
        self.assertEqual(stored["due"], self.due.isoformat())
        self.sender.assert_not_called()

    def test_media_proxy_checks_signature_and_mime_without_exposing_credentials(self):
        did = self.post(photo=PHOTO_ID)
        choice = self.choice(did, mode="image")
        self.assertEqual(choice["media"], [{"kind": "image", "index": 0}])
        self.assertNotIn(PHOTO_ID, json.dumps(choice))
        args = {"mode": "image", "approval": choice["approval"], "index": 0}
        self.assertEqual(self.request(did, "media", user=OWNER + 1, **args)[0], 403)
        self.tg_file.assert_not_called()
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.iter_content.return_value = [PNG]
        self.network.side_effect = None
        self.network.return_value = response
        status, headers, body = self.request(did, "media", **args)
        self.assertEqual(status, 200)
        self.assertIn(b"Content-Type: image/png", headers)
        self.assertNotIn(TOKEN.encode(), headers + body)
        self.assertEqual(body, PNG)
        self.tg_file.assert_called_once_with(PHOTO_ID)
        self.assertFalse(self.network.call_args.kwargs["allow_redirects"])
        response.iter_content.return_value = [b"<svg>unsafe document</svg>"]
        status, headers, body = self.request(did, "media", **args)
        self.assertEqual(status, 409)
        self.assertNotIn(b"<svg>", body)
        self.assertNotIn(TOKEN.encode(), headers + body)
        self.assertEqual(self.pending_jobs(), [])
        self.sender.assert_not_called()

    def test_compressed_vk_preview_and_scheduled_attachment_are_the_same_file(self):
        did = self.post(video="ORIGINAL_CLIP")
        original = self.choice(did, mode="video")
        data = b"\x00\x00\x00\x18ftypisom" + b"123456789012"
        args = {"upload": data, "approval": original["approval"]}
        self.assertEqual(self.request(did, "clip", user=OWNER + 1, **args)[0], 403)
        self.assertEqual(self.request(did, "clip", origin="https://other.example", **args)[0], 403)
        self.assertEqual(self.request(did, "clip", **{**args, "upload": b"wrong file"})[0], 409)
        with patch.object(bot.crosspost, "_ffmpeg_exe", return_value="ffmpeg"), \
             patch.object(bot.crosspost, "compress_video_file", side_effect=lambda exe, src, dst, limit, **kw: dst.write_bytes(data)), \
             patch.object(bot, "tg_api_multipart", return_value={"result":{"video":{"file_id":"COMPRESSED_CLIP"}}}):
            status, _, result = self.request(did, "clip", **args)
        self.assertEqual(status, 200, result)
        choice = next(c for c in json.loads(result)["preview"]["choices"] if c["mode"] == "video")
        self.assertNotEqual(choice["approval"], original["approval"])
        self.assertEqual(bot.get_draft(did)["video"], "ORIGINAL_CLIP")
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.iter_content.return_value = [data]
        self.network.side_effect = None
        self.network.return_value = response
        status, _, payload = self.request(did, "media", mode="video", approval=choice["approval"], index=0)
        self.assertEqual((status, payload), (200, data))
        self.tg_file.assert_called_with("COMPRESSED_CLIP")
        self.assertEqual(self.schedule(did, original)[0], 409)
        self.assertEqual(self.schedule(did, choice)[0], 200)
        item = json.loads(self.pending_jobs()[0]["snapshot"])
        self.assertEqual((item["videos"], item["video_files"]), (["ORIGINAL_CLIP"], ["COMPRESSED_CLIP"]))
        self.sender.return_value = {"ok": True, "post_id": 123}
        self.tg_file.reset_mock()
        with patch.dict(os.environ, {"VK_TOKEN": "test", "VK_GROUP_ID": "321"}):
            vk_plan.tick(bot, self.due)
        self.tg_file.assert_called_once_with("COMPRESSED_CLIP")
        self.assertTrue(self.sender.call_args.kwargs["require_video"])

    def test_preview_never_returns_telegram_file_urls_or_raw_token(self):
        for photo in (FILE_URL, "https://api.telegram.org./file/bot/secret.png",
                      f"https://example.org/photo.png?key={TOKEN}"):
            did = self.post(photo=photo)
            bot.prepare_vk_calendar_post(did)
            status, detail = self.json(did, "read")
            self.assertEqual(status, 200)
            self.assertEqual([choice["mode"] for choice in detail["preview"]["choices"]], ["text"])
            self.assertNotIn(TOKEN, json.dumps(detail))

    def test_threads_uses_same_calendar_flow_and_allows_owner_to_cancel(self):
        did = self.post()
        path = mini._THREADS_PATH
        prepared = {**PREPARED, "text": "Registration for the CS2 tournament is open."}
        self.generate.return_value.output_text = json.dumps(prepared)
        with patch("threads_api.ThreadsPublisher.publish") as send:
            bot.prepare_threads_calendar_post(did)
            status, detail = self.json(did, "read", path=path)
            self.assertEqual(status, 200)
            self.assertIsNone(detail["job"])
            self.assertEqual(detail["preview"]["text"], f"{prepared['text']}\n\nSource: {SOURCE}")
            choice, = detail["preview"]["choices"]
            self.assertEqual((choice["mode"], choice["media"]), ("text", []))
            self.assertEqual(self.schedule(did, choice, path=path, user=OWNER + 1)[0], 403)
            status, booked = self.schedule(did, choice, path=path)
            self.assertEqual(status, 200)
            self.assertEqual(booked["job"]["scheduled_at"], self.due.isoformat())
            rows = bot.publication_calendar.snapshot(bot)["rows"]
            self.assertEqual([(row["platform"], row["scheduled_at"]) for row in rows],
                             [("telegram", self.tg_due.isoformat()), ("threads", self.due.isoformat())])
            self.assertEqual(self.json(did, "cancel", path=path, user=OWNER + 1)[0], 403)
            status, cancelled = self.json(did, "cancel", path=path)
            self.assertEqual(status, 200)
            self.assertIsNone(cancelled["job"])
            self.assertEqual([row["platform"] for row in bot.publication_calendar.snapshot(bot)["rows"]], ["telegram"])
            send.assert_not_called()

    def test_threads_skip_can_prepare_and_approve_a_separate_poll(self):
        did = self.post(video="CLIP_FILE_ID")
        path = mini._THREADS_PATH
        skipped = {"decision": "skip", "format": "skip", "reason": "Недостаточно контекста для новости.", "text": ""}
        self.generate.return_value.output_text = json.dumps(skipped)
        bot.prepare_threads_calendar_post(did)
        status, detail = self.json(did, "read", path=path)
        self.assertEqual((status, detail["state"], detail["message"]), (200, "skipped", skipped["reason"]))
        self.assertTrue(detail["can_prepare_discussion"])
        alt = {"lead": "Registration is open. A fixed roster builds chemistry, while rotation makes room for more players.",
               "question": "What would you prioritize for a team entering this tournament?",
               "options": ["Build a fixed roster", "Rotate players"]}
        self.generate.return_value.output_text = json.dumps(alt)
        with patch("threads_api.ThreadsPublisher.publish") as send:
            self.assertEqual(self.json(did, "prepare_discussion", path=path, user=OWNER + 1)[0], 403)
            self.assertEqual(self.json(did, "prepare_discussion")[0], 400)
            status, detail = self.json(did, "prepare_discussion", path=path)
            self.assertEqual((status, detail["state"]), (200, "preparing"))
            deadline = time.monotonic() + 3
            while detail["state"] == "preparing" and time.monotonic() < deadline:
                time.sleep(0.02)
                _, detail = self.json(did, "read", path=path)
            self.assertEqual(detail["state"], "ready", detail)
            self.assertEqual(detail["preview"]["editorial_note"], skipped["reason"])
            self.assertEqual(detail["preview"]["poll_options"], alt["options"])
            self.assertIn(alt["question"], detail["preview"]["text"])
            self.assertIn(SOURCE, detail["preview"]["text"])
            self.assertEqual(bot.get_draft(did)["social_posts"]["threads"]["prepared"], skipped)
            self.assertIsNone(detail["job"])
            self.assertEqual(self.json(did, "prepare_discussion", path=path)[1]["state"], "ready")
            self.assertEqual(self.generate.call_count, 2)
            choice, = detail["preview"]["choices"]
            self.assertEqual(self.schedule(did, choice, path=path)[0], 200)
            send.assert_not_called()

    def test_threads_video_variant_previews_both_parts_and_claims_one_slot(self):
        clip = "https://video.twimg.com/example/clip.mp4"
        did = self.post(video=clip)
        path = mini._THREADS_PATH
        self.generate.return_value.output_text = json.dumps({
            "decision": "skip", "format": "skip", "reason": "Недостаточно контекста для новости.", "text": "",
        })
        bot.prepare_threads_calendar_post(did)
        alt = {"lead": "A fixed roster builds chemistry, while rotation makes room for more players.",
               "question": "What would you prioritize for a team entering this tournament?",
               "options": ["Build a fixed roster", "Rotate players"]}
        self.generate.return_value.output_text = json.dumps(alt)
        bot.prepare_threads_calendar_discussion(did)
        status, ready = self.json(did, "read", path=path)
        self.assertEqual(status, 200)
        video, plain = ready["preview"]["choices"]
        self.assertEqual(video["mode"], "video")
        self.assertEqual(video["media"], [{"kind": "video", "index": 0, "url": clip}])
        self.assertIn(SOURCE, video["video_caption"])
        self.assertIn("Poll in the first reply", video["video_caption"])
        self.assertEqual(video["poll_text"], alt["question"])
        self.assertEqual(plain["mode"], "text")
        with patch("threads_api.ThreadsPublisher.publish") as publish:
            self.assertEqual(self.schedule(did, {**video, "approval": plain["approval"]}, path=path)[0], 409)
            self.assertEqual(self.schedule(did, video, path=path)[0], 200)
            self.assertEqual(self.schedule(did, plain, path=path)[0], 409)
            self.assertIsNotNone(bot.threads_plan.entry(bot, did))
            publish.assert_not_called()

    def test_discord_and_x_can_book_while_rejected_facebook_stays_out_of_queue(self):
        did = self.post()
        prepared = {**PREPARED, "text": "Registration for the CS2 tournament is open."}
        self.generate.return_value.output_text = json.dumps(prepared)
        estimate = {"remaining": 4.9, "limit": 5, "max_cost": 0.21, "available": True}
        with patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/test",
                                    "FACEBOOK_PAGE_ID": "123", "FACEBOOK_PAGE_ACCESS_TOKEN": "test",
                                    "FACEBOOK_GRAPH_VERSION": "v26.0"}), \
             patch("social_api.SocialAPI.x_publication_budget", return_value=estimate), \
             patch("social_api.SocialAPI._identity", side_effect=bot.social_controls.social_api.Rejected("HTTP 401")), \
             patch("social_api.SocialAPI.publish") as publish:
            for platform in ("discord", "x", "facebook"):
                path = mini._DATA_PATH + "/" + platform
                bot._prepare_calendar_post(did, platform)
                status, detail = self.json(did, "read", path=path)
                self.assertEqual(status, 200)
                self.assertEqual(detail["state"], "ready")
                if platform == "x":
                    self.assertEqual(detail["budget"], estimate)
                if platform == "facebook":
                    self.assertFalse(detail["connection"]["available"])
                choice, = detail["preview"]["choices"]
                code, response = self.schedule(did, choice, path=path)
                self.assertEqual(code, 409 if platform == "facebook" else 200, (platform, response))
            rows = bot.publication_calendar.snapshot(bot)["rows"]
            self.assertEqual({row["platform"] for row in rows}, {"telegram", "discord", "x"})
            self.sender.assert_not_called()
            publish.assert_not_called()

    def test_facebook_video_facts_require_owner_selection_before_new_preview(self):
        clip = "https://video.twimg.com/example/clip.mp4"
        did = self.post(video=clip)
        path = mini._DATA_PATH + "/facebook"
        skipped = {"decision": "skip", "format": "skip", "reason": "Не хватает фактов о клипе.", "text": ""}
        self.generate.return_value.output_text = json.dumps(skipped)
        observed = [{"time_seconds": 28, "text": "На экране 42 HP."},
                    {"time_seconds": 68, "text": "Игрок выиграл раунд."}]
        adapted = {**PREPARED, "text": "Forty-two HP and one opponent left. What's your default move?"}

        def settled(room):
            deadline = time.monotonic() + 3
            while room["state"] == "preparing" and time.monotonic() < deadline:
                time.sleep(0.02)
                _, room = self.json(did, "read", path=path)
            return room

        with patch.dict(os.environ, {"FACEBOOK_PAGE_ID": "123", "FACEBOOK_PAGE_ACCESS_TOKEN": "test",
                                    "FACEBOOK_GRAPH_VERSION": "v26.0"}), \
             patch("social_api.SocialAPI._identity", return_value={"id": "123"}), \
             patch.object(bot.facebook_clip_media, "sample_frames", return_value=[{"time_seconds": 28}]) as sample, \
             patch.object(bot.facebook_clip_editor, "observe", return_value=observed), \
             patch.object(bot.facebook_clip_editor, "prepare_post", return_value=adapted) as write, \
             patch("social_api.SocialAPI.publish") as publish:
            bot._prepare_calendar_post(did, "facebook")
            status, room = self.json(did, "read", path=path)
            self.assertEqual((status, room["state"], room["can_prepare_clip_review"]), (200, "skipped", True))
            self.assertEqual(self.json(did, "prepare_clip_review", path=path, user=OWNER + 1)[0], 403)
            self.assertEqual(self.json(did, "prepare_clip_review", path=mini._THREADS_PATH)[0], 400)
            status, room = self.json(did, "prepare_clip_review", path=path)
            self.assertEqual((status, room["state"]), (200, "preparing"))
            room = settled(room)
            self.assertEqual(room["state"], "clip_review", room)
            review = room["clip_review"]
            self.assertEqual(review["video_url"], clip)
            self.assertEqual(review["facts"], [{"id": 1, **observed[0]}, {"id": 2, **observed[1]}])
            self.assertEqual(bot.get_draft(did)["social_posts"]["facebook"]["prepared"], skipped)
            sample.assert_called_once()
            write.assert_not_called()
            self.assertEqual(self.json(did, "confirm_clip_facts", path=path, revision=review["revision"], factIds=[])[0], 400)
            self.assertEqual(self.json(did, "confirm_clip_facts", path=path, revision="0" * 64, factIds=[1])[0], 409)
            self.assertEqual(self.json(did, "confirm_clip_facts", path=path, revision=review["revision"], factIds=[3])[0], 409)
            status, room = self.json(did, "confirm_clip_facts", path=path, revision=review["revision"], factIds=[1])
            self.assertEqual((status, room["state"]), (200, "preparing"))
            room = settled(room)
            self.assertEqual(room["state"], "ready", room)
            self.assertEqual(write.call_args.args[1], [observed[0]])
            self.assertEqual(room["preview"]["editorial_note"], skipped["reason"])
            self.assertIn(SOURCE, room["preview"]["text"])
            self.assertIsNone(room["job"])
            choice, = room["preview"]["choices"]
            self.assertEqual(choice["mode"], "video")
            self.assertEqual(choice["media"], [{"kind": "video", "index": 0, "url": clip}])
            self.assertEqual(self.schedule(did, {**choice, "mode": "text"}, path=path)[0], 409)
            self.assertEqual(self.schedule(did, choice, path=path)[0], 200)
            publish.assert_not_called()

    def test_facebook_previews_a_saved_telegram_clip_for_the_owner(self):
        ref = "Saved_Telegram_Clip"
        did = self.post(video=ref)
        self.generate.return_value.output_text = json.dumps({**PREPARED, "text": "Registration is open."})
        path = mini._DATA_PATH + "/facebook"
        file = Path(bot.DATA_DIR) / "clip.mp4"
        file.write_bytes(b"the original video")
        with patch.object(bot.facebook_clip_media, "downloaded_clip", return_value=nullcontext(file)) as download:
            bot._prepare_calendar_post(did, "facebook")
            status, room = self.json(did, "read", path=path)
            self.assertEqual((status, room["state"]), (200, "ready"))
            video, plain = room["preview"]["choices"]
            self.assertEqual((video["mode"], plain["mode"]), ("video", "text"))
            self.assertEqual(video["media"], [{"kind": "video", "index": 0}])
            fields = {"path": path, "mode": "video", "approval": video["approval"], "index": 0}
            self.assertEqual(self.request(did, "media", user=OWNER + 1, **fields)[0], 403)
            download.assert_not_called()
            status, headers, content = self.request(did, "media", **fields)
            self.assertEqual((status, content), (200, file.read_bytes()))
            self.assertIn(b"video/mp4", headers)
            download.assert_called_once_with(bot, ref)

    def test_facebook_repost_opens_preview_before_owner_can_schedule_again(self):
        clip = "https://video.twimg.com/example/clip.mp4"
        did = self.post(video=clip)
        path = mini._DATA_PATH + "/facebook"
        self.generate.return_value.output_text = json.dumps({**PREPARED, "text": "Registration is open."})
        with patch.dict(os.environ, {"FACEBOOK_PAGE_ID": "123", "FACEBOOK_PAGE_ACCESS_TOKEN": "test",
                                    "FACEBOOK_GRAPH_VERSION": "v26.0"}), \
             patch("social_api.SocialAPI._identity", return_value={"id": "123"}), \
             patch("social_api.SocialAPI._request", return_value={"id": "123_456"}) as send:
            bot._prepare_calendar_post(did, "facebook")
            _, room = self.json(did, "read", path=path)
            video, text = room["preview"]["choices"]
            self.assertNotIn("can_repost", room)
            self.assertEqual(self.schedule(did, text, path=path)[0], 200)
            bot.network_plan.tick(bot, self.due)
            send.assert_called_once()

            status, room = self.json(did, "read", path=path)
            self.assertEqual((status, room["job"]["status"], room["can_repost"]), (200, "sent", True))
            self.assertIsNone(room["preview"])
            self.assertEqual(self.json(did, "prepare_repost", user=OWNER + 1, path=path)[0], 403)
            self.assertEqual(self.json(did, "prepare_repost", path=mini._THREADS_PATH)[0], 400)
            status, room = self.json(did, "prepare_repost", path=path)
            self.assertEqual((status, room["state"], room["repost_preview"]), (200, "ready", True))
            self.assertIn(SOURCE, room["preview"]["text"])
            self.assertEqual(room["previous_url"], "https://www.facebook.com/123/posts/456")
            choice, = room["preview"]["choices"]
            self.assertEqual(choice["media"], [{"kind": "video", "index": 0, "url": clip}])
            self.assertEqual(self.schedule(did, video, path=path)[0], 409)
            status, room = self.schedule(did, choice, path=path, clock="19:00")
            self.assertEqual((status, room["job"]["status"]), (200, "queued"))
            self.assertEqual(self.schedule(did, choice, path=path)[0], 409)
            status, room = self.json(did, "cancel", path=path)
            self.assertEqual((status, room["job"]["status"], room["can_repost"]), (200, "sent", True))
            send.assert_called_once()

    def test_manual_platforms_offer_prepared_text_and_book_only_reminders(self):
        did = self.post()
        self.generate.return_value.output_text = json.dumps({
            "decision": "adapt", "format": "image", "reason": "Подходит для карточки",
            "caption": "Registration is open.", "slides": [{"headline": "CS2", "text": "Open registration"}],
            "video_script": "", "asset_notes": "Use an approved cover.",
        })
        reddit = {"title": "CS2 registration", "body": "Registration is open.",
                  "cover_headline": "CS2", "cover_subline": "Open registration"}
        with patch.object(bot.reddit_post, "prepare", return_value=reddit), patch.object(bot, "tg_api_multipart") as send:
            for platform in ("instagram", "reddit"):
                path = mini._DATA_PATH + "/" + platform
                self.assertEqual(self.json(did, "read", path=path)[1]["state"], "unprepared")
                bot._prepare_calendar_post(did, platform)
                status, detail = self.json(did, "read", path=path)
                self.assertEqual((status, detail["state"], detail["manual"]), (200, "ready", True))
                self.assertTrue(detail["target_url"].startswith("https://"))
                self.assertIn("Registration is open.", detail["preview"]["text"])
                self.assertTrue(detail["preview"]["notes"])
                choice, = detail["preview"]["choices"]
                self.assertEqual(self.schedule(did, choice, path=path)[0], 200)
                self.assertEqual(self.json(did, "mark_published", path=path)[0], 409)
            self.assertEqual({row["platform"] for row in bot.publication_calendar.snapshot(bot)["rows"]},
                             {"telegram", "instagram", "reddit"})
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
