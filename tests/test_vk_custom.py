"""Custom VK dates, explicit confirmation and private routing without live sends."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("OPENAI_API_KEY", "test")
import fps_girls_bot as runtime
import selected_publish
import social_controls
import vk_custom as custom
import vk_plan as plan
from test_vk_plan import FakeBot


class CustomTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bot = FakeBot(self.temp.name)
        self.bot.parse_schedule_time = runtime.parse_schedule_time
        self.now = datetime(2026, 11, 16, 12, tzinfo=plan.MSK)
        media = patch.object(selected_publish, "media", side_effect=lambda b, d, p: [d["photo"]] if d.get("photo") else [])
        media.start()
        self.addCleanup(media.stop)

    def begin(self, did=1, mode="image"):
        arg = self.bot.add(did).rsplit(":", 1)[0] + ":" + mode
        custom.callback(self.bot, "vkcustom", arg, self.now)
        with plan.database(self.bot) as db:
            return dict(db.execute("SELECT * FROM custom_input").fetchone())

    def rows(self):
        with plan.database(self.bot) as db:
            return [dict(r) for r in db.execute("SELECT * FROM queue")]

    def confirm(self, token, when):
        custom.callback(self.bot, "vkconfirm", token + ":" + str(int(when.timestamp())), self.now)

    def test_day_time_buttons_require_final_confirmation_and_only_then_queue(self):
        row = self.begin()
        token = row["token"]
        custom.callback(self.bot, "vkday", token + ":20261117", self.now)
        due = (self.now + timedelta(days=1)).replace(hour=15)
        custom.callback(self.bot, "vktime", f"{token}:{int(due.timestamp())}", self.now)
        self.assertFalse(self.rows())
        message = self.bot.tg_api.call_args.kwargs
        self.assertIn("17.11.2026 в 15:00", message["text"])
        self.assertTrue(all(len(button["callback_data"].encode()) <= 64
                            for buttons in message["reply_markup"]["inline_keyboard"] for button in buttons))
        self.confirm(token, due)
        self.assertEqual(datetime.fromisoformat(self.rows()[0]["due"]), due)
        self.bot.crosspost.send_to_vk.assert_not_called()
        self.confirm(token, due)
        self.assertEqual(len(self.rows()), 1)

    def test_typed_date_time_outside_default_week_is_allowed_with_confirmation(self):
        row = self.begin(mode="text")
        custom.input_message(self.bot, 7, "29.11.2026 19:45", self.now)
        self.assertFalse(self.rows())
        due = datetime(2026, 11, 29, 19, 45, tzinfo=plan.MSK)
        self.confirm(row["token"], due)
        self.assertEqual(datetime.fromisoformat(self.rows()[0]["due"]), due)
        self.assertIn('"images": []', self.rows()[0]["snapshot"])

    def test_typed_time_uses_selected_day_and_survives_restart(self):
        row = self.begin()
        custom.callback(self.bot, "vkday", row["token"] + ":20261118", self.now)
        replacement = FakeBot(self.temp.name)
        replacement.records = self.bot.records
        replacement.parse_schedule_time = runtime.parse_schedule_time
        self.assertTrue(custom.input_message(replacement, 7, "В 19:45", self.now))
        self.assertIn("18.11.2026 в 19:45", replacement.tg_api.call_args.kwargs["text"])

    def test_past_invalid_and_zero_delay_do_not_queue(self):
        self.begin()
        for text in ("31.02.2027 15:00", "сегодня 09:00", "через 0 минут", "непонятно"):
            self.assertTrue(custom.input_message(self.bot, 7, text, self.now))
            self.assertFalse(self.rows())

    def test_date_changed_old_confirmation_and_old_day_time_are_rejected(self):
        token = self.begin()["token"]
        first, second = self.now + timedelta(days=1), self.now + timedelta(days=2)
        custom.input_message(self.bot, 7, "завтра 12:00", self.now)
        custom.input_message(self.bot, 7, "послезавтра 12:00", self.now)
        self.confirm(token, first)
        self.assertFalse(self.rows())
        custom.callback(self.bot, "vkday", token + ":20261119", self.now)
        custom.callback(self.bot, "vktime", f"{token}:{int(second.timestamp())}", self.now)
        self.assertIn("день изменился", self.bot.tg_send.call_args.args[1])
        self.assertFalse(self.rows())

    def test_new_session_cancel_and_slash_command_invalidate_previous_buttons(self):
        first = self.begin()["token"]
        second = self.begin(2)["token"]
        custom.callback(self.bot, "vkcancel", first, self.now)
        with plan.database(self.bot) as db:
            self.assertEqual(db.execute("SELECT token FROM custom_input").fetchone()[0], second)
        self.assertFalse(custom.input_message(self.bot, 7, "/cancel", self.now))
        self.confirm(second, self.now + timedelta(days=1))
        self.assertFalse(self.rows())
        self.assertFalse(custom.input_message(self.bot, 7, "обычная новость", self.now))

    def test_text_or_visual_changed_before_confirmation_stops_queue(self):
        row = self.begin()
        custom.input_message(self.bot, 7, "завтра 12:00", self.now)
        self.bot.records[1]["photo"] = "NEW_PHOTO"
        self.confirm(row["token"], self.now + timedelta(days=1))
        self.assertFalse(self.rows())
        self.assertIn("изменился", self.bot.tg_send.call_args.args[1])

    def test_pause_and_collision_rechecked_at_confirmation(self):
        row = self.begin()
        custom.input_message(self.bot, 7, "завтра 12:00", self.now)
        plan.command(self.bot, "off", 7)
        self.confirm(row["token"], self.now + timedelta(days=1))
        self.assertFalse(self.rows())
        plan.command(self.bot, "on", 7)
        due = (self.now + timedelta(days=1)).isoformat()
        with plan.database(self.bot) as db:
            db.execute("INSERT INTO queue VALUES (9,?,'{}','queued','')", (due,))
        self.confirm(row["token"], self.now + timedelta(days=1))
        self.assertEqual([r["did"] for r in self.rows()], [9])

    def test_custom_slot_blocks_default_slot_and_default_configuration_unchanged(self):
        row = self.begin()
        due = self.now.replace(hour=18)
        custom.input_message(self.bot, 7, "сегодня 18:00", self.now)
        self.confirm(row["token"], due)
        with plan.database(self.bot) as db:
            self.assertEqual(plan.config(db), (True, "18:00", [0, 2, 4]))
            self.assertEqual(plan.next_slot(db, self.now), due + timedelta(days=2))

    def test_owner_only_routing_and_commands_do_not_turn_into_date_input(self):
        self.begin()
        self.assertFalse(custom.input_message(self.bot, -1, "завтра 18:00", self.now))
        with patch.object(runtime, "DATA_DIR", self.temp.name), patch.object(runtime, "tg_api"), \
             patch.object(custom, "callback") as callback:
            runtime.handle_callback({"from": {"id": -1}, "data": "vkcustom:1:aaaaaaaaaaaaaaaa:image"})
            callback.assert_not_called()
            runtime.handle_callback({"from": {"id": runtime.OWNER_CHAT_ID}, "data": "vkcustom:1:aaaaaaaaaaaaaaaa:image"})
            callback.assert_called_once()
        with patch.object(runtime, "DATA_DIR", self.temp.name), patch.object(custom, "cancel") as cancel, \
             patch.object(runtime, "tg_api"), patch.object(runtime, "get_draft", return_value={}):
            runtime.handle_callback({"from": {"id": runtime.OWNER_CHAT_ID}, "data": "noop"})
            cancel.assert_not_called()

    def test_custom_button_available_even_when_default_slots_are_full(self):
        self.bot.add(1)
        with patch.object(plan, "next_slot", side_effect=plan.SocialAPIError("Все слоты заняты")):
            social_controls.offer_publish(self.bot, 1, "vk", "a" * 64)
        buttons = [b for r in self.bot.tg_api.call_args.kwargs["reply_markup"]["inline_keyboard"] for b in r]
        self.assertEqual(sum(b["callback_data"].startswith("vkcustom:") for b in buttons), 2)
        self.assertFalse(any(b["callback_data"].startswith("vkqueue:") for b in buttons))

    def test_typed_time_routes_to_vk_confirmation_instead_of_new_ai_article(self):
        self.begin()
        with patch.object(runtime, "OWNER_CHAT_ID", 7), patch.object(runtime, "DATA_DIR", self.temp.name), \
             patch.object(runtime, "get_draft", side_effect=self.bot.get_draft), \
             patch.object(runtime, "_single_social_source", side_effect=self.bot._single_social_source), \
             patch.object(runtime, "tg_api", return_value={"ok": True}) as send, \
             patch.object(runtime, "tg_send"), patch.object(custom, "datetime") as clock, \
             patch.object(runtime.ai_provider, "generate") as generate:
            clock.now.return_value = self.now
            runtime.process_message(7, "завтра 19:45")
            self.assertIn("17.11.2026 в 19:45", send.call_args.kwargs["text"])
            generate.assert_not_called()
            self.assertFalse(self.rows())


if __name__ == "__main__":
    unittest.main()
