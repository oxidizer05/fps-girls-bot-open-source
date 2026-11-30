"""Both rating languages use one snapshot and survive restart and model failure."""
import copy
import importlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('OPENAI_API_KEY', 'test')
os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='rating_languages_')
os.environ['CHANNEL_ID'] = '-1007000000003'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
import distribution
import fps_girls_bot as bot
import rating
import rating_assets
import reddit_post
from test_distribution import FakeBot, plan
from test_rating_highlight import sample


def captured_render(stats, **kwargs):
    texts = []
    original = ImageDraw.ImageDraw.text
    def record(draw, xy, text, *args, **kw):
        texts.append(text)
        return original(draw, xy, text, *args, **kw)
    with patch.object(ImageDraw.ImageDraw, 'text', record):
        data = rating.render_card(stats, 'Week 30 Oct – 6 Nov 2026', seed='same-snapshot', **kwargs)
    return data, texts


class RatingLanguagesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bot = FakeBot(self.temp.name)
        self.bot.records[0].update(cover_origin='rating_template', photo='RU_FILE')
        self.png = b'\x89PNG\r\n\x1a\n' + b'EN_TEST_BYTES'
        self.bot.records[0]['rating_card'] = rating_assets.bind(self.temp.name, self.bot.records[0], self.png)

    def test_english_labels_preserve_table_portrait_and_non_text_visual(self):
        avatar = io.BytesIO()
        Image.new('RGB', (120, 120), (90, 115, 150)).save(avatar, format='PNG')
        stats = sample()
        for portrait in (None, avatar.getvalue()):
            ru, _ = captured_render(stats, portrait=portrait)
            en, texts = captured_render(stats, portrait=portrait, language='en')
            self.assertTrue({'RANKING', 'PLAYER', 'WEEK', 'PLAYER OF THE WEEK', 'TOP 10 OF 15', '1 COUNTRY'} <= set(texts))
            self.assertFalse(any(re.search('[А-Яа-яЁё]', text) for text in texts))
            self.assertTrue(any('#15 IN THE FPS GIRLS RANKING' in text for text in texts))
            self.assertIn('WeeklyHero', texts)
            self.assertIn('2450', texts)
            self.assertIn('+300', texts)
            a, b = Image.open(io.BytesIO(ru)), Image.open(io.BytesIO(en))
            numeric_box = (850, 440, 1200, 535) if portrait else (850, 270, 1200, 465)
            portrait_box = (850, 140, 1200, 350) if portrait else (850, 140, 1200, 210)
            for box in ((0, 185, 50, 650), portrait_box, numeric_box):
                self.assertEqual(a.crop(box).tobytes(), b.crop(box).tobytes(), (bool(portrait), box))
        _, texts = captured_render(rating.weekly_stats(sample()['rows']), language='en')
        self.assertIn('FIRST PLACE', texts)

    def test_english_dates_use_snapshot_dates_including_year_boundary(self):
        def snapshot(year, month, day):
            return {'updatedAt': datetime(year, month, day, tzinfo=bot.MSK).timestamp() * 1000}
        self.assertEqual(bot.rating_period(snapshot(2026, 11, 6), snapshot(2026, 10, 30), language='en'), ('Week 30 Oct – 6 Nov 2026', 7))
        self.assertEqual(bot.rating_period(snapshot(2026, 11, 6), None, language='en'), ('Snapshot 6 Nov 2026', 7))
        self.assertEqual(bot.rating_period(snapshot(2027, 1, 2), snapshot(2026, 12, 26), language='en'), ('Week 26 Dec 2026 – 2 Jan 2027', 7))

    def test_saved_english_png_survives_restart_without_network_or_model(self):
        d = json.loads(json.dumps(self.bot.records[0]))
        importlib.reload(rating_assets)
        with patch.object(distribution.ai, 'generate') as generate:
            self.assertEqual(distribution.reddit_image(self.bot, d, {}), self.png)
        generate.assert_not_called()
        self.bot.tg_file_url.assert_not_called()
        self.bot.covers.localized_cover.assert_not_called()

    def test_changed_text_photo_origin_or_tampered_asset_is_rejected(self):
        for update in ({'body': 'Другая новость'}, {'title': 'Другая тема'}, {'photo': 'MANUAL'}, {'cover_origin': 'manual'}):
            d = dict(self.bot.records[0], **update)
            self.assertFalse(rating_assets.bound(d))
            self.assertIsNone(rating_assets.image_bytes(self.temp.name, d))
        d = self.bot.records[0]
        self.assertFalse(rating_assets.bound(d, dict(d, body='Published edit')))
        digest = d['rating_card']['english_sha256']
        path = Path(self.temp.name) / 'rating_cards' / (digest + '.en.png')
        path.write_bytes(b'CHANGED')
        self.assertIsNone(rating_assets.image_bytes(self.temp.name, d))
        path.unlink()
        self.assertIsNone(rating_assets.image_bytes(self.temp.name, d))

    def test_manual_platform_selection_uses_saved_english_without_advice(self):
        distribution.prepare_selected_image(self.bot, 240, 'instagram')
        distribution.prepare_selected_image(self.bot, 240, 'instagram')
        self.bot.upload_photo_bytes.assert_called_once_with(self.png, 'image/png')
        self.assertEqual(distribution.image_id(self.bot, self.bot.get_draft(240), 'instagram'), 'EN_FILE')
        self.assertEqual(distribution.image_id(self.bot, self.bot.get_draft(240), 'vk'), 'RU_FILE')
        self.assertEqual(distribution.image_id(self.bot, self.bot.get_draft(240), 'discord'), 'EN_FILE')
        self.assertEqual(distribution.image_id(self.bot, self.bot.get_draft(240), 'threads'), 'EN_FILE')
        d = self.bot.get_draft(240)
        d['body'] = 'Changed'
        self.assertEqual(distribution.image_id(self.bot, d, 'instagram'), '')

    def test_current_published_edit_blocks_english_pair(self):
        with patch.object(self.bot, '_single_reddit_source', return_value={'title': 'Corrected', 'body': 'Changed', 'source_url': 'https://example.org/cup'}):
            distribution.prepare_selected_image(self.bot, 240, 'instagram')
            self.assertIsNone(distribution.reddit_image(self.bot, self.bot.get_draft(240), {}))
        self.bot.upload_photo_bytes.assert_not_called()

    def test_reddit_package_delivers_png_with_cached_translation_even_if_advice_fails(self):
        d = self.bot.get_draft(240)
        source = reddit_post.snapshot(d['title'], d['body'], d['source_url'])
        prepared = {'title': 'FPS Girls weekly ranking', 'body': 'Weekly results.', 'cover_headline': 'Weekly ranking', 'cover_subline': 'FPS Girls'}
        d['reddit_post'] = {'version': 1, 'source_hash': reddit_post.source_hash(source), 'prepared': prepared}
        documents = []
        with patch.object(bot, '_distribution_runtime', True), patch.object(bot, 'DATA_DIR', self.temp.name), \
             patch.object(bot, 'get_draft', return_value=d), patch.object(bot, '_single_reddit_source', side_effect=lambda draft: dict(source)), \
             patch.object(distribution, 'preflight'), patch.object(distribution, 'prepare_selected_image'), \
             patch.object(bot, 'tg_send', return_value=[1]), patch.object(bot, 'tg_api', return_value={'ok': True}), \
             patch.object(bot, 'tg_api_multipart', side_effect=lambda method, params, files: documents.append(files) or {'ok': True}):
            bot.prepare_single_reddit_post(240, bot.OWNER_CHAT_ID)
        self.assertEqual(documents[1]['document'], ('fpsgirls_reddit_240_en.png', self.png, 'image/png'))

    def test_article_draft_persists_pair_before_preflight(self):
        d = self.bot.get_draft(240)
        with patch.object(bot, 'DATA_DIR', self.temp.name), patch.object(bot, 'DRAFTS_PATH', str(Path(self.temp.name)/'drafts.json')), \
             patch.object(bot, '_distribution_runtime', True), patch.object(distribution, 'preflight') as preflight, \
             patch.object(bot, 'draft_chat', return_value=None), patch.object(bot, 'tg_send', return_value=[1]), \
             patch.object(bot, 'tg_api', return_value={'ok': True, 'result': {'message_id': 1}}), \
             patch.object(bot, 'archive_editorial_draft'), patch.object(bot, '_refresh_control'):
            def check_pair(runtime, did):
                self.assertEqual(rating_assets.image_bytes(self.temp.name, runtime.get_draft(did)), self.png)
            preflight.side_effect = check_pair
            did = bot._send_article_draft(bot.OWNER_CHAT_ID, d)
            self.assertIsNotNone(did)
            preflight.assert_called_once()


if __name__ == '__main__':
    unittest.main()
