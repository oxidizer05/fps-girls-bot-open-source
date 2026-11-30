"""Approval, calendar rollover and uncertain-send behavior without network calls."""
import copy
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reddit_post
import selected_publish
import social_controls
import social_post
import vk_plan as plan


class FakeBot:
    def __init__(self, directory):
        self.DATA_DIR = directory
        self.OWNER_CHAT_ID = 7
        self.os = os
        self.day = "2026-11-16"
        self.records = {}
        self.tg_send = Mock(return_value=[1])
        self.tg_api = Mock(return_value={"ok": True})
        self.crosspost = NS(send_to_vk=Mock(return_value={"ok": True, "post_id": 11}))
        self.tg_file_url = Mock(return_value="https://example.org/image.jpg")

    def get_draft(self, did):
        return copy.deepcopy(self.records.get(did, {}))

    def _single_social_source(self, d):
        return {"title": d["title"], "body": d["body"], "source_url": "https://example.org/cup",
                "current_date_msk": self.day, "assets": {"photo_available": bool(d.get("photo"))},
                "media_hash": reddit_post.source_hash(d.get("photo")), "region": "international"}

    def add(self, did):
        d = self.records[did] = {"id": did, "title": "Турнир CS2", "body": "Финал 20 ноября.", "photo": "PHOTO"}
        stamp = reddit_post.source_hash(self._single_social_source(d))
        d["social_posts"] = {"vk": {"version": social_post.VERSION, "source_hash": stamp,
            "prepared": {"decision": "adapt", "reason": "Результат для сообщества.", "format": "text",
                         "text": "Финал CS2 состоится 20 ноября. Какую команду поддерживаете?"}}}
        return f"{did}:{stamp[:16]}:image"


class VKPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bot = FakeBot(self.temp.name)
        self.now = datetime(2026, 11, 16, 12, tzinfo=plan.MSK)  # Monday
        media_patch = patch.object(selected_publish, "media", side_effect=lambda b, d, p: [d["photo"]] if d.get("photo") else [])
        media_patch.start()
        self.addCleanup(media_patch.stop)
        env = patch.dict(os.environ, VK_TOKEN="test", VK_GROUP_ID="123")
        env.start()
        self.addCleanup(env.stop)

    def rows(self):
        with plan.database(self.bot) as db:
            return [dict(r) for r in db.execute("SELECT * FROM queue ORDER BY due")]

    def enqueue(self, did=1, mode="image"):
        arg = self.bot.add(did).rsplit(":", 1)[0] + ":" + mode
        with plan.database(self.bot) as db:
            try:
                due = plan.next_slot(db, self.now)
            except plan.SocialAPIError:
                due = self.now.replace(hour=18)
        plan.approve(self.bot, "vkqueue", arg + ":" + str(int(due.timestamp())), self.now)
        return arg

    def test_three_spaced_slots_and_week_capacity_no_send_on_approval(self):
        for did in range(1, 5):
            self.enqueue(did)
        rows = self.rows()
        self.assertEqual([datetime.fromisoformat(r["due"]).weekday() for r in rows], [0, 2, 4])
        self.assertTrue(all(datetime.fromisoformat(r["due"]).hour == 18 for r in rows))
        self.assertIn("заняты", self.bot.tg_send.call_args.args[1])
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_restart_and_date_rollover_preserve_exact_approved_text_and_picture(self):
        self.enqueue()
        expected = json.loads(self.rows()[0]["snapshot"])["text"]
        # Move to Wednesday to exercise a different current_date_msk.
        with plan.database(self.bot) as db:
            due = (self.now + timedelta(days=2)).replace(hour=18)
            db.execute("UPDATE queue SET due=?", (due.isoformat(),))
        self.bot.day = "2026-11-18"
        plan.tick(self.bot, due)
        plan.tick(self.bot, due + timedelta(seconds=20))
        self.assertEqual(self.rows()[0]["state"], "sent")
        self.bot.crosspost.send_to_vk.assert_called_once_with(expected, ["https://example.org/image.jpg"])
        self.assertEqual(len(plan.sent_rows(self.bot)), 1)

    def test_edit_photo_text_prepared_or_version_requires_new_approval(self):
        for change in ("photo", "body", "prepared", "version"):
            with self.subTest(change=change):
                did = len(self.bot.records) + 1
                self.enqueue(did)
                if change in ("photo", "body"):
                    self.bot.records[did][change] += " changed"
                elif change == "prepared":
                    self.bot.records[did]["social_posts"]["vk"]["prepared"]["text"] += " Changed"
                else:
                    self.bot.records[did]["social_posts"]["vk"]["version"] = -1
                row = next(r for r in self.rows() if r["did"] == did)
                plan.tick(self.bot, datetime.fromisoformat(row["due"]))
                self.assertEqual(next(r for r in self.rows() if r["did"] == did)["state"], "review")
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_stale_preview_rejected_before_queue_or_api(self):
        arg = self.bot.add(1)
        self.bot.records[1]["body"] += " Правка"
        plan.approve(self.bot, "vkqueue", arg + ":" + str(int(self.now.replace(hour=18).timestamp())), self.now)
        self.assertFalse(self.rows())
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_cancel_pause_and_resume_do_not_release_stale_backlog(self):
        self.enqueue()
        plan.command(self.bot, "off", 7)
        plan.tick(self.bot, self.now.replace(hour=18))
        self.assertEqual(self.rows()[0]["state"], "queued")
        plan.command(self.bot, "on", 7)
        plan.tick(self.bot, self.now + timedelta(days=1))
        self.assertEqual(self.rows()[0]["state"], "review")
        plan.command(self.bot, "отменить 1", 7)
        self.assertEqual(self.rows()[0]["state"], "cancelled")
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_unknown_send_is_durable_and_never_retried(self):
        self.enqueue()
        self.bot.crosspost.send_to_vk.side_effect = TimeoutError()
        due = self.now.replace(hour=18)
        plan.tick(self.bot, due)
        plan.tick(self.bot, due + timedelta(minutes=1))
        self.assertEqual(self.rows()[0]["state"], "uncertain")
        self.bot.crosspost.send_to_vk.assert_called_once()
        # The original private button must not bypass the durable claim.
        plan.approve(self.bot, "vknow", self.bot.add(1), self.now)
        self.bot.crosspost.send_to_vk.assert_called_once()

    def test_sending_state_after_crash_is_not_retried(self):
        self.enqueue()
        with plan.database(self.bot) as db:
            db.execute("UPDATE queue SET state='sending'")
        plan.tick(self.bot, self.now.replace(hour=18))
        self.bot.crosspost.send_to_vk.assert_not_called()
        self.assertIn("проверь ленту", plan.status(self.bot, self.now))

    def test_text_only_approval_omits_image_and_does_not_duplicate_queued_post(self):
        arg = self.enqueue(mode="text")
        plan.approve(self.bot, "vknow", arg, self.now)
        plan.tick(self.bot, self.now.replace(hour=18))
        self.bot.crosspost.send_to_vk.assert_called_once()
        self.assertEqual(self.bot.crosspost.send_to_vk.call_args.args[1], [])
        self.assertEqual(self.rows()[0]["state"], "sent")

    def test_settings_are_owner_only_validate_days_and_preserve_approved_dates(self):
        self.enqueue()
        old_due = self.rows()[0]["due"]
        plan.command(self.bot, "off", -1)
        with plan.database(self.bot) as db:
            self.assertTrue(plan.config(db)[0])
        plan.command(self.bot, "дни пн пн ср", 7)
        self.assertIn("от 3 разных", self.bot.tg_send.call_args.args[1])
        plan.command(self.bot, "дни вт чт сб", 7)
        plan.command(self.bot, "время 19:30", 7)
        self.assertEqual(self.rows()[0]["due"], old_due)
        self.enqueue(2)
        due = datetime.fromisoformat(self.rows()[1]["due"])
        self.assertEqual((due.weekday(), due.hour, due.minute), (1, 19, 30))

    def test_weekly_progress_and_sparse_reminders(self):
        self.enqueue()
        report = plan.status(self.bot, self.now)
        self.assertIn("подтверждено ботом: 0", report)
        self.assertIn("согласовано на эту неделю: 1", report)
        self.assertIn("не хватает: 2", report)
        self.bot.tg_send.reset_mock()
        plan.tick(self.bot, self.now)
        plan.tick(self.bot, self.now + timedelta(minutes=1))
        self.bot.tg_send.assert_called_once()

    def test_old_publication_schema_migrates_without_losing_receipts(self):
        path = Path(self.temp.name) / "selected_publications.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE sends (platform TEXT, did INTEGER, fingerprint TEXT, state TEXT, receipt TEXT, PRIMARY KEY(platform,did))")
            db.execute("INSERT INTO sends VALUES ('vk',99,'old','sent','old-receipt')")
        self.assertEqual(plan.sent_rows(self.bot), [])
        plan.approve(self.bot, "vknow", self.bot.add(1), self.now)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT receipt FROM sends WHERE did=99").fetchone()[0], "old-receipt")
            self.assertIsNotNone(db.execute("SELECT sent_at FROM sends WHERE did=1").fetchone()[0])

    def test_visual_confirmation_or_text_choice_and_legacy_button_rejected(self):
        arg = self.bot.add(1)
        stamp = reddit_post.source_hash(self.bot._single_social_source(self.bot.records[1]))
        social_controls.offer_publish(self.bot, 1, "vk", stamp)
        kwargs = self.bot.tg_api.call_args.kwargs
        self.assertIn("15%", kwargs["text"])
        buttons = [r[0] for r in kwargs["reply_markup"]["inline_keyboard"]]
        self.assertEqual(len(buttons), 6)
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for b in buttons))
        social_controls.publish_callback(self.bot, "vk:" + arg.rsplit(":", 1)[0])
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_week_boundaries_use_moscow_and_count_only_confirmed_bot_sends(self):
        path = Path(self.temp.name) / "selected_publications.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE sends (platform TEXT, did INTEGER, state TEXT, sent_at TEXT)")
            # Monday 00:00 MSK is Sunday 21:00 UTC.
            for did, at, state in [(1, "2026-11-15T20:59:59+00:00", "sent"),
                                   (2, "2026-11-15T21:00:00+00:00", "sent"),
                                   (3, "2026-11-22T21:00:00+00:00", "sent"),
                                   (4, "2026-11-16T10:00:00+00:00", "uncertain")]:
                db.execute("INSERT INTO sends VALUES ('vk',?,?,?)", (did, state, at))
        self.assertIn("подтверждено ботом: 1", plan.status(self.bot, self.now))

    def test_unapproved_news_never_leaves_bot_and_duplicate_approval_keeps_date(self):
        arg = self.bot.add(1)
        plan.tick(self.bot, self.now.replace(hour=18))
        self.bot.crosspost.send_to_vk.assert_not_called()
        queued_arg = arg + ":" + str(int(self.now.replace(hour=18).timestamp()))
        plan.approve(self.bot, "vkqueue", queued_arg, self.now)
        first = self.rows()[0]["due"]
        plan.approve(self.bot, "vkqueue", queued_arg, self.now + timedelta(minutes=1))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["due"], first)

    def test_buttons_and_command_are_owner_only_in_runtime(self):
        os.environ.setdefault("OPENAI_API_KEY", "test")
        import fps_girls_bot as bot
        with patch.object(bot, "tg_api"), patch.object(plan, "approve") as approve:
            bot.handle_callback({"from": {"id": -1}, "data": "vkqueue:1:aaaaaaaaaaaaaaaa:text:1794841200"})
            approve.assert_not_called()
            bot.handle_callback({"from": {"id": bot.OWNER_CHAT_ID}, "data": "vkqueue:1:aaaaaaaaaaaaaaaa:text:1794841200"})
            approve.assert_called_once_with(bot, "vkqueue", "1:aaaaaaaaaaaaaaaa:text:1794841200")

    def test_slot_change_never_silently_changes_approved_date(self):
        arg = self.bot.add(1)
        old_due = self.now.replace(hour=18)
        plan.command(self.bot, "время 19:00", 7)
        plan.approve(self.bot, "vkqueue", arg + ":" + str(int(old_due.timestamp())), self.now)
        self.assertFalse(self.rows())
        self.assertIn("слот уже недоступен", self.bot.tg_send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
