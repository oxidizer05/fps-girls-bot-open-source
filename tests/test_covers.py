"""Fallback source/photo and durable fal queue regression checks; no network."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
import requests
import covers
import fps_girls_bot as bot

ITEM = {"title": "CCT Contenders Europe 11: регистрация до 5 ноября", "body": "CS2 online qualifier",
        "source_url": "https://cctour.gg/cct-2026-contenders-europe-11/"}
STATUS = "https://queue.fal.run/bytedance/seedream/requests/test/status"
RESULT = "https://queue.fal.run/bytedance/seedream/requests/test"
IMAGE = "https://v3.fal.media/files/test/picture.png"


class Response:
    def __init__(self, data=None, status=200, content=None):
        self.data, self.status_code, self.content = data, status, content
        self.headers = {"content-type": "image/png"} if content else {}
    def json(self): return self.data
    def iter_content(self, size): yield self.content
    def close(self): pass


class HTTP:
    def __init__(self):
        self.posts, self.gets = [], []
        self.queued = False
        self.post_error = False
        self.rejected = False
        self.bad_url = False
        self.nsfw = False
        image = Image.new("RGB", (128, 96), "gray")
        data = io.BytesIO(); image.save(data, "PNG")
        self.image = data.getvalue()
    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if self.post_error: raise requests.Timeout("PRIVATE_SECRET_IN_ERROR")
        if self.rejected: return Response({}, 401)
        return Response({"request_id": "test", "status_url": STATUS, "response_url": RESULT})
    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        if url == STATUS: return Response({"status": "IN_QUEUE" if self.queued else "COMPLETED"})
        if url == RESULT:
            return Response({"has_nsfw_concepts": [self.nsfw],
                "images": [{"url": "https://untrusted.example/image.png" if self.bad_url else IMAGE}]})
        if url == IMAGE: return Response(content=self.image)
        raise AssertionError("Unexpected request")


class CoversTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.env = patch.dict(os.environ, {"FAL_KEY": "fake-not-a-real-key"})
        self.env.start(); self.addCleanup(self.env.stop)
        self.http = HTTP()

    def generate(self, **kwargs):
        return covers.generate_cover(dict(ITEM), self.directory.name, http=self.http, **kwargs)

    def test_real_brand_renderer_and_cache(self):
        spec = covers.cover_spec(ITEM)
        self.assertEqual(spec["headline"], ["CCT Contenders", "Europe 11"])
        self.assertEqual(spec["subline"], "регистрация до 5 ноября")
        result = self.generate()
        image = Image.open(io.BytesIO(result))
        self.assertEqual(image.size, (1280, 720))
        self.assertEqual(image.format, "JPEG")
        self.assertGreater(len(result), 10000)
        self.assertEqual(result, self.generate())
        self.assertEqual(len(self.http.posts), 1)
        payload = self.http.posts[0][1]["json"]
        self.assertEqual(self.http.posts[0][0], "https://queue.fal.run/" + covers.SEEDREAM_ENDPOINT)
        self.assertEqual(payload["num_images"], 1)
        self.assertEqual(payload["image_size"], {"width": 1024, "height": 1024})
        self.assertEqual(payload["enhance_prompt_mode"], "standard")
        self.assertNotIn("num_inference_steps", payload)
        self.assertNotIn("seed", payload)
        self.assertTrue(payload["enable_safety_checker"])
        self.assertIn("CS2", payload["prompt"])
        self.assertNotIn("Authorization", self.http.gets[-1][1])
        self.assertNotIn("headers", self.http.gets[-1][1])
        self.assertFalse(self.http.gets[-1][1]["allow_redirects"])

    def test_model_switch_has_own_cache_and_correct_parameters(self):
        self.generate()
        with patch.object(covers, "ENDPOINT", covers.FLUX_PRO_ENDPOINT):
            self.generate()
            payload = self.http.posts[-1][1]["json"]
            self.assertNotIn("num_images", payload)
            self.assertNotIn("enhance_prompt_mode", payload)
            self.assertNotIn("num_inference_steps", payload)
            self.assertEqual(len(self.http.posts), 2)
        self.generate()
        self.assertEqual(len(self.http.posts), 2)
        with patch.object(covers, "ENDPOINT", "unverified/provider"):
            with self.assertRaises(covers.CoverError): self.generate()
        self.assertEqual(len(self.http.posts), 2)

    def test_english_cover_reuses_visual_without_paid_generation(self):
        self.generate()
        calls = (len(self.http.posts), len(self.http.gets))
        english = {**ITEM, "title": "CCT Contenders Europe 11: Register by November 5", "body": "CS2 online qualifier"}
        with patch.object(covers, "render", wraps=covers.render) as render:
            original = {**ITEM, "cover_origin": "generated_fal", "photo": "RU_FILE",
                        "cover_source_photo": "RU_FILE", "cover_title_ru": ITEM["title"],
                        "cover_visual_key": covers.visual_key(ITEM), "cover_layout_seed": covers.cover_spec(ITEM)["seed"]}
            image = covers.localized_cover(original, english, self.directory.name, require_same_visual=True)
            spec = render.call_args.args[0]
            self.assertEqual(spec["subline"], "Register by November 5")
            self.assertEqual(spec["seed"], covers.cover_spec(ITEM)["seed"])
            self.assertTrue(spec["visual"]["path"].endswith(covers.visual_key(ITEM) + ".visual.png"))
            self.assertFalse(__import__('re').search(r"[\u0400-\u04ff]", json.dumps(spec, ensure_ascii=False)))
        self.assertEqual(calls, (len(self.http.posts), len(self.http.gets)))
        Image.open(io.BytesIO(image)).verify()

    def test_schnell_cache_is_not_used_by_seedream(self):
        import hashlib
        root = Path(self.directory.name) / "generated_covers"
        root.mkdir()
        old_key = hashlib.sha256(json.dumps(["grunge-bw-v4-fal-1", ITEM["title"], ITEM["source_url"]],
                                           ensure_ascii=False).encode()).hexdigest()
        old_path = root / (old_key + ".jpg")
        old_image = Image.new("RGB", (1280, 720), "red")
        old_image.save(old_path)
        result = self.generate()
        self.assertNotEqual(result, old_path.read_bytes())
        self.assertEqual(len(self.http.posts), 1)
        self.assertTrue(old_path.exists())

    def test_pending_job_resumes_without_new_payment(self):
        self.http.queued = True
        with self.assertRaises(covers.CoverError): self.generate(max_wait=0)
        self.http.queued = False
        self.generate()
        self.assertEqual(len(self.http.posts), 1)

    def test_partial_jpeg_recovers_from_saved_visual_without_network(self):
        self.generate()
        cached = next(Path(self.directory.name).rglob("*.jpg"))
        cached.write_bytes(b"partial jpeg")
        calls = len(self.http.gets)
        recovered = self.generate()
        Image.open(io.BytesIO(recovered)).verify()
        self.assertEqual(len(self.http.posts), 1)
        self.assertEqual(len(self.http.gets), calls)

    def test_unknown_post_outcome_never_resubmits(self):
        self.http.post_error = True
        with self.assertRaises(covers.CoverError) as caught: self.generate()
        self.assertNotIn("PRIVATE_SECRET", str(caught.exception))
        self.http.post_error = False
        with self.assertRaises(covers.CoverError): self.generate()
        self.assertEqual(len(self.http.posts), 1)

    def test_definite_rejection_can_retry_after_key_is_fixed(self):
        self.http.rejected = True
        with self.assertRaisesRegex(covers.CoverError, "401"): self.generate()
        self.http.rejected = False
        self.generate()
        self.assertEqual(len(self.http.posts), 2)

    def test_rejects_untrusted_urls_and_flagged_images(self):
        self.http.bad_url = True
        with self.assertRaises(covers.CoverError): self.generate()
        self.assertFalse(any(url.startswith("https://untrusted") for url, _ in self.http.gets))
        self.http.bad_url = False; self.http.nsfw = True
        with self.assertRaises(covers.CoverError): self.generate()
        self.assertFalse(list(Path(self.directory.name).glob("*.jpg")))
        self.assertEqual(len(self.http.posts), 1)

    def test_no_key_has_no_network_effect(self):
        with patch.dict(os.environ, {"FAL_KEY": ""}):
            with self.assertRaisesRegex(covers.CoverError, "FAL_KEY"): self.generate()
        self.assertFalse(self.http.posts)

    def test_source_photo_wins_and_generated_photo_is_used_only_as_fallback(self):
        with patch.object(bot, "fetch_x_post", return_value=None), \
             patch.object(bot, "fetch_page_text", return_value=("", "", {})), \
             patch.object(bot, "upload_cover", return_value="SOURCE_ID"), \
             patch.object(bot, "upload_photo_bytes", return_value="GENERATED_ID"), \
             patch.object(bot.covers, "generate_cover", return_value=b"jpeg") as generate:
            item = {**ITEM, "photo": "https://official.example/photo.jpg", "video": ""}
            self.assertTrue(bot.add_source_cover(item))
            self.assertEqual(item["photo"], "SOURCE_ID")
            generate.assert_not_called()
            item = {**ITEM, "photo": "", "video": ""}
            self.assertTrue(bot.add_source_cover(item))
            self.assertEqual(item["photo"], "GENERATED_ID")
            self.assertEqual(item["cover_origin"], "generated_fal")
            generate.assert_called_once()

    def test_generated_metadata_survives_draft_creation(self):
        with patch.object(bot, "draft_chat", return_value=None), \
             patch.object(bot, "add_draft", return_value=240) as add, \
             patch.object(bot, "send_rich_article", return_value=(1, "article")), \
             patch.object(bot, "update_draft"):
            bot.send_article_draft(bot.OWNER_CHAT_ID, {**ITEM, "photo": "GENERATED_ID", "cover_origin": "generated_fal"})
            self.assertEqual(add.call_args.kwargs["cover_origin"], "generated_fal")

    def test_cover_command_repairs_existing_draft_and_keeps_its_id(self):
        draft = {"id": 240, "title": ITEM["title"], "body": "[CCT](https://cctour.gg/event/)",
                 "format": "article", "source_url": "", "photo": "", "video": ""}
        sent, stored = [], []
        def prepare(item):
            item.update(photo="GENERATED_ID", cover_origin="generated_fal")
            return True
        with patch.object(bot, "get_draft", side_effect=lambda did: dict(draft)), \
             patch.object(bot, "load_drafts", return_value=[dict(draft)]), \
             patch.object(bot, "add_source_cover", side_effect=prepare), \
             patch.object(bot, "_save_json", side_effect=lambda path, value: stored.extend(value)), \
             patch.object(bot, "tg_send", side_effect=lambda chat, text: sent.append(text)), \
             patch.object(bot, "_resend_article_preview") as preview:
            bot.handle_cover_command("240", bot.OWNER_CHAT_ID)
            self.assertEqual(stored[0]["id"], 240)
            self.assertEqual(stored[0]["photo"], "GENERATED_ID")
            self.assertIn("[Источник](https://cctour.gg/event)", stored[0]["footer"])
            preview.assert_called_once_with(240, bot.OWNER_CHAT_ID)
            preview.reset_mock(); stored.clear()
            def edit_during_generation(item):
                draft["body"] = "Owner edited this draft"
                return prepare(item)
            with patch.object(bot, "load_drafts", side_effect=lambda: [dict(draft)]), \
                 patch.object(bot, "add_source_cover", side_effect=edit_during_generation):
                bot.handle_cover_command("240", bot.OWNER_CHAT_ID)
            self.assertEqual(stored, [])
            preview.assert_not_called()
            self.assertIn("изменился", sent[-1])


if __name__ == "__main__": unittest.main()
