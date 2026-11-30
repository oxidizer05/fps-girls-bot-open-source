"""Durable, provenance-aware examples across draft retention and restarts."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ["CHANNEL_ID"] = "-1007000000003"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="examples-tests-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import editorial_examples as examples
import fps_girls_bot as bot

URL = "https://x.com/astramcs/status/12345"
OWNER = bot.OWNER_CHAT_ID


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory(); self.addCleanup(self.root.cleanup)
        self.path = Path(self.root.name) / "editorial_examples.sqlite3"
        self.key = examples.select(self.path, URL)
        self.draft = {"id": 245, "editorial_example_id": self.key, "title": "astram вернётся к CS2",
                      "body": "Первый вариант", "source_url": URL, "format": "article",
                      "photo": "private-photo-reference", "cover_origin": "manual"}

    def test_selected_drafted_and_published_are_separate_signals(self):
        examples.record_draft(self.path, self.draft, "draft_created")
        self.assertEqual(examples.summary(self.path), {"selected": 1, "drafted": 1, "published": 0, "revisions": 0})
        examples.record_draft(self.path, {**self.draft, "deleted": True}, "draft_deleted")
        self.assertEqual(examples.summary(self.path)["published"], 0)
        published = {**self.draft, "body": "Финальный вариант", "published": {"chat_id": -1001, "message_ids": [501]}}
        examples.record_draft(self.path, published, "published")
        examples.record_draft(self.path, {**published, "deleted": True}, "draft_deleted")
        self.assertEqual(examples.summary(self.path)["published"], 1)
        data = examples.export(self.path)
        self.assertEqual(data["events"][1]["payload"]["body"], "Первый вариант")
        self.assertIn("Not evidence of rejection", data["interpretation"]["unpublished_or_deleted"])

    def test_normalized_url_author_and_repeated_selection_do_not_duplicate_examples(self):
        second = examples.select(self.path, "https://twitter.com/astramcs/status/12345?utm_source=test")
        self.assertEqual(second, self.key)
        data = examples.export(self.path)
        self.assertEqual(len(data["examples"]), 1)
        self.assertEqual(data["examples"][0]["author"], "astramcs")
        self.assertEqual(data["examples"][0]["platform"], "X")
        self.assertEqual(len(data["events"]), 1)

    def test_revisions_and_reverting_to_previous_wording_are_preserved(self):
        examples.record_draft(self.path, self.draft, "draft_created")
        for text in ("A", "B", "A", "A"):
            examples.record_draft(self.path, {**self.draft, "body": text}, "owner_edit")
        versions = [e["payload"]["body"] for e in examples.export(self.path)["events"] if e["kind"] == "owner_edit"]
        self.assertEqual(versions, ["A", "B", "A"])

    def test_archive_survives_reopening_and_does_not_store_service_media_urls(self):
        d = {**self.draft, "photo": "https://api.telegram.org/file/botSECRET/file.jpg"}
        examples.record_draft(self.path, d, "draft_created")
        data = examples.export(self.path)
        self.assertNotIn("SECRET", json.dumps(data))
        self.assertNotIn("private-photo-reference", json.dumps(data))
        self.assertTrue(data["events"][-1]["payload"]["media"]["has_photo"])
        self.assertEqual(examples.summary(self.path)["drafted"], 1)

    def test_source_text_and_model_instructions_are_distinct_events(self):
        examples.record_source(self.path, self.key, "Исходный пост", "source_text")
        examples.record_draft(self.path, {**self.draft, "body": "Новая версия"}, "model_rewrite",
                              instructions="Назови по нику", previous_body="Первый вариант")
        events = examples.export(self.path)["events"]
        self.assertEqual(events[1]["payload"]["text"], "Исходный пост")
        self.assertEqual(events[2]["payload"]["instructions"], "Назови по нику")
        self.assertEqual(events[2]["payload"]["previous_body"], "Первый вариант")

    def test_publication_edit_can_be_found_without_a_retained_draft(self):
        d = {**self.draft, "published": {"chat_id": -1001, "message_ids": [501]}}
        examples.record_draft(self.path, d, "published")
        self.assertTrue(examples.record_publication_edit(self.path, -1001, 501, "Исправленный опубликованный текст"))
        self.assertFalse(examples.record_publication_edit(self.path, -1002, 501, "Другой чат"))
        self.assertFalse(examples.record_publication_edit(self.path, -1001, 501, ""))
        self.assertEqual(examples.export(self.path)["events"][-1]["kind"], "published_edit")

    def test_unsafe_links_are_not_saved_and_source_text_redacts_credentials(self):
        for url in ("https://u:password@example.com/a", "https://api.telegram.org/file/botSECRET/a", "https://example.com/a?access_token=SECRET"):
            with self.assertRaises(ValueError): examples.select(self.path, url)
        examples.record_source(self.path, self.key, "Текст https://example.com/a?access_token=SECRET", "source_text")
        self.assertNotIn("SECRET", json.dumps(examples.export(self.path)))

    def test_concurrent_writes_and_exports_keep_all_examples(self):
        def worker(n):
            key = examples.select(self.path, f"https://x.com/team/status/{n}")
            examples.record_source(self.path, key, f"Пост {n}", "source_text")
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(worker, range(15)))
        data = examples.export(self.path)
        self.assertEqual(len(data["examples"]), 16)
        keys = {x["id"] for x in data["examples"]}
        self.assertTrue(all(e["example_id"] in keys for e in data["events"]))


class BotIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory(); self.addCleanup(self.root.cleanup)
        for name, file in [("DRAFTS_PATH", "drafts.json"), ("SETTINGS_PATH", "settings.json"),
                           ("CROSSMAP_PATH", "crossmap.json"), ("NEWS_HISTORY_PATH", "history.json"),
                           ("SEEN_PATH", "seen.json"), ("EDITORIAL_EXAMPLES_PATH", "examples.sqlite3")]:
            p = patch.object(bot, name, str(Path(self.root.name) / file)); p.start(); self.addCleanup(p.stop)
        self.path = bot.EDITORIAL_EXAMPLES_PATH
        self.messages = []
        patches = [patch.object(bot, "tg_send", side_effect=lambda chat, text, **kw: self.messages.append((chat, text)) or [1]),
                   patch.object(bot, "tg_api", return_value={"ok": True, "result": {"message_id": 700}}),
                   patch.object(bot, "_run_crosspost"), patch.object(bot, "_update_stats"),
                   patch.object(bot, "_seen_cache", [None]), patch.object(bot, "_examples_warning_shown", False),
                   patch.object(bot, "tg_file_url", return_value="https://example.com/photo.jpg"),
                   patch.object(bot, "channel_post_url", return_value="https://t.me/fpsgirlschannel/700"),
                   patch.object(bot, "ask_claude", return_value=json.dumps({
                       "title": "Новость", "body": "Первый вариант",
                       "source_url": "https://model.example/wrong",
                   }))]
        for p in patches:p.start(); self.addCleanup(p.stop)
        self.context = patch.dict(os.environ, {"FAL_KEY": "", "DRAFT_CHAT_ID": ""}); self.context.start(); self.addCleanup(self.context.stop)
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": None, "draft_format": "rich"})

    def create(self):
        bot._article_from_text(OWNER, URL, "Текст выбранного поста", {"image": "saved-photo"})
        return bot.load_drafts()[-1]

    def test_link_flow_captures_raw_source_first_draft_manual_edit_and_actual_publication(self):
        d = self.create()
        self.assertTrue(d["editorial_example_id"])
        self.assertEqual(d["source_url"], URL)
        bot.handle_draft_edit({"message_id": 700, "chat": {"id": OWNER}, "text": "Новость\nРучная правка"})
        self.assertEqual(examples.summary(self.path)["published"], 0)
        bot.publish_draft(d["id"], OWNER)
        data = examples.export(self.path)
        kinds = [e["kind"] for e in data["events"]]
        for kind in ("link_selected", "source_read", "draft_created", "owner_edit", "published"):
            self.assertIn(kind, kinds)
        self.assertEqual(next(e for e in data["events"] if e["kind"] == "draft_created")["payload"]["body"], "Первый вариант")
        self.assertEqual(next(e for e in data["events"] if e["kind"] == "published")["payload"]["body"], "Ручная правка")
        self.assertIn(URL, next(e for e in data["events"] if e["kind"] == "published")["payload"]["text_representation"])
        self.assertEqual(examples.summary(self.path)["published"], 1)

    def test_archive_outlives_last_fifty_drafts_without_including_auto_news(self):
        d = self.create()
        bot.publish_draft(d["id"], OWNER)
        for n in range(55):bot.add_draft(f"Авто {n}", "Автоматическая новость", format="article", source_url=f"https://auto.example/{n}")
        self.assertIsNone(bot.get_draft(d["id"]))
        self.assertEqual(examples.summary(self.path)["selected"], 1)
        self.assertEqual(examples.summary(self.path)["published"], 1)
        self.assertTrue(examples.record_publication_edit(self.path, bot.CHANNEL_ID, 700, "Поздняя правка"))

    def test_failed_publication_and_deleted_draft_are_not_approval_or_rejection(self):
        d = self.create()
        with patch.object(bot, "send_rich_article", return_value=(None, "fail")):
            bot.publish_draft(d["id"], OWNER)
        bot.update_draft(d["id"], deleted=True)
        self.assertEqual(examples.summary(self.path)["published"], 0)
        self.assertIn("draft_deleted", [e["kind"] for e in examples.export(self.path)["events"]])

    def test_rewrite_keeps_instructions_and_versions(self):
        d = self.create()
        with patch.object(bot, "ask_claude", return_value="Текст после правки"):
            bot.rewrite_draft(d["id"], "Пиши короче", OWNER)
        event = next(e for e in examples.export(self.path)["events"] if e["kind"] == "model_rewrite")
        self.assertEqual(event["payload"]["instructions"], "Пиши короче")
        self.assertEqual(event["payload"]["previous_body"], "Первый вариант")
        self.assertEqual(event["payload"]["body"], "Текст после правки")

    def test_export_is_private_and_failed_delivery_does_not_delete_archive(self):
        self.create()
        with patch.object(bot, "tg_api_multipart", return_value={"ok": False}) as send:
            bot.handle_examples_command("export", -1); send.assert_not_called()
            bot.handle_examples_command("export", OWNER)
            self.assertEqual(send.call_args.args[1]["chat_id"], str(OWNER))
            self.assertIn("examples", json.loads(send.call_args.args[2]["document"][1]))
        self.assertEqual(examples.summary(self.path)["selected"], 1)

    def test_no_owner_provenance_means_no_example(self):
        self.assertIsNone(bot.capture_editorial_link(URL, -1))
        bot.add_draft("Авто", "Текст", format="article", source_url=URL)
        self.assertFalse(Path(self.path).exists())

    def test_empty_model_result_keeps_source_text_for_editing(self):
        with patch.object(bot, "ask_claude", return_value="[]"):
            bot._article_from_text(OWNER, URL, "Выбранный пост")
        self.assertEqual(bot.load_drafts()[-1]["body"], "Выбранный пост")
        self.assertEqual(examples.summary(self.path), {"selected": 1, "drafted": 1, "published": 0, "revisions": 0})

    def test_selected_x_clip_reaches_draft_channel_when_model_fails(self):
        link = "https://x.com/HiNas33/status/2123425718793347354?a=4taV1LDeqJfpGKvOdqk&s=19"
        caption = "ACEか負けかの1v1は心拍数爆上がり！！"
        video = "https://video.twimg.com/clip.mp4"
        target = -1001234
        bot._save_json(bot.SETTINGS_PATH, {"draft_chat": target, "draft_format": "rich"})
        bot.remember_story("Видео из X", "", link)
        x_response = {"text": caption, "media": {"videos": [{"duration": 10, "url": video}]}}
        with patch.object(bot.requests, "get") as get, \
             patch.object(bot, "ask_claude", side_effect=bot.ai_provider.ModelOutputError("empty")) as generate, \
             patch.object(bot, "ask_claude_articles") as auto_select, \
             patch.object(bot, "semantic_story_duplicate") as classify:
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"tweet": x_response}
            bot.process_message(bot.OWNER_CHAT_ID, link)
        self.assertIn(caption, generate.call_args.kwargs["extra_context"])
        auto_select.assert_not_called()
        classify.assert_not_called()
        draft = bot.load_drafts()[-1]
        self.assertEqual((draft["source_url"], draft["video"], draft["body"], draft["control_chat"]),
                         (link, video, "", target))
        preview = next(call for call in bot.tg_api.call_args_list if call.args == ("sendRichMessage",))
        self.assertIn(video, json.dumps(preview.kwargs["rich_message"]))
        self.assertIn(link, json.dumps(preview.kwargs["rich_message"]))
        self.assertTrue(any(f"Черновик #{draft['id']}" in text for _, text in self.messages))

    def test_storage_failure_warns_owner_without_discarding_news(self):
        with patch.object(examples, "select", side_effect=OSError("disk unavailable")):
            d = self.create()
        self.assertEqual(d["body"], "Первый вариант")
        self.assertTrue(any("Не удалось сохранить пример" in text for _, text in self.messages))


if __name__ == "__main__":
    unittest.main()
