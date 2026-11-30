"""Selective distribution, language boundaries, asset identity and durable approval."""
import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('OPENAI_API_KEY', 'test')
os.environ['CHANNEL_ID'] = '-1007000000003'
os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='distribution_bot_')
sys.path.insert(0, 'F:/CLAUDE/fps-girls-bot')
import ai_provider
import crosspost
import distribution as policy
import discord_language
import fps_girls_bot as bot
import reddit_post
import selected_publish
import social_api
import social_post


def plan(region='international', chosen=('facebook', 'x')):
    return {'region': region, 'region_reason': 'Тема международного турнира.',
        'summary': 'Нужна отдельная выжимка, не копия статьи.', 'image_text': 'unknown',
        'cover_headline_en': 'Registration open', 'cover_subline_en': 'CS2 tournament',
        'platforms': [{'platform': p, 'recommend': p in chosen, 'reason': 'Есть польза сообществу.' if p in chosen else 'Нет отдельного повода.',
                       'angle': 'Взять условия участия.', 'format': 'Короткий текст'} for p in policy.PLATFORMS]}


class FakeBot:
    def __init__(self, path):
        self.DATA_DIR = path
        self.DRAFTS_PATH = Path(path) / 'drafts.json'
        self.CROSSMAP_PATH = Path(path) / 'crossmap.json'
        self.CHANNEL_ID = -1007000000003
        self.OWNER_CHAT_ID = 1
        self.MSK = timezone(timedelta(hours=3))
        self.datetime = datetime
        self.os = os
        self.client = Mock()
        self.EDITORIAL_RULES = 'Сохраняй факты.'
        self._drafts_lock = threading.RLock()
        self.records = [{'id': 240, 'title': 'Турнир CS2', 'body': 'Открыта регистрация.',
                         'format': 'article', 'source_url': 'https://example.org/cup', 'photo': '',
                         'published': {'chat_id': self.CHANNEL_ID, 'message_ids': [50]}}]
        self.mapping = {}
        self.crosspost = NS(send_to_vk=Mock(return_value={'ok': True, 'post_id': 8, 'attachments': []}),
                            send_to_discord=Mock(return_value={'ok': True, 'message_id': '9'}))
        self.covers = NS(localized_cover=Mock(return_value=b'jpeg'), CoverError=RuntimeError)
        self.upload_photo_bytes = Mock(return_value='EN_FILE')
        self.tg_api = Mock(return_value={'ok': True})
        self.tg_file_url = Mock(return_value='https://api.telegram.org/file/botSECRET/image.jpg')
        self._refresh_control = Mock()

    def get_draft(self, did):
        return copy.deepcopy(next((d for d in self.records if d['id'] == did), {}))

    def load_drafts(self):
        return copy.deepcopy(self.records)

    def load_crossmap(self):
        return copy.deepcopy(self.mapping)

    def _save_json(self, path, data):
        if path == self.DRAFTS_PATH:
            self.records = copy.deepcopy(data)
        else:
            self.mapping = copy.deepcopy(data)

    def _single_social_source(self, d):
        return policy.source(self, d)

    def stamp(self):
        return reddit_post.source_hash(self._single_social_source(self.get_draft(240)))

    def _single_reddit_source(self, d):
        return reddit_post.snapshot(d['title'], d['body'], d['source_url'])


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bot = FakeBot(self.temp.name)

    def model(self, result):
        return patch.object(ai_provider, 'generate', return_value=NS(status='completed', output=[], output_text=json.dumps(result)))

    def install(self, value):
        d = self.bot.records[0]
        d['distribution'] = {'version': policy.VERSION, 'source_hash': reddit_post.source_hash(policy.source(self.bot, d)),
                             'plan': value, 'image_reviewed': False}

    def test_language_by_topic_not_source_script_or_cis_participant(self):
        for p in ('instagram', 'reddit', 'facebook', 'x', 'discord'):
            self.assertEqual(policy.language(p, 'cis'), 'en')
        self.assertEqual(policy.language('vk', 'international'), 'ru')
        self.assertEqual(policy.language('threads', 'cis'), 'ru')
        self.assertEqual(policy.language('threads', 'international'), 'en')
        self.assertEqual(policy.language('threads', 'unclear'), 'en')

    def test_all_platforms_required_duplicates_rejected_and_zero_is_valid(self):
        self.assertEqual(policy.validate(plan(chosen=()))['platforms'][0]['recommend'], False)
        broken = plan()
        broken['platforms'][0] = broken['platforms'][1]
        with self.assertRaises(policy.DistributionError): policy.validate(broken)

    def test_cached_advice_no_extra_model_and_owner_edit_invalidates(self):
        with self.model(plan()) as generate, patch.object(policy, '_image', return_value=None):
            policy.ensure(self.bot, 240)
            policy.ensure(self.bot, 240)
            self.assertEqual(generate.call_count, 1)
            self.bot.records[0]['body'] += ' Уточнение.'
            policy.ensure(self.bot, 240)
            self.assertEqual(generate.call_count, 2)
        data = json.loads(generate.call_args.kwargs['input'][0]['content'][0]['text'])
        self.assertNotIn('photo', data)
        self.assertNotIn('SECRET', json.dumps(data))

    def test_result_not_saved_if_story_changed_while_model_was_running(self):
        def generate(**kwargs):
            self.bot.records[0]['body'] = 'Другой текст'
            return NS(status='completed', output=[], output_text=json.dumps(plan()))
        with patch.object(ai_provider, 'generate', side_effect=generate), patch.object(policy, '_image', return_value=None):
            with self.assertRaises(policy.DistributionError): policy.ensure(self.bot, 240)
        self.assertNotIn('distribution', self.bot.records[0])

    def test_default_menu_only_selected_others_still_available_no_automatic_publication(self):
        self.install(plan())
        callbacks = [r[0]['callback_data'] for r in policy.buttons(self.bot, 240)]
        self.assertIn('sp:facebook:240', callbacks)
        self.assertIn('sp:x:240', callbacks)
        self.assertNotIn('sp:instagram:240', callbacks)
        self.assertIn('sother:240', callbacks)
        self.assertEqual(len(policy.buttons(self.bot, 240, True)), 7)
        with self.model(plan()) as generate:
            policy.offer(self.bot, 240)
            generate.assert_not_called()
        self.assertEqual(self.bot.tg_api.call_args.kwargs['chat_id'], self.bot.OWNER_CHAT_ID)
        self.bot.crosspost.send_to_vk.assert_not_called()
        self.bot.crosspost.send_to_discord.assert_not_called()

    def test_telegram_only_is_explicit_and_error_fallback_has_manual_selection(self):
        self.install(plan(chosen=()))
        policy.offer(self.bot, 240)
        self.assertIn('только в Telegram', self.bot.tg_api.call_args.kwargs['text'])
        self.bot.records[0].pop('distribution')
        with patch.object(policy, 'ensure', side_effect=RuntimeError('error')):
            policy.offer(self.bot, 240)
        self.assertIn('недоступен', self.bot.tg_api.call_args.kwargs['text'])

    def test_pair_reuses_visual_once_and_stale_pair_never_attached(self):
        self.bot.records[0].update(photo='RU_FILE', cover_origin='generated_fal', cover_source_photo='RU_FILE', cover_visual_key='a'*64, cover_title_ru=self.bot.records[0]['title'])
        with self.model(plan()) as generate, patch.object(policy, '_image', return_value=None):
            policy.ensure(self.bot, 240)
            policy.ensure(self.bot, 240)
            generate.assert_called_once()
        self.bot.covers.localized_cover.assert_called_once()
        self.assertTrue(self.bot.covers.localized_cover.call_args.kwargs['require_same_visual'])
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'instagram'), 'EN_FILE')
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'vk'), 'RU_FILE')
        self.bot.records[0]['photo'] = 'NEW_RU'
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'instagram'), '')

    def test_unreviewed_flat_image_is_not_assumed_text_free_or_translated(self):
        self.bot.records[0]['photo'] = 'PHOTO'
        fake = plan()
        fake['image_text'] = 'none'
        with self.model(fake), patch.object(policy, '_image', return_value=None):
            policy.ensure(self.bot, 240)
        self.assertEqual(policy.cached(self.bot, self.bot.records[0])['image_text'], 'unknown')
        self.bot.covers.localized_cover.assert_not_called()
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'instagram'), '')

    def test_manual_vk_discord_receipts_survive_restart_and_never_duplicate(self):
        with patch.dict(os.environ, VK_TOKEN='key', VK_GROUP_ID='123', DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/123/testtoken'):
            first = selected_publish.publish(self.bot, 'vk', 240, 'Текст', self.bot.stamp())
            self.assertEqual(first, selected_publish.publish(self.bot, 'vk', 240, 'Новая версия', 'new-stamp'))
            self.bot.crosspost.send_to_vk.assert_called_once()
            selected_publish.publish(self.bot, 'discord', 240, 'English text', self.bot.stamp())
        self.assertEqual(self.bot.mapping['50']['vk_post_id'], 8)
        self.assertEqual(self.bot.mapping['50']['discord_message_id'], '9')

    def test_unknown_manual_result_blocks_second_attempt(self):
        self.bot.crosspost.send_to_discord.return_value = {'ok': False}
        with patch.dict(os.environ, DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/123/testtoken'):
            for _ in range(2):
                with self.assertRaises(social_api.SocialAPIError):
                    selected_publish.publish(self.bot, 'discord', 240, 'English', self.bot.stamp())
        self.bot.crosspost.send_to_discord.assert_called_once()

    def test_all_legacy_automatic_crossposts_skip_without_network(self):
        with patch.object(crosspost, 'send_to_vk') as vk, patch.object(crosspost, 'send_to_discord') as dc:
            result = crosspost.crosspost('Русский текст', ['image'])
        vk.assert_not_called()
        dc.assert_not_called()
        self.assertTrue(all(v['ok'] is None for v in result.values()))

    def test_english_validation_and_cis_threads_exception(self):
        source = {'source_url': 'https://example.org/cup', 'region': 'international'}
        value = {'decision': 'adapt', 'format': 'text', 'reason': 'Есть повод обсудить.', 'text': 'Русский текст.'}
        for p in ('facebook', 'x', 'threads', 'discord'):
            with self.assertRaises(social_post.SocialPostError): social_post.validate(value, p, source)
        self.assertEqual(social_post.validate(value, 'threads', dict(source, region='cis')), value)
        self.assertEqual(social_post.validate(value, 'vk', source), value)
        self.assertIn('Source:', social_post.publishable_text(dict(value, text='English text.'), 'x', source))
        self.assertIn('Источник:', social_post.publishable_text(value, 'threads', dict(source, region='cis')))

    def test_discord_translation_failure_stops_before_http_write(self):
        with patch.dict(os.environ, DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/123/testtoken'), \
             patch.object(discord_language, 'english', side_effect=RuntimeError('failed')), \
             patch.object(crosspost.requests, 'post') as post:
            result = crosspost.send_to_discord('Русский текст')
        self.assertFalse(result['ok'])
        post.assert_not_called()

    def test_stale_preview_cannot_write_or_claim(self):
        with patch.dict(os.environ, VK_TOKEN='key', VK_GROUP_ID='123'):
            with self.assertRaises(social_api.SocialAPIError):
                selected_publish.publish(self.bot, 'vk', 240, 'Текст', 'old-stamp')
        self.bot.crosspost.send_to_vk.assert_not_called()

    def test_discord_manual_language_guard_precedes_any_platform_request(self):
        with self.assertRaises(social_api.SocialAPIError):
            selected_publish.publish(self.bot, 'discord', 240, 'Русский текст', self.bot.stamp())
        self.bot.crosspost.send_to_discord.assert_not_called()

    def test_runtime_publication_uses_editorial_advice_instead_of_generic_offer(self):
        with patch.object(bot, '_distribution_runtime', True), patch.object(policy, 'offer', return_value=True) as offer:
            self.assertTrue(bot.offer_reddit_post(240))
        offer.assert_called_once_with(bot, 240)

    def test_same_visual_required_never_falls_back_to_paid_generation(self):
        import covers
        with patch.object(covers, 'generate_cover') as generate:
            with self.assertRaises(covers.CoverError):
                covers.localized_cover({'title': 'RU'}, {'title': 'EN'}, self.temp.name, require_same_visual=True)
        generate.assert_not_called()

    def test_discord_server_failure_never_retries_publication(self):
        response = Mock(status_code=500, text='failed')
        with patch.dict(os.environ, DISCORD_WEBHOOK_URL='https://discord.com/api/webhooks/123/testtoken'), \
             patch.object(crosspost, '_download', return_value=b'image'), \
             patch.object(crosspost.requests, 'post', return_value=response) as post:
            self.assertFalse(crosspost.send_to_discord('English text', ['https://example.org/photo'])['ok'])
        post.assert_called_once()

    def test_direct_channel_post_is_adopted_once_without_republishing(self):
        import article
        self.bot.records = []
        self.bot.article = article
        self.bot.channel_post_url = lambda mid: f'https://t.me/fpsgirlschannel/{mid}'
        def add(title, body, **fields):
            self.bot.records.append(dict(id=241, title=title, body=body, **fields))
            return 241
        def update(did, **fields):
            self.bot.records[0].update(fields)
        self.bot.add_draft = Mock(side_effect=add)
        self.bot.update_draft = Mock(side_effect=update)
        item = {'message_id': 51, 'text': 'Заголовок\nНовость. Источник: https://example.org/news',
                'chat': {'id': self.bot.CHANNEL_ID}}
        with patch.object(policy, 'offer', return_value=True) as offer:
            self.assertTrue(policy.capture_channel(self.bot, [item]))
            self.assertFalse(policy.capture_channel(self.bot, [item]))
        self.bot.add_draft.assert_called_once()
        self.assertEqual(self.bot.records[0]['published']['message_ids'], [51])
        self.assertEqual(self.bot.mapping['51']['draft_id'], 241)
        offer.assert_called_once_with(self.bot, 241)
        self.bot.crosspost.send_to_vk.assert_not_called()
        self.bot.crosspost.send_to_discord.assert_not_called()

    def test_legacy_recross_in_runtime_reopens_selection_without_sending(self):
        with patch.object(bot, '_distribution_runtime', True), patch.object(policy, 'offer') as offer, \
             patch.object(bot, '_run_crosspost') as send:
            bot.recross_draft(240, bot.OWNER_CHAT_ID)
        offer.assert_called_once_with(bot, 240)
        send.assert_not_called()

    def test_invalid_distribution_request_explains_missing_publication(self):
        self.bot.records[0].pop('published')
        self.assertFalse(policy.offer(self.bot, 240))
        self.assertIn('не найдена', self.bot.tg_api.call_args.kwargs['text'])

    def test_english_platform_api_rejects_cyrillic_before_any_request(self):
        client = social_api.SocialAPI(self.temp.name, env={}, session=Mock())
        for platform in ('facebook', 'x'):
            with self.assertRaises(social_api.SocialAPIError):
                client.publish(platform, 240, 'Русский текст')
        client.session.request.assert_not_called()

    def test_replaced_photo_cannot_reuse_old_generated_visual(self):
        d = self.bot.records[0]
        d.update(photo='NEW_FILE', cover_origin='generated_fal', cover_source_photo='OLD_FILE',
                 cover_visual_key='a'*64, cover_title_ru=d['title'])
        self.assertFalse(policy.generated_bound(d))
        with self.model(plan()), patch.object(policy, '_image', return_value=None):
            policy.ensure(self.bot, 240)
        self.bot.covers.localized_cover.assert_not_called()
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'instagram'), '')

    def test_rewritten_headline_requires_cover_review_instead_of_wrong_pair(self):
        d = self.bot.records[0]
        d.update(photo='FILE', cover_origin='generated_fal', cover_source_photo='FILE',
                 cover_visual_key='a'*64, cover_title_ru='Другой заголовок')
        self.assertFalse(policy.generated_bound(d))

    def test_manual_other_platform_can_prepare_pair_even_when_not_recommended(self):
        d = self.bot.records[0]
        d.update(photo='RU_FILE', cover_origin='generated_fal', cover_source_photo='RU_FILE',
                 cover_visual_key='a'*64, cover_title_ru=d['title'])
        with self.model(plan(chosen=())), patch.object(policy, '_image', return_value=None):
            policy.ensure(self.bot, 240)
        self.bot.covers.localized_cover.assert_not_called()
        policy.prepare_selected_image(self.bot, 240, 'instagram')
        self.bot.covers.localized_cover.assert_called_once()
        self.assertEqual(policy.image_id(self.bot, self.bot.records[0], 'instagram'), 'EN_FILE')

    def test_selection_callbacks_are_owner_only_and_do_not_publish(self):
        with patch.object(bot, 'tg_api'), patch.object(policy, 'offer') as offer:
            bot.handle_callback({'from': {'id': -1}, 'data': 'sdst:240'})
            offer.assert_not_called()
            bot.handle_callback({'from': {'id': bot.OWNER_CHAT_ID}, 'data': 'sdst:240'})
            offer.assert_called_once_with(bot, 240, all_platforms=False)


if __name__ == '__main__': unittest.main()
