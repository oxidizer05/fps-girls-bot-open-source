"""Validation and grounding for an alternative Threads poll draft."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_provider
import social_post
import threads_discussion_alt as discussion


SOURCE = {
    "title": "HiNas3 показала клип с решающим 1v1",
    "body": "HiNas3 описала, как у неё резко подскочил пульс.",
    "source_url": "https://x.com/HiNas3/status/1234567",
    "region": "unclear",
    "current_date_msk": "2026-11-20",
    "assets": {"video_available": True, "file_id": "private-file-id"},
    "media_hash": "not-for-the-model",
}
POLL = {
    "lead": "HiNas3 said her heart rate shot up in a deciding 1v1. Acting fast keeps the initiative, while a brief pause gives you a chance to reassess.",
    "question": "In a deciding 1v1, which would you choose if both were possible?",
    "options": ["Trust the first read", "Pause and reassess"],
}


class ThreadsDiscussionAlternativeTests(unittest.TestCase):
    def test_preparation_sends_known_facts_and_uses_structured_poll_output(self):
        response = SimpleNamespace(status="completed", output=[], output_text=json.dumps(POLL))
        with patch.object(ai_provider, "generate", return_value=response) as generate:
            self.assertEqual(discussion.prepare(SOURCE, "Неясен исход дуэли.", editorial_rules="FPS Girls"), POLL)
        call = generate.call_args.kwargs
        data = json.loads(call["input"])
        self.assertEqual(data["body"], SOURCE["body"])
        self.assertEqual(data["skip_reason"], "Неясен исход дуэли.")
        self.assertEqual(data["target_language"], "en")
        self.assertTrue(data["video_available"])
        self.assertNotIn(SOURCE["source_url"], call["input"])
        self.assertNotIn("private-file-id", call["input"])
        self.assertNotIn("not-for-the-model", call["input"])
        self.assertIn("Ты не смотрел видео", call["instructions"])
        self.assertEqual(call["schema"]["properties"]["options"]["maxItems"], 2)

    def test_render_preserves_question_and_adds_source_but_not_poll_options_to_text(self):
        text = discussion.render(POLL, SOURCE)
        self.assertEqual(text, f"{POLL['lead']}\n\n{POLL['question']}\n\nSource: {SOURCE['source_url']}")
        self.assertNotIn(POLL["options"][0], text)

    def test_poll_rejects_shape_duplicates_extra_questions_and_links(self):
        for patch_value in (
            {"options": ["Trust the read"]},
            {"options": ["Pause and reassess", "ＰＡＵＳＥ and reassess!"]},
            {"options": ["x" + "😀" * 7, "Pause and reassess"]},
            {"options": ["Trust\nthe read", "Pause and reassess"]},
            {"question": "Do you act? Or wait?"},
            {"question": "Just act"},
            {"lead": "Learn more at https://example.org."},
            {"lead": "{An extra token}" * 33},
            {"options": ["Довериться чутью", "Pause and reassess"]},
        ):
            with self.subTest(patch_value=patch_value), self.assertRaises(social_post.SocialPostError):
                discussion.validate({**POLL, **patch_value}, SOURCE)

    def test_language_and_pending_source_keep_full_post_in_budget(self):
        russian = {
            "lead": "Автор клипа рассказала, как подскочил пульс во время 1v1. Быстрое решение даёт инициативу, пауза — время перечитать ситуацию.",
            "question": "Что выберешь в таком 1v1, если доступны оба подхода?",
            "options": ["Довериться первому риду", "Переоценить ситуацию"],
        }
        pending = {**SOURCE, "region": "cis", "awaits_telegram_url": True, "source_url": ""}
        self.assertIn("Источник: ссылка на опубликованный пост Telegram", discussion.render(russian, pending))
        with self.assertRaises(social_post.SocialPostError):
            discussion.validate(POLL, pending)
        budget = social_post.text_budget("threads", SOURCE)
        max_lead = budget - len(POLL["question"]) - 2
        exact = discussion.render({**POLL, "lead": "a" * max_lead}, SOURCE)
        self.assertEqual(social_post.measured_text("threads", exact), 500)
        with self.assertRaises(social_post.SocialPostError):
            discussion.validate({**POLL, "lead": "a" * (max_lead + 1)}, SOURCE)


if __name__ == "__main__":
    unittest.main()
