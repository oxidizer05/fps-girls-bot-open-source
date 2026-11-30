"""No live network, model calls or Telegram messages."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liquipedia_source as lp

URL = 'https://liquipedia.net/counterstrike/Imperial_Female'


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1794400000
        self.http = Mock()
        self.source = lp.Source(self.temp.name, 'secret', http=self.http, clock=lambda: self.now)

    def replies(self, item=None):
        item = item or {'wiki': 'counterstrike', 'requestedTitle': 'Imperial Female',
            'entityType': 'team', 'pageUrl': URL, 'name': 'Imperial Female',
            'matches': [{'score': [99, 99]}], 'participants': ['bad'],
            'teamCount': 8, 'participantCount': 9, 'prizeDistribution': ['bad']}
        self.http.request.side_effect = [Mock(status_code=201, json=lambda: {'data': {
            'id': 'R', 'status': 'SUCCEEDED', 'defaultDatasetId': 'D', 'usageTotalUsd': .003}}),
            Mock(status_code=200, json=lambda: [item])]

    def test_urls_are_restricted_and_normalized(self):
        self.assertEqual(lp.page_url(URL + '#Results')[2], URL)
        self.assertEqual(lp.page_url('https://liquipedia.net/counterstrike/Imperial%20Female')[2], URL)
        for bad in ['http://127.0.0.1/', 'https://liquipedia.net.evil/counterstrike/x',
                    'https://user:pw@liquipedia.net/counterstrike/x',
                    'https://liquipedia.net/counterstrike/Category:Teams',
                    'https://liquipedia.net/counterstrike/Transfers/2025',
                    'https://liquipedia.net/counterstrike/../x',
                    'https://liquipedia.net/counterstrike/x?token=private',
                    'https://liquipedia.net/dota2/x']:
            with self.subTest(bad=bad), self.assertRaises(lp.LiquipediaError):
                lp.page_url(bad)

    def test_bounded_request_excludes_unverified_fields_and_is_cached_after_restart(self):
        self.replies()
        record, at, stale = self.source.get(URL)
        self.assertFalse(stale)
        for field in ['matches', 'participants', 'teamCount', 'participantCount', 'prizeDistribution']:
            self.assertNotIn(field, record)
        first = self.http.request.call_args_list[0]
        self.assertEqual(first.kwargs['params']['maxTotalChargeUsd'], .01)
        self.assertFalse(first.kwargs['json']['includeMatches'])
        self.assertEqual(first.kwargs['json']['maxPagesPerWiki'], 1)
        self.assertNotIn('token=', first.args[1])
        self.http.request.reset_mock()
        again = lp.Source(self.temp.name, 'secret', http=self.http, clock=lambda: self.now).get(URL)
        self.assertEqual(again, (record, at, False))
        self.http.request.assert_not_called()

    def test_uncertain_start_is_not_repeated_and_reserve_survives(self):
        self.http.request.side_effect = lp.requests.Timeout('secret')
        with self.assertRaises(lp.LiquipediaError) as error:
            self.source.get(URL)
        self.assertNotIn('secret', str(error.exception))
        with self.assertRaises(lp.LiquipediaError):
            self.source.get(URL)
        self.assertEqual(self.http.request.call_count, 1)
        with lp.database(self.source.path) as db:
            self.assertEqual(db.execute('SELECT SUM(micros) FROM spend').fetchone()[0], lp.RESERVE)

    def test_statistics_uses_separate_cache_and_rendered_lookups_not_derived_matches(self):
        self.replies()
        self.source.get(URL)
        self.replies({'wiki':'counterstrike','requestedTitle':'Imperial Female','entityType':'team',
                      'pageUrl':URL,'name':'Imperial Female','totalWinningsUsd':100,
                      'results':[{'date':'2026-01-01','tournament':'Event','place':'1st','prizeUsd':100,'score':'99:99'}]})
        self.http.request.reset_mock()
        record,_,_=self.source.get(URL,statistics=True)
        payload=self.http.request.call_args_list[0].kwargs['json']
        self.assertTrue(payload['includeResults']);self.assertTrue(payload['includeStandings'])
        self.assertFalse(payload['includeMatches'])
        self.assertNotIn('score',record['results'][0])
        self.http.request.reset_mock()
        self.assertNotIn('results',self.source.get(URL)[0])
        self.assertEqual(self.source.get(URL,statistics=True)[0]['totalWinningsUsd'],100)
        self.http.request.assert_not_called()

    def test_live_clock_returns_exact_stored_timestamp(self):
        self.replies()
        ticks = iter(range(self.now, self.now + 100))
        self.source.clock = lambda: next(ticks)
        first = self.source.get(URL)
        second = self.source.get(URL)
        self.assertEqual(first, second)
        self.assertEqual(self.http.request.call_count, 2)

    def test_redirected_page_is_also_cached_under_its_canonical_address(self):
        canonical = 'https://liquipedia.net/counterstrike/New_Name'
        self.replies({'wiki':'counterstrike','requestedTitle':'Imperial Female',
            'entityType':'team','pageUrl':canonical,'name':'New Name'})
        first = self.source.get(URL)
        self.assertEqual(self.source.get(canonical), first)
        self.assertEqual(self.http.request.call_count, 2)

    def test_budget_stops_new_calls_and_keeps_cache(self):
        self.replies()
        self.source.get(URL)
        with lp.database(self.source.path) as db:
            db.execute('INSERT INTO spend VALUES(?,NULL,?)', ('external', lp.CAP))
        self.http.request.reset_mock()
        self.assertEqual(self.source.get(URL)[0]['name'], 'Imperial Female')
        with self.assertRaises(lp.LiquipediaError):
            self.source.get('https://liquipedia.net/counterstrike/ZywOo')
        self.http.request.assert_not_called()

    def test_stale_cache_is_returned_and_identified_on_outage(self):
        self.replies()
        self.source.get(URL)
        self.now += lp.TTL + 1
        self.http.request.side_effect = lp.requests.ConnectionError('offline')
        record, at, stale = self.source.get(URL)
        self.assertTrue(stale)
        self.assertIn('обновление не удалось', lp.render(record, at, stale))

    def test_mismatched_or_empty_response_does_not_become_a_card(self):
        self.replies({'wiki': 'counterstrike', 'requestedTitle': 'Wrong', 'entityType': 'team', 'pageUrl': URL})
        with self.assertRaises(lp.LiquipediaError):
            self.source.get(URL)
        with lp.database(self.source.path) as db:
            self.assertIsNone(db.execute('SELECT record FROM pages').fetchone()[0])

    def test_render_distinguishes_dates_keeps_zero_and_does_not_expose_scores(self):
        result = lp.render({'wiki':'counterstrike','name':'Test','entityType':'tournament',
            'pageUrl':URL,'prizePoolUsd':0,'startDate':'2025-01-01','matches':[{'score':[99,99]}]}, self.now)
        self.assertIn('USD: 0', result)
        self.assertIn('Начало турнира: 2025-01-01', result)
        self.assertIn('не подтверждение новой новости', result)
        self.assertIn('CC-BY-SA 3.0', result)
        self.assertNotIn('99', result)

    def test_bot_routes_command_and_uses_api_for_liquipedia_links(self):
        import os
        os.environ.setdefault('BOT_TOKEN', 'test:offline')
        os.environ.setdefault('OPENAI_API_KEY', 'test')
        import fps_girls_bot as bot
        with patch.object(lp, 'command') as command:
            bot.process_message(bot.OWNER_CHAT_ID, '/liqui ' + URL)
            command.assert_called_once_with(bot, URL, bot.OWNER_CHAT_ID)
        adapter = Mock()
        adapter.get.return_value = ({'name':'Imperial Female','wiki':'counterstrike','pageUrl':URL}, self.now, False)
        with patch.object(lp, 'source', return_value=adapter), patch.object(bot.requests, 'get') as html:
            title, body, meta = bot.fetch_page_text(URL)
        self.assertEqual(title, 'Imperial Female')
        self.assertIn('CC-BY-SA 3.0', body)
        self.assertEqual(meta, {})
        html.assert_not_called()

    def test_other_users_cannot_trigger_requests(self):
        bot = SimpleNamespace(OWNER_CHAT_ID=1, tg_send=Mock())
        lp.command(bot, URL, 2)
        bot.tg_send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
