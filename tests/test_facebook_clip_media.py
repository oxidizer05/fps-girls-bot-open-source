import base64
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import facebook_clip_media as media
from social_post import SocialPostError


PUBLIC_CLIP = "https://video.twimg.com/ext_tw_video/example.mp4?tag=29"
FILE_ID = "Saved_Telegram_Clip"
BOT_TOKEN = "1234:test-token"


def response(*, content=(), metadata=None, status=200, headers=None):
    result = MagicMock(status_code=status, headers=headers or {})
    result.__enter__.return_value = result
    result.iter_content.return_value = iter(content)
    result.json.return_value = metadata
    return result


def bot(*replies):
    return SimpleNamespace(BOT_TOKEN=BOT_TOKEN, requests=SimpleNamespace(get=Mock(side_effect=replies)))


class FacebookClipMediaTests(unittest.TestCase):
    def test_public_preview_uses_the_same_safe_reference_as_the_sampler(self):
        draft = {"video": "https://video.twimg.com.attacker.org/clip.mp4",
                 "video_clips": [{"ref": PUBLIC_CLIP}]}
        self.assertEqual(media.video_ref(draft), PUBLIC_CLIP)
        self.assertEqual(media.public_preview_url(draft), PUBLIC_CLIP)
        self.assertIsNone(media.video_ref({"video": "https://video.twimg.com/clip.mp4?token=secret"}))
        self.assertIsNone(media.video_ref({"video": "https://api.telegram.org/file/bot1234:test/clip.mp4"}))
        self.assertEqual(media.video_ref({"video": FILE_ID}), FILE_ID)
        self.assertIsNone(media.public_preview_url({"video": FILE_ID}))

    def test_telegram_resolution_checks_path_and_keeps_request_errors_private(self):
        bad_path = response(metadata={"ok": True, "result": {"file_path": "../videos/a.mp4"}})
        service = bot(bad_path)
        with self.assertRaisesRegex(SocialPostError, "Telegram не выдал файл"):
            media.sample_frames(service, {"video": FILE_ID})
        service.requests.get.assert_called_once()
        self.assertFalse(service.requests.get.call_args.kwargs["allow_redirects"])
        service = bot(requests.ConnectionError(f"connection https://api.telegram.org/bot{BOT_TOKEN}/getFile"))
        with self.assertRaises(SocialPostError) as error:
            media.sample_frames(service, {"video": FILE_ID})
        self.assertNotIn(BOT_TOKEN, str(error.exception))

    def test_download_limit_and_container_header(self):
        for reply, error in (
            (response(headers={"Content-Length": "20000001"}), "до 20 МБ"),
            (response(content=[b"<!doctype html>not a clip"]), "MP4 или MOV"),
            (response(status=302), "Не удалось скачать"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(SocialPostError, error):
                media.sample_frames(bot(reply), {"video": PUBLIC_CLIP})

    def test_sample_frames_decode_the_file_locally_and_include_the_ending(self):
        with TemporaryDirectory() as directory:
            clip = Path(directory) / "synthetic.mp4"
            subprocess.run([media._ffmpeg(), "-nostdin", "-loglevel", "error", "-f", "lavfi",
                            "-i", "color=c=red:s=32x32:r=4:d=70", "-c:v", "mpeg4", str(clip)],
                           check=True, timeout=20)
            service = bot(response(content=[clip.read_bytes()]))
            frames = media.sample_frames(service, {"video": PUBLIC_CLIP})
        self.assertEqual([frame["time_seconds"] for frame in frames], [7, 17, 28, 39, 49, 59, 68])
        for frame in frames:
            data_url = frame["image_url"]
            self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
            self.assertTrue(base64.b64decode(data_url.split(",", 1)[1]).startswith(b"\xff\xd8\xff"))


if __name__ == "__main__":
    unittest.main()
