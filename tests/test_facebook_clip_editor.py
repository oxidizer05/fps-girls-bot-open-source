"""The clip editor grounds facts in sampled frames and drafts from selected facts."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_provider
import facebook_clip_editor as editor
import social_post


SOURCE = {
    "title": "HiNas3 показала решающий 1v1",
    "body": "Текст исходного поста с подробностями.",
    "source_url": "https://x.com/HiNas33/status/123",
    "region": "unclear",
    "assets": {"video_available": True, "file_id": "private-video-id"},
}
FRAMES = [{"time_seconds": second, "image_url": "data:image/jpeg;base64,/9j/2Q=="}
          for second in (12, 33, 68)]
PLANT = {"time_seconds": 33, "text": "У игрока 42 HP, бомба установлена."}
ROUND = {"time_seconds": 68, "text": "На экране баннер победы в раунде."}


def response(value):
    return SimpleNamespace(status="completed", output=[], output_text=json.dumps(value))


class FacebookClipEditorTests(unittest.TestCase):
    def test_vision_receives_labeled_images_and_only_public_source_context(self):
        with patch.object(ai_provider, "generate", return_value=response({"facts": [ROUND, PLANT, PLANT]})) as generate:
            self.assertEqual(editor.observe(SOURCE, FRAMES), [PLANT, ROUND])
        call = generate.call_args.kwargs
        self.assertEqual(call["model"], ai_provider.VISION_MODEL)
        blocks = call["input"][0]["content"]
        self.assertEqual(json.loads(blocks[0]["text"]), {"title": SOURCE["title"], "body": SOURCE["body"]})
        self.assertEqual([json.loads(block["text"])["time_seconds"] for block in blocks[1::2]], [12, 33, 68])
        self.assertEqual([block["image_url"] for block in blocks[2::2]], [frame["image_url"] for frame in FRAMES])
        allowed_times = call["schema"]["properties"]["facts"]["items"]["properties"]["time_seconds"]["enum"]
        self.assertEqual(allowed_times, [12, 33, 68])

    def test_rejects_empty_facts_and_invalid_evidence(self):
        for facts in ([], [{**PLANT, "time_seconds": 34}], [{**PLANT, "time_seconds": True}],
                      [{**PLANT, "text": "Кадр https://example.org"}], [{**PLANT, "text": "Unconfirmed"}],
                      [{**PLANT, "text": "Введите\nновую строку"}], [PLANT] * 7):
            with self.subTest(facts=facts), patch.object(ai_provider, "generate", return_value=response({"facts": facts})):
                with self.assertRaises(social_post.SocialPostError):
                    editor.observe(SOURCE, FRAMES)

    def test_draft_only_receives_selected_observations(self):
        post = {"decision": "adapt", "format": "text", "reason": "Практический вопрос по ситуации.",
                "text": "42 HP with the bomb down. Would you hold the angle or play off sound?"}
        with patch.object(ai_provider, "generate", return_value=response(post)) as generate:
            self.assertEqual(editor.prepare_post(SOURCE, [PLANT]), post)
        call = generate.call_args.kwargs
        self.assertEqual(call["model"], ai_provider.DIGEST_MODEL)
        inputs = json.loads(call["input"])
        self.assertEqual(inputs["selected_observations"], [PLANT])
        self.assertNotIn(SOURCE["body"], call["input"])
        self.assertNotIn(ROUND["text"], call["input"])
        self.assertIn(SOURCE["source_url"], social_post.publishable_text(post, "facebook", SOURCE))

    def test_unconfirmed_or_invalid_post_never_reaches_ready_state(self):
        with patch.object(ai_provider, "generate") as generate:
            with self.assertRaises(social_post.SocialPostError):
                editor.prepare_post(SOURCE, [])
            generate.assert_not_called()
        post = {"decision": "adapt", "format": "text", "reason": "Контекст"}
        for text in ("Текст на русском.", "42 HP with the bomb down.", "Hold the angle? Or play off sound?"):
            with self.subTest(text=text), patch.object(ai_provider, "generate", return_value=response({**post, "text": text})):
                with self.assertRaises(social_post.SocialPostError):
                    editor.prepare_post(SOURCE, [PLANT])


if __name__ == "__main__":
    unittest.main()
