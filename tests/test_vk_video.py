"""VK video approvals, uploads and recovery, with every network call mocked."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crosspost
import reddit_post
import selected_publish
import social_controls
import vk_custom
import vk_plan as plan
from test_vk_plan import FakeBot


class UploadTests(unittest.TestCase):
    def test_titles_use_post_facts_without_source_or_formatting(self):
        post = '#news #fpsgirls\n\n**Леркис делает эйс** в [CS2](https://example.org/cs). Ещё один раунд.\n\nИсточник: https://t.me/example/1'
        self.assertEqual(crosspost._vk_video_title(post, 1, 1), 'Леркис делает эйс в CS2')
        self.assertEqual(crosspost._vk_video_title('[Источник](https://example.org) · FPS Girls\n#news', 1, 1), 'Клип FPS Girls')
        first = crosspost._vk_video_title('Раунд команды ' * 15, 1, 2)
        second = crosspost._vk_video_title('Раунд команды ' * 15, 2, 2)
        self.assertLessEqual(len(first), 100)
        self.assertTrue(first.endswith('… · 1/2'))
        self.assertEqual(second, first[:-3] + '2/2')

    def test_requires_confirmed_video_id_and_http_success(self):
        response = Mock()
        with patch.object(crosspost, '_download', return_value=b'mp4') as download, \
                patch.object(crosspost, '_vk', return_value={'owner_id': -123, 'video_id': 456,
                                                          'upload_url': 'https://example.org/upload'}) as vk, \
                patch.object(crosspost.requests, 'post', return_value=response) as upload:
            response.json.return_value = {'video_id': 456, 'size': 3}
            self.assertEqual(crosspost._vk_upload_video('123', 'https://example.org/clip.mp4', 'Эйс Леркис'), 'video-123_456')
            vk.assert_called_once_with('video.save', group_id='123', name='Эйс Леркис')
            self.assertEqual(upload.call_args.kwargs['files']['video_file'][1], b'mp4')
            response.raise_for_status.assert_called_once()
            for result in ({}, {'error': 'failed'}, {'video_id': 999}, []):
                response.json.return_value = result
                with self.assertRaises(RuntimeError):
                    crosspost._vk_upload_video('123', 'https://example.org/clip.mp4', 'Эйс Леркис')
            response.raise_for_status.side_effect = RuntimeError('HTTP 500')
            with self.assertRaises(RuntimeError):
                crosspost._vk_upload_video('123', 'https://example.org/clip.mp4', 'Эйс Леркис')
            download.return_value = b''
            with self.assertRaises(RuntimeError):
                crosspost._vk_upload_video('123', 'https://example.org/clip.mp4', 'Эйс Леркис')


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bot = FakeBot(self.temp.name)
        self.bot.add(271)
        self.bot.records[271]['video'] = 'TELEGRAM_VIDEO'
        self.stamp = reddit_post.source_hash(self.bot._single_social_source(self.bot.records[271]))
        self.arg = f'271:{self.stamp[:16]}:video'
        self.now = datetime(2026, 11, 17, 12, tzinfo=plan.MSK)
        self.bot.tg_file_url.return_value = 'https://example.org/clip.mp4'
        self.bot.crosspost = crosspost
        self.wall = Mock(return_value={'post_id': 11})
        self.upload = Mock(return_value='video-123_456')
        for target, name, options in [
            (os, 'environ', None),
            (crosspost, '_vk', {'new': self.wall}),
            (crosspost, '_vk_upload_video', {'new': self.upload}),
            (crosspost, '_vk_upload_photos', {'return_value': []}),
            (crosspost, '_vk_pause_left', {'return_value': 0}),
            (selected_publish, 'media', {'return_value': []}),
        ]:
            mocker = (patch.dict(os.environ, VK_TOKEN='test', VK_GROUP_ID='123') if options is None
                      else patch.object(target, name, **options))
            mocker.start()
            self.addCleanup(mocker.stop)

    def rows(self):
        with plan.database(self.bot) as db:
            return [dict(row) for row in db.execute('SELECT * FROM queue')]

    def sends(self):
        with closing(sqlite3.connect(Path(self.temp.name) / 'selected_publications.sqlite3')) as db:
            return db.execute('SELECT state FROM sends').fetchall()

    def enqueue(self):
        with plan.database(self.bot) as db:
            due = plan.next_slot(db, self.now)
        plan.approve(self.bot, 'vkqueue', self.arg + ':' + str(int(due.timestamp())), self.now)
        return due

    def test_now_sends_exact_text_and_video_once_and_records_attachment(self):
        item = plan.snapshot(self.bot, 271, self.stamp[:16], 'video')
        self.bot.records[271]['published'] = {'message_ids': [20]}
        self.bot._drafts_lock = threading.RLock()
        self.bot.load_crossmap = Mock(return_value={})
        self.bot._save_json = Mock()
        self.bot.CROSSMAP_PATH = 'unused'
        self.bot._refresh_control = Mock()
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.bot.tg_file_url.assert_called_once_with('TELEGRAM_VIDEO')
        self.upload.assert_called_once_with('123', 'https://example.org/clip.mp4', 'Финал CS2 состоится 20 ноября')
        self.wall.assert_called_once_with('wall.post', owner_id='-123', from_group=1,
                                          message=item['text'], attachments='video-123_456')
        saved = self.bot._save_json.call_args.args[1]['20']
        self.assertEqual(saved['vk_attachments'], ['video-123_456'])
        self.assertEqual(self.sends(), [('sent',)])

    def test_queue_resolves_file_id_on_send_after_date_rollover(self):
        due = self.enqueue()
        item = json.loads(self.rows()[0]['snapshot'])
        self.assertEqual(item['videos'], ['TELEGRAM_VIDEO'])
        self.assertNotIn('https://example.org/clip.mp4', self.rows()[0]['snapshot'])
        self.bot.tg_file_url.assert_not_called()
        self.bot.day = '2026-11-18'
        plan.tick(self.bot, due)
        plan.tick(self.bot, due + timedelta(minutes=1))
        self.assertEqual(self.rows()[0]['state'], 'sent')
        self.wall.assert_called_once()

    def test_missing_file_and_upload_failure_do_not_send_text_and_allow_new_approval(self):
        due = self.enqueue()
        self.bot.tg_file_url.return_value = ''
        plan.tick(self.bot, due)
        self.assertEqual(self.rows()[0]['state'], 'review')
        self.assertEqual(self.sends(), [])
        self.wall.assert_not_called()
        self.bot.tg_file_url.return_value = 'https://example.org/clip.mp4'
        self.upload.side_effect = TimeoutError('download failed')
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.wall.assert_not_called()
        self.assertEqual(self.sends(), [])
        self.upload.side_effect = None
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.wall.assert_called_once()

    def test_wall_timeout_blocks_repeat_after_upload(self):
        due = self.enqueue()
        self.wall.side_effect = TimeoutError('wall response lost')
        plan.tick(self.bot, due)
        plan.tick(self.bot, due + timedelta(minutes=1))
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.wall.assert_called_once()
        self.assertEqual(self.rows()[0]['state'], 'uncertain')
        self.assertEqual(self.sends(), [('uncertain',)])

    def test_failed_send_now_pauses_older_text_queue(self):
        item = plan.snapshot(self.bot, 271, self.stamp[:16], 'text')
        due = self.now + timedelta(hours=1)
        with plan.database(self.bot) as db:
            db.execute("INSERT INTO queue VALUES (?,?,?,'queued','')",
                       (271, due.isoformat(), json.dumps(item)))
        self.upload.side_effect = RuntimeError('unavailable')
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.assertEqual(self.rows()[0]['state'], 'review')
        plan.tick(self.bot, due)
        self.wall.assert_not_called()

    def test_video_changed_in_queue_requires_new_preview(self):
        due = self.enqueue()
        self.bot.records[271]['video'] = 'ANOTHER_VIDEO'
        plan.tick(self.bot, due)
        self.assertEqual(self.rows()[0]['state'], 'review')
        self.upload.assert_not_called()
        self.wall.assert_not_called()

    def test_edit_during_upload_stops_before_wall(self):
        def change_video(*args):
            self.bot.records[271]['video'] = 'ANOTHER_VIDEO'
            return 'video-123_456'
        self.upload.side_effect = change_video
        plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.wall.assert_not_called()
        self.assertEqual(self.sends(), [])

    def test_old_text_queue_without_videos_stays_text_only(self):
        item = plan.snapshot(self.bot, 271, self.stamp[:16], 'text')
        del item['videos']
        with plan.database(self.bot) as db:
            db.execute("INSERT INTO queue VALUES (?,?,?,'queued','')",
                       (271, self.now.isoformat(), json.dumps(item)))
        plan.tick(self.bot, self.now)
        self.upload.assert_not_called()
        self.assertEqual(self.wall.call_args.kwargs['attachments'], '')
        self.assertEqual(self.rows()[0]['state'], 'sent')

    def test_custom_confirmation_names_video_and_preserves_it(self):
        vk_custom.callback(self.bot, 'vkcustom', self.arg, self.now)
        with plan.database(self.bot) as db:
            row = dict(db.execute('SELECT * FROM custom_input').fetchone())
        due = self.now + timedelta(days=1)
        vk_custom.propose(self.bot, row, due, self.now)
        self.assertIn('с видео и текстом', self.bot.tg_api.call_args.kwargs['text'])
        self.assertEqual(self.rows(), [])
        vk_custom.callback(self.bot, 'vkconfirm', row['token'] + ':' + str(int(due.timestamp())), self.now)
        self.assertEqual(json.loads(self.rows()[0]['snapshot'])['videos'], ['TELEGRAM_VIDEO'])
        plan.tick(self.bot, due)
        self.assertEqual(self.rows()[0]['state'], 'sent')
        self.wall.assert_called_once()

    def test_preview_shows_video_before_buttons_and_checks_delivery(self):
        self.assertTrue(social_controls.offer_publish(self.bot, 271, 'vk', self.stamp))
        calls = self.bot.tg_api.call_args_list
        self.assertEqual(calls[0].args, ('sendVideo',))
        self.assertEqual(calls[0].kwargs['video'], 'TELEGRAM_VIDEO')
        buttons = [row[0] for row in calls[-1].kwargs['reply_markup']['inline_keyboard']]
        self.assertEqual(sum('видео и текст' in b['text'] for b in buttons), 3)
        self.assertTrue(all(len(b['callback_data'].encode()) <= 64 for b in buttons))
        self.bot.tg_api.reset_mock()
        self.bot.tg_api.return_value = {'ok': False}
        self.assertFalse(social_controls.offer_publish(self.bot, 271, 'vk', self.stamp))
        self.assertEqual(self.bot.tg_api.call_count, 1)

    def test_clip_failure_prevents_partial_post_and_logs_no_download_secret(self):
        self.bot.records[271]['video_clips'] = [{'ref': 'https://example.org/second.mp4'}]
        self.upload.side_effect = ['video-123_456', RuntimeError('https://api.telegram.org/file/botSECRET/video')]
        with patch.object(crosspost, '_log') as log:
            plan.approve(self.bot, 'vknow', self.arg, self.now)
        self.wall.assert_not_called()
        self.assertNotIn('SECRET', str(log.call_args_list))

    def test_existing_crosspost_keeps_its_fallback(self):
        self.upload.side_effect = RuntimeError('unavailable')
        result = crosspost.send_to_vk('Текст', video_urls=['https://example.org/clip.mp4'])
        self.assertTrue(result['ok'])
        self.wall.assert_called_once()


if __name__ == '__main__':
    unittest.main()
