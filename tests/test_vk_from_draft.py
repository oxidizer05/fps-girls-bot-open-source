"""Run the owner-facing VK scheduling flow with real storage and mocked APIs."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("OPENAI_API_KEY", "test")
import fps_girls_bot as bot
import vk_plan


SOURCE = "https://example.org/tournament/registration"
CHANNEL = -1001234
TELEGRAM_POST = "https://t.me/fpsgirlschannel/700"
VK_TEXT = "Регистрация на женский турнир CS2 открыта."
PREPARED = {"decision": "adapt", "reason": "Есть практическая польза для команды.",
            "format": "text", "text": VK_TEXT}
SKIPPED = {"decision": "skip", "reason": "Мало контекста.", "format": "skip", "text": ""}


class VKFromDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vk_from_draft_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, VK_TOKEN="test", VK_GROUP_ID="123")
        env.start()
        self.addCleanup(env.stop)
        for name, value in {
            "DATA_DIR": str(self.root), "CHANNEL_ID": CHANNEL, "_distribution_runtime": True,
            "DRAFTS_PATH": str(self.root / "drafts.json"), "CROSSMAP_PATH": str(self.root / "crossmap.json"),
            "SETTINGS_PATH": str(self.root / "settings.json"), "SEEN_PATH": str(self.root / "seen.json"),
            "NEWS_HISTORY_PATH": str(self.root / "history.json"), "EDITORIAL_EXAMPLES_PATH": str(self.root / "examples.sqlite3"),
            "_seen_cache": [None], "_pending_schedule": {}, "_pending_rewrite": {},
            "_pending_photo": {}, "_pending_replace": {}, "_pending_link": {},
        }.items():
            p = patch.object(bot, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.owner = bot.OWNER_CHAT_ID
        self.telegram = self.mock(bot, "tg_api", return_value={"ok": True, "result": {"message_id": 70}})
        self.notice = self.mock(bot, "tg_send", return_value=[70])
        self.mock(bot, "tg_api_multipart", return_value={"ok": True})
        self.permalink = self.mock(bot, "channel_post_url", return_value=TELEGRAM_POST)
        self.resolve_media = self.mock(bot, "tg_file_url", return_value="https://example.org/media.mp4")
        self.vk = self.mock(bot.crosspost, "send_to_vk", return_value={"ok": True, "post_id": 11})
        self.model = self.mock(bot.ai_provider, "generate", return_value=SimpleNamespace(
            status="completed", output=[], output_text=json.dumps(PREPARED, ensure_ascii=False)))
        self.http = self.mock(bot.requests.sessions.Session, "request", side_effect=AssertionError("Unexpected HTTP request"))
        self.addCleanup(self.http.assert_not_called)

    def mock(self, module, name, **kwargs):
        patcher = patch.object(module, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def draft(self, source=SOURCE, video=""):
        return bot.add_draft("Турнир CS2", "Регистрация на турнир открылась.",
                             format="article", source_url=source, video=video)

    def callback(self, data):
        bot.handle_callback({"id": "test", "from": {"id": self.owner}, "data": data,
                             "message": {"chat": {"id": self.owner}, "message_id": 70}})

    def buttons(self):
        return [button["callback_data"] for call in self.telegram.call_args_list
                for row in call.kwargs.get("reply_markup", {}).get("inline_keyboard", [])
                for button in row if "callback_data" in button]

    def queue(self, did, mode="text"):
        self.callback(f"sp:vk:{did}")
        button = next(b for b in self.buttons() if b.startswith(f"vkqueue:{did}:") and f":{mode}:" in b)
        self.callback(button)
        row = self.job(did)
        self.assertEqual(row["state"], "queued")
        self.vk.assert_not_called()
        return datetime.fromisoformat(row["due"])

    def job(self, did):
        with vk_plan.database(bot) as db:
            return dict(db.execute("SELECT * FROM queue WHERE did=?", (did,)).fetchone())

    def record_telegram_publication(self, did):
        bot.update_draft(did, scheduled_at=None, published={"chat_id": CHANNEL, "message_ids": [700]})

    def test_other_platforms_button_replaces_cached_vk_skip_with_video_caption(self):
        url = "https://x.com/SourceAccount/status/123"
        caption = "Хайлайты Джамы."
        did = bot.add_draft(caption, "Видео от @SourceAccount.", format="article", source_url=url, video="CLIP")
        self.record_telegram_publication(did)
        self.mock(bot.distribution, "cached", return_value={
            "region": "unclear", "platforms": [{"platform": "vk", "recommend": False,
                "reason": SKIPPED["reason"], "angle": "Пропустить", "format": "Пропустить"}]})
        source = bot._single_social_source(bot.get_draft(did))
        bot.update_draft(did, social_posts={"vk": {"version": bot.social_post.VERSION,
            "source_hash": bot.reddit_post.source_hash(source), "prepared": SKIPPED}})
        prepared = {"decision": "adapt", "reason": "Короткая подпись к подборке.",
                    "format": "text", "text": caption}
        self.model.return_value.output_text = json.dumps(prepared)

        self.callback(f"sother:{did}")
        button = next(b for b in self.buttons() if b == f"sp:vk:{did}")
        self.callback(button)

        self.assertEqual(bot.get_draft(did)["social_posts"]["vk"]["prepared"], prepared)
        self.assertTrue(any(caption in call.args[1] and url in call.args[1]
                            for call in self.notice.call_args_list))
        self.assertTrue(any(call.args == ("sendVideo",) and call.kwargs["video"] == "CLIP"
                            and call.kwargs["chat_id"] == self.owner for call in self.telegram.call_args_list))
        self.assertTrue(any(b.startswith(f"vknow:{did}:") and b.endswith(":video") for b in self.buttons()))
        bot.handle_social_post_command(str(did), "vk", self.owner)
        self.model.assert_called_once()
        self.assertIsNone(vk_plan.entry(bot, did))
        self.vk.assert_not_called()

    def test_model_skip_is_rejected_during_manual_vk_preparation(self):
        did = self.draft()
        self.model.return_value.output_text = json.dumps(SKIPPED)
        self.callback(f"sp:vk:{did}")
        schema = self.model.call_args.kwargs["schema"]["properties"]
        self.assertEqual(schema["decision"]["enum"], ["adapt"])
        self.assertEqual(schema["format"]["enum"], ["text"])
        self.assertNotIn("vk", bot.get_draft(did).get("social_posts", {}))
        self.assertFalse(any(b.startswith("vkqueue:") for b in self.buttons()))
        self.vk.assert_not_called()

    def test_published_owner_clip_keeps_the_original_credit_in_the_vk_preview(self):
        credit = "https://t.me/jammiecs"
        did = bot.add_draft("хайлайтики Джамы", f"источник [@jammiecs]({credit})", own=True, video="CLIP")
        self.record_telegram_publication(did)
        self.model.return_value.output_text = json.dumps({**PREPARED, "text": "Хайлайты Джамы."})
        self.callback(f"sp:vk:{did}")
        prefix = bot.get_draft(did)["social_posts"]["vk"]["source_hash"][:16]
        item = vk_plan.snapshot(bot, did, prefix, "video")
        self.assertEqual(item["text"], f"Хайлайты Джамы.\n\nИсточник: {credit}")
        self.assertEqual(item["videos"], ["CLIP"])
        self.vk.assert_not_called()

        other = bot.add_draft("Мой пост", f"Смотрите также [канал]({credit})", own=True)
        self.record_telegram_publication(other)
        self.assertFalse(bot._vk_uses_draft_source(bot.get_draft(other)))

    def test_public_source_can_be_queued_and_published_before_telegram(self):
        did = self.draft(video="TELEGRAM_VIDEO")
        callbacks = [button["callback_data"] for row in bot.draft_keyboard(did)["inline_keyboard"] for button in row]
        self.assertIn(f"pcal:{did}", callbacks)
        self.callback(f"pcal:{did}")
        self.assertIn(f"sp:vk:{did}", self.buttons())
        due = self.queue(did, mode="video")
        self.assertTrue(bot.get_draft(did)["social_posts"]["vk"]["from_draft"])
        self.assertFalse(any(b.startswith(f"vknow:{did}:") for b in self.buttons()))
        self.assertEqual(bot.get_draft(did).get("published"), None)
        model_input = self.model.call_args.kwargs["input"]
        self.assertNotIn("TELEGRAM_VIDEO", model_input)
        self.resolve_media.assert_not_called()
        item = json.loads(self.job(did)["snapshot"])
        self.assertEqual(item["text"], f"{VK_TEXT}\n\nИсточник: {SOURCE}")
        self.assertEqual(item["videos"], ["TELEGRAM_VIDEO"])
        vk_plan.tick(bot, due - timedelta(seconds=1))
        self.vk.assert_not_called()

        vk_plan.tick(bot, due)
        vk_plan.tick(bot, due + timedelta(minutes=1))
        self.assertEqual(self.job(did)["state"], "sent")
        self.vk.assert_called_once()
        self.assertEqual(self.vk.call_args.args, (item["text"], []))
        self.assertEqual(self.vk.call_args.kwargs["video_urls"], ["https://example.org/media.mp4"])
        self.assertTrue(self.vk.call_args.kwargs["require_video"])
        self.permalink.assert_not_called()

    def test_source_less_job_waits_if_telegram_has_not_published_and_does_not_send_late(self):
        did = self.draft(source="")
        due = self.queue(did)
        self.assertTrue(json.loads(self.job(did)["snapshot"])["awaits_telegram_url"])
        vk_plan.tick(bot, due)
        self.assertEqual(self.job(did)["state"], "waiting_telegram")
        self.assertTrue(any("ждёт Telegram" in call.args[1] for call in self.notice.call_args_list))
        self.record_telegram_publication(did)
        vk_plan.tick(bot, due + timedelta(minutes=5))
        self.assertEqual(self.job(did)["state"], "waiting_telegram")
        self.vk.assert_not_called()
        self.permalink.assert_not_called()

    def test_source_less_job_receives_real_telegram_link_at_confirmed_custom_time(self):
        did = self.draft(source="")
        self.callback(f"sp:vk:{did}")
        self.callback(next(b for b in self.buttons() if b.startswith(f"vkcustom:{did}:") and b.endswith(":text")))
        due = (datetime.now(vk_plan.MSK) + timedelta(days=2)).replace(hour=20, minute=23, second=0, microsecond=0)
        bot.process_message(self.owner, due.strftime("%d.%m.%Y %H:%M"))
        confirm = next(b for b in self.buttons() if b.startswith("vkconfirm:"))
        with vk_plan.database(bot) as db:
            self.assertIsNone(db.execute("SELECT did FROM queue WHERE did=?", (did,)).fetchone())
        self.callback(confirm)
        self.assertEqual(datetime.fromisoformat(self.job(did)["due"]), due)
        self.vk.assert_not_called()
        self.permalink.assert_not_called()
        self.record_telegram_publication(did)

        vk_plan.tick(bot, due)
        self.assertEqual(self.job(did)["state"], "sent")
        self.permalink.assert_called_once_with(700)
        self.vk.assert_called_once()
        self.assertEqual(self.vk.call_args.args, (f"{VK_TEXT}\n\nИсточник: {TELEGRAM_POST}", []))
        self.vk.call_args.kwargs["before_publish"]()
        self.assertEqual(bot.load_crossmap()["700"]["vk_post_id"], 11)

    def test_waiting_job_can_be_moved_without_generating_a_new_adaptation(self):
        did = self.draft(source="")
        first = self.queue(did)
        vk_plan.tick(bot, first)
        self.record_telegram_publication(did)
        second = (first + timedelta(days=1)).replace(hour=20, minute=3)
        bot.process_message(self.owner, f"/vkplan перенести {did}")
        bot.process_message(self.owner, second.strftime("%d.%m.%Y %H:%M"))
        self.assertEqual(self.job(did)["state"], "waiting_telegram")
        confirm = [b for b in self.buttons() if b.startswith("vkconfirm:")][-1]
        self.callback(confirm)
        self.assertEqual(self.job(did)["state"], "queued")
        self.assertEqual(datetime.fromisoformat(self.job(did)["due"]), second)
        self.vk.assert_not_called()
        vk_plan.tick(bot, second)
        self.model.assert_called_once()
        self.vk.assert_called_once()

    def test_active_job_survives_draft_retention(self):
        did = self.draft()
        due = self.queue(did)
        for i in range(51):
            bot.add_draft(f"Черновик {i}", "Материал")
        self.assertIsNotNone(bot.get_draft(did))
        vk_plan.tick(bot, due)
        self.vk.assert_called_once()

    def test_unavailable_approved_image_stops_publication(self):
        did = self.draft()
        bot.update_draft(did, photo="PHOTO_ID")
        due = self.queue(did, mode="image")
        self.resolve_media.return_value = ""
        vk_plan.tick(bot, due)
        self.assertEqual(self.job(did)["state"], "review")
        self.vk.assert_not_called()

    def test_changes_to_body_or_video_stop_the_previously_approved_job(self):
        for key in ("body", "video"):
            with self.subTest(key=key):
                did = self.draft(video="TELEGRAM_VIDEO")
                due = self.queue(did, mode="video")
                bot.update_draft(did, **{key: "Новое содержание" if key == "body" else "REPLACED_VIDEO"})
                vk_plan.tick(bot, due)
                self.assertEqual(self.job(did)["state"], "review")
        self.vk.assert_not_called()
        self.resolve_media.assert_not_called()


if __name__ == "__main__":
    unittest.main()
