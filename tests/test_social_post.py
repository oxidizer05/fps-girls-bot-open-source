"""Platform draft preparation: authorization, freshness, limits and delivery."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="social_posts_")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_provider
import fps_girls_bot as bot
import social_post as social

URL = "https://x.com/OfficialCup/status/12345"
IG = {"decision": "adapt", "reason": "Условия участия удобно сохранить в карточках.",
      "format": "carousel", "caption": "Tournament registration is open. Details are on the cards.",
      "slides": [{"headline": "Registration", "text": "Apply by November 5."},
                 {"headline": "Eligibility", "text": "Women CS2 teams."},
                 {"headline": "Match dates", "text": "November 7 and 8."}],
      "video_script": "", "asset_notes": "Подготовить карточки в стиле FPS Girls. Проверить исходники."}
TH = {"decision": "adapt", "reason": "Короткая практическая новость с прямым действием.",
      "format": "text", "text": "CS2 tournament registration is open until November 5. Matches are on November 7 and 8."}


def draft():
    return {"id": 240, "title": "Регистрация на турнир CS2", "body": "Женские команды. Регистрация до 5 ноября 2026, матчи 7–8 ноября.",
            "format": "article", "source_url": URL, "photo": "photo-file-id",
            "published": {"chat_id": bot.CHANNEL_ID, "message_ids": [5001]}}


class ValidationTests(unittest.TestCase):
    def setUp(self):
        with patch.object(bot, "find_cross_entry", return_value=(None, None)):
            self.source = bot._single_social_source(draft())

    def test_caption_and_threads_budget_include_source_and_emoji(self):
        self.assertEqual(social.validate(IG, "instagram", self.source), IG)
        self.assertEqual(social.validate(TH, "threads", self.source), TH)
        text = social.publishable_text(TH, "threads", self.source)
        self.assertTrue(text.endswith("Source: " + URL))
        self.assertLessEqual(social.units(text), 500)
        for platform, prepared, field in [("threads", TH, "text"), ("instagram", IG, "caption")]:
            budget = social.text_budget(platform, self.source)
            with self.assertRaises(social.SocialPostError):
                social.validate({**prepared, field: "x" * (budget + 1)}, platform, self.source)
            with self.assertRaises(social.SocialPostError):
                social.validate({**prepared, field: "😀" * (budget // 2 + 1)}, platform, self.source)

    def test_links_and_markup_are_not_accepted_from_model(self):
        for text in ("https://evil.example/a", "[ссылка](bad)", "```текст```", "<a>текст</a>"):
            with self.assertRaises(social.SocialPostError):
                social.validate({**TH, "text": text}, "threads", self.source)
        with self.assertRaises(social.SocialPostError):
            social.validate({**IG, "asset_notes": "Скачать https://evil.example/photo"}, "instagram", self.source)

    def test_format_consistency(self):
        for change in ({"format": "image"}, {"slides": []}, {"video_script": "Сценарий"}, {"format": "skip"}):
            with self.assertRaises(social.SocialPostError):
                social.validate({**IG, **change}, "instagram", self.source)
        reels = {**IG, "format": "reels", "slides": [], "video_script": "Frame 1: eligibility. Frame 2: dates."}
        self.assertEqual(social.validate(reels, "instagram", self.source), reels)
        self.assertIn("Сценарий Reels", social.visual_plan(reels))
        with self.assertRaises(social.SocialPostError):
            social.validate({**TH, "format": "carousel"}, "threads", self.source)

    def test_skip_has_no_publishable_content(self):
        skip = {"decision": "skip", "reason": "Регистрация уже закрыта.", "format": "skip", "text": ""}
        self.assertEqual(social.publishable_text(skip, "threads", self.source), "")
        with self.assertRaises(social.SocialPostError):
            social.validate({**skip, "text": "Регистрируйтесь сейчас"}, "threads", self.source)

    def test_strict_shape_and_card_text(self):
        for invalid in ([], {**TH, "extra": 1}, {**TH, "reason": ""}, {**TH, "text": None}):
            with self.assertRaises(social.SocialPostError):
                social.validate(invalid, "threads", self.source)
        for slide in ({"headline": "Одна\nдве", "text": "Факты"}, {"headline": "", "text": "Факты"}, {"headline": "Факты", "text": ""}):
            with self.assertRaises(social.SocialPostError):
                social.validate({**IG, "format": "image", "slides": [slide]}, "instagram", self.source)

    def test_model_schema_uses_current_date_assets_and_editorial_rules(self):
        response = NS(status="completed", output=[], output_text=json.dumps(TH, ensure_ascii=False))
        with patch.object(ai_provider, "generate", return_value=response) as generate:
            self.assertEqual(social.prepare(self.source, "threads", editorial_rules="Редакционные правила"), TH)
        call = generate.call_args.kwargs
        self.assertEqual(call["schema"], social.schema("threads"))
        payload = json.loads(call["input"])
        self.assertEqual(payload["current_date_msk"], self.source["current_date_msk"])
        self.assertTrue(payload["assets"]["photo_available"])
        self.assertIn("Редакционные правила", call["instructions"])
        self.assertNotIn("photo-file-id", call["input"])
        self.assertNotIn("media_hash", payload)


class BotTests(unittest.TestCase):
    def setUp(self):
        self.d = draft()
        self.sent = []
        self.files = []
        self.patches = [
            patch.object(bot, "get_draft", side_effect=lambda did: copy.deepcopy(self.d)),
            patch.object(bot, "load_drafts", side_effect=lambda: [copy.deepcopy(self.d)]),
            patch.object(bot, "find_cross_entry", return_value=(None, None)),
            patch.object(bot, "_save_json", side_effect=self.save),
            patch.object(bot, "tg_send", side_effect=self.send),
            patch.object(bot, "tg_api_multipart", side_effect=self.file),
            patch.object(bot, "tg_api", return_value={"ok": True}),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def save(self, path, data):
        self.d = copy.deepcopy(data[0])

    def send(self, chat, text, **kwargs):
        self.sent.append((chat, text, kwargs))
        return [1]

    def file(self, method, data, files):
        self.files.append((method, data, files))
        return {"ok": True}

    def test_offer_has_five_buttons_without_generation(self):
        with patch.object(bot, "tg_api", return_value={"ok": True}) as api, patch.object(social, "prepare") as prepare:
            self.assertTrue(bot.offer_reddit_post(240))
            rows = api.call_args.kwargs["reply_markup"]["inline_keyboard"]
            self.assertEqual([r[0]["callback_data"] for r in rows], ["rp:240", "sp:instagram:240", "sp:threads:240", "sp:facebook:240", "sp:x:240"])
            self.assertEqual(api.call_args.kwargs["chat_id"], bot.OWNER_CHAT_ID)
            prepare.assert_not_called()
            self.d.pop("published")
            api.reset_mock()
            self.assertFalse(bot.offer_reddit_post(240))
            api.assert_not_called()

    def test_published_control_keeps_reddit_and_both_new_buttons(self):
        with patch.object(bot, "_set_control_markup") as set_markup:
            bot._set_sync_control(self.d, "5001")
        actions = [button['callback_data'] for row in set_markup.call_args.args[1]['inline_keyboard'] for button in row]
        for action in ('rp:240', 'sp:instagram:240', 'sp:threads:240', 'sync:5001'):
            self.assertIn(action, actions)

    def test_crosspost_failure_still_offers_but_recross_does_not_repeat_offer(self):
        with patch.object(bot.crosspost, "crosspost", side_effect=RuntimeError("failed")), \
             patch.object(bot, "update_draft"), patch.object(bot, "offer_reddit_post") as offer:
            bot._crosspost_with_adaptations(240, "Text", [], "", bot.OWNER_CHAT_ID)
            offer.assert_called_once_with(240)
            offer.reset_mock()
            bot._crosspost_and_report(240, "Text", [], "", bot.OWNER_CHAT_ID)
            offer.assert_not_called()

    def test_callback_owner_only_and_always_private(self):
        with patch.object(bot, "tg_api"), patch.object(bot, "prepare_social_post") as prepare:
            for platform in ("instagram", "threads"):
                bot.handle_callback({"from": {"id": bot.OWNER_CHAT_ID}, "data": f"sp:{platform}:240", "message": {"chat": {"id": -777}}})
                prepare.assert_called_with(240, platform, bot.OWNER_CHAT_ID)
            prepare.reset_mock()
            for owner, data in [(-1, "sp:threads:240"), (bot.OWNER_CHAT_ID, "sp:invalid:240"), (bot.OWNER_CHAT_ID, "sp:threads:no")]:
                bot.handle_callback({"from": {"id": owner}, "data": data})
            prepare.assert_not_called()

    def test_cache_reused_and_platforms_do_not_overwrite_each_other(self):
        original = copy.deepcopy(self.d)
        with patch.object(social, "prepare", side_effect=lambda source, platform, **kwargs: copy.deepcopy(IG if platform == "instagram" else TH)) as prepare:
            bot.prepare_social_post(240, "instagram", bot.OWNER_CHAT_ID)
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            bot.prepare_social_post(240, "instagram", bot.OWNER_CHAT_ID)
        self.assertEqual(prepare.call_count, 2)
        self.assertEqual(set(self.d["social_posts"]), {"instagram", "threads"})
        for key, value in original.items():
            self.assertEqual(self.d[key], value)
        self.assertEqual(len(self.files), 3)
        self.assertTrue(all(chat == bot.OWNER_CHAT_ID for chat, _, _ in self.sent))
        package = self.files[0][2]["document"]
        self.assertEqual(package[0], "fpsgirls_instagram_240_en.txt")
        self.assertIn("изображения и видео ещё нужно подготовить", package[1].decode())
        self.assertIn(URL, self.files[1][2]["document"][1].decode())

    def test_edit_or_media_change_invalidates_cached_adaptation(self):
        with patch.object(social, "prepare", return_value=TH) as prepare:
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            self.d["body"] += " Условия уточнены."
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            self.d["photo"] = "new-photo-id"
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
        self.assertEqual(prepare.call_count, 3)

    def test_stale_result_not_saved_or_delivered(self):
        def prepare(*args, **kwargs):
            self.d["body"] = "Новое содержание"
            return TH
        with patch.object(social, "prepare", side_effect=prepare):
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
        self.assertFalse(self.files)
        self.assertNotIn("social_posts", self.d)
        self.assertIn("изменилась", self.sent[-1][1])

    def test_skip_is_cached_but_does_not_send_package(self):
        skipped = {"decision": "skip", "reason": "Срок регистрации прошёл.", "format": "skip", "text": ""}
        with patch.object(social, "prepare", return_value=skipped) as prepare:
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
        self.assertEqual(prepare.call_count, 1)
        self.assertFalse(self.files)
        self.assertIn("Срок регистрации прошёл", self.sent[-1][1])

    def test_delivery_failure_does_not_claim_complete_and_keeps_cache(self):
        with patch.object(social, "prepare", return_value=TH), patch.object(bot, "tg_api_multipart", return_value={"ok": False}):
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
        self.assertIn("Не удалось отправить файл", self.sent[-1][1])
        self.assertFalse(any("Адаптация подготовлена" in text for _, text, _ in self.sent))
        self.assertIn("threads", self.d["social_posts"])

    def test_unpublished_and_non_owner_do_not_generate(self):
        with patch.object(social, "prepare") as prepare:
            bot.prepare_social_post(240, "threads", -1)
            self.d.pop("published")
            bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            prepare.assert_not_called()
        self.assertFalse(self.files)

    def test_busy_lock_and_command_for_existing_news(self):
        with patch.object(social, "prepare") as prepare:
            bot._social_post_lock.acquire()
            try:
                bot.prepare_social_post(240, "threads", bot.OWNER_CHAT_ID)
            finally:
                bot._social_post_lock.release()
            prepare.assert_not_called()
        with patch.object(bot, "prepare_social_post") as prepare:
            bot.handle_social_post_command("", "threads", bot.OWNER_CHAT_ID)
            prepare.assert_called_once_with(240, "threads", bot.OWNER_CHAT_ID)


if __name__ == "__main__":
    unittest.main()
