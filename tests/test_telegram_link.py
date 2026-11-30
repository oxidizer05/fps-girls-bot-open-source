"""Regressions for reading a selected Telegram message and its attachments."""

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

from requests.structures import CaseInsensitiveDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import telegram_link


ORIGINAL = "https://t.me/fpsgirlschannel/5061"
PHOTO = "https://cdn4.telesco.pe/file/actual-photo"
VIDEO = "https://cdn1.telesco.pe/file/actual-video.mp4?token=1234"


def response(body=b"", mime="text/html; charset=UTF-8", status=200, size=None):
    value = MagicMock(status_code=status)
    value.headers = CaseInsensitiveDict({"Content-Type": mime, "Content-Length": str(len(body) if size is None else size)})
    value.iter_content.return_value = iter([body])
    value.__enter__.return_value = value
    return value


def widget(message, content, attributes=""):
    return f'<div data-post="{message}" class="tgme_widget_message js-widget_message" {attributes}>{content}</div>'


class TelegramLinkTests(unittest.TestCase):
    def test_exact_widget_excludes_neighbors_quotes_previews_and_avatars(self):
        contents = f'''
            <div class="tgme_widget_message_user"><img src="{PHOTO}-avatar"></div>
            <a class="tgme_widget_message_owner_name"><span>FPS Girls</span></a>
            <div class="tgme_widget_message_reply">
                <div class="tgme_widget_message_text">Wrong quote</div>
                <video class="tgme_widget_message_video" src="{VIDEO}-quote"></video>
            </div>
            <div class="tgme_widget_message_text"><b>Первая строка</b><br/><br/>
                <a href="https://example.net/">Вторая &amp; третья</a>
                <script>hidden()</script></div>
            <a class="tgme_widget_message_link_preview">
                <div class="tgme_widget_message_photo_wrap" style="background-image:url('{PHOTO}-preview')"></div>
            </a>
            <a class="tgme_widget_message_photo_wrap" style="background-image:url('{PHOTO}')"></a>
            <video src="{VIDEO}" class="tgme_widget_message_video js-message_video"></video>
            <div class="tgme_widget_message_footer">Wrong footer</div>
        '''
        other = widget("fpsgirlschannel/5060", '<div class="tgme_widget_message_text">Wrong post</div>')
        html = (other + widget("fpsgirlschannel/5061", contents) + other).encode()
        with patch.object(telegram_link.requests, "get", return_value=response(html)) as get:
            result = telegram_link.fetch("https://t.me/s/FPSGirlsChannel/5061?single&embed=0")
        self.assertEqual(result, {"url": ORIGINAL + "?single", "channel": "FPS Girls", "image": PHOTO, "video": VIDEO,
                                  "text": "Первая строка\n\nВторая & третья"})
        self.assertEqual(get.call_args.args[0], f"{ORIGINAL}?embed=1&mode=tme&single=1")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_only_exact_known_hosts_recognize_tg_post_links(self):
        for url in (ORIGINAL, "https://t.me/c/7000000003/5061", "https://telegram.dog/c/123/11/22",
                    "https://telegram.me/s/FPSGirlsChannel/12/35?comment=99"):
            self.assertTrue(telegram_link.is_post_url(url), url)
        for url in ("https://t.me.evil.invalid/telegram/331", "https://t.me@evil.invalid/telegram/331",
                    "https://account@t.me/telegram/331", "https://t.me:8443/telegram/331", "https://t.me/telegram/0",
                    "https://t.me/joinchat/1243", "https://t.me/telegram", "https://t.me/c/123"):
            self.assertFalse(telegram_link.is_post_url(url), url)
        with patch.object(telegram_link.requests, "get") as get:
            self.assertIsNone(telegram_link.fetch("https://t.me/c/7000000003/5061"))
            self.assertIsNone(telegram_link.fetch(ORIGINAL + "?comment=4"))
        get.assert_not_called()

    def test_unmatched_protected_and_untrusted_media_return_none(self):
        photo = f'<a class="tgme_widget_message_photo_wrap" style="background-image:url(\'{PHOTO}\')"></a>'
        untrusted = photo.replace("cdn4.telesco.pe", "cdn4.telesco.pe.attacker.invalid")
        for page in (widget("fpsgirlschannel/5060", photo),
                     widget("fpsgirlschannel/5061", photo, 'data-noforwards="1"'),
                     widget("fpsgirlschannel/5061", untrusted),
                     '<meta property="og:description" content="Open Telegram to view this post">'):
            with self.subTest(page=page), patch.object(telegram_link.requests, "get", return_value=response(page.encode())):
                self.assertIsNone(telegram_link.fetch(ORIGINAL))

    def test_mirror_fallback_reads_only_from_fixed_hosts(self):
        html = widget("fpsgirlschannel/5061", '<div class="tgme_widget_message_text">В посте есть текст.</div>').encode()
        redirect = response(status=302)
        redirect.headers["Location"] = "https://unexpected.example/"
        with patch.object(telegram_link.requests, "get", side_effect=[redirect, response(html)]) as get:
            result = telegram_link.fetch(ORIGINAL)
        self.assertEqual(result["url"], ORIGINAL)
        self.assertEqual(result["channel"], "@fpsgirlschannel")
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [ORIGINAL + "?embed=1&mode=tme", "https://telegram.me/fpsgirlschannel/5061?embed=1&mode=tme"])

    def test_download_validates_host_type_limit_and_magic(self):
        png = b"\x89PNG\r\n\x1a\n" + b"fixture"
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"fixture"
        with patch.object(telegram_link.requests, "get") as get:
            self.assertIsNone(telegram_link.download_media("https://other.example/file/video.mp4", "video"))
            get.assert_not_called()
        with patch.object(telegram_link.requests, "get", return_value=response(png, "image/png")):
            self.assertEqual(telegram_link.download_media(PHOTO, "image"), (png, "image/png"))
        with patch.object(telegram_link.requests, "get", return_value=response(mp4, "application/octet-stream")) as get:
            self.assertEqual(telegram_link.download_media(VIDEO, "video"), (mp4, "video/mp4"))
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        too_large = response(mp4, "video/mp4", size=20_000_001)
        with patch.object(telegram_link.requests, "get", return_value=too_large):
            self.assertIsNone(telegram_link.download_media(VIDEO, "video"))
        too_large.iter_content.assert_not_called()
        with patch.object(telegram_link.requests, "get", return_value=response(b"invalid", "video/mp4")):
            self.assertIsNone(telegram_link.download_media(VIDEO, "video"))


if __name__ == "__main__":
    unittest.main()
