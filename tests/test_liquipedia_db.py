import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import liquipedia_db as db
import liquipedia_source as lp
import liquipedia_stats as stats


def sample(wiki, page):
    scoped = {'wiki': wiki, 'pagename': page}
    places = [dict(scoped, placement=str(i), opponentname=team, prizepoolindex=1,
                   prizemoney=payout) for i, (team, payout) in enumerate((('Alpha', 200), ('Beta', 100)), 1)]
    places.append(dict(scoped, placement='', mode='award_individual', opponentname='MVP', prizemoney=50))
    series = dict(scoped, finished=1, winner='2', bestof=3, date='2026-11-29 18:00:00',
                  match2opponents=[{'name': 'Beta', 'score': 0, 'status': 'S', 'placement': 2},
                                   {'name': 'Alpha', 'score': 2, 'status': 'S', 'placement': 1}],
                  match2bracketdata={'type': 'bracket', 'coordinates': {'depth': 0}})
    if wiki == 'apexlegends':
        series['match2opponents'].append({'name': 'Gamma', 'score': 70, 'placement': 3})
        series['match2games'] = [{}, {}, {}]
    return {
        'tournament': [dict(scoped, name='Tournament', participantsnumber=2, prizepool=300,
                            startdate='2026-11-27', enddate='2026-11-29')],
        'placement': places,
        'match': [series],
    }


class OfficialStats(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.http = Mock()
        self.moment = 1796040000.0
        self.source = db.Source(self.folder.name, 'fake-key', self.http, lambda: self.moment)

    def reply(self, data=None, status=200, headers=None):
        return SimpleNamespace(status_code=status, json=lambda: {'result': data}, headers=headers or {})

    def load(self, alias):
        url = stats.TOURNAMENTS[alias][1]
        wiki, title, _ = lp.page_url(url)
        self.data = sample(wiki, title.replace(' ', '_'))
        self.http.get.side_effect = [self.reply(self.data[k]) for k in ('tournament', 'placement', 'match')]
        return url, self.source.get(url)

    def test_all_four_games_tournament_tables_and_drafts(self):
        for alias in stats.TOURNAMENTS:
            with self.subTest(alias=alias):
                url, (record, at, stale) = self.load(alias)
                self.assertFalse(stale)
                self.assertEqual(record['standingsCoverage'], 'complete')
                self.assertEqual([r['participant'] for r in record['standings']], ['Alpha', 'Beta'])
                if alias == 'apex':
                    self.assertEqual(record['apexLobby'], {'games': 3, 'teams': 3})
                    self.assertIsNone(record['finalSeries'])
                else:
                    self.assertEqual(record['finalSeries']['score'], [2, 0])
                body = stats.render_tournament(record, at, draft=True)
                self.assertIn('https://liquipedia.net/', body)
                self.assertIn('CC BY-SA 3.0', body)
                self.assertNotIn('MVP', body)
                bot = SimpleNamespace(add_draft=Mock(return_value=7), tg_send=Mock(), show_draft_preview=Mock())
                stats.save_draft(bot, record, at, stale, 42)
                args = bot.add_draft.call_args
                self.assertTrue(args.kwargs['own'])
                self.assertEqual(args.kwargs['source_url'], lp.page_url(url)[2])
                bot.show_draft_preview.assert_called_once_with(7, 42)

    def test_cache_and_persistent_backoff_preserve_previous_data(self):
        url, first = self.load('r6')
        self.assertEqual(self.source.get(url), first)
        self.assertEqual(self.http.get.call_count, 3)
        self.moment += db.TTL + 1
        self.http.get.side_effect = None
        self.http.get.return_value = self.reply(status=429, headers={'Retry-After': '600'})
        self.assertEqual(self.source.get(url), (*first[:2], True))
        self.assertEqual(self.http.get.call_count, 4)
        self.moment += 301
        reopened = db.Source(self.folder.name, 'fake-key', self.http, lambda: self.moment)
        self.assertEqual(reopened.get(url), (*first[:2], True))
        self.assertEqual(self.http.get.call_count, 4)
        self.assertEqual(reopened.saved(), [first[:2]])

    def test_budget_and_rejected_page_avoid_network(self):
        with self.assertRaises(lp.LiquipediaError):
            self.source.get('https://liquipedia.net/valorant/%5D%5Dextra')
        with db.database(self.source.path) as conn:
            conn.executemany('INSERT INTO requests VALUES (?)', [(self.moment,)] * db.HOURLY_LIMIT)
        with self.assertRaisesRegex(lp.LiquipediaError, 'Часовой лимит'):
            self.source.get(stats.TOURNAMENTS['valorant'][1])
        self.http.get.assert_not_called()

    def test_non_tournament_uses_legacy_but_429_does_not(self):
        bot = SimpleNamespace(DATA_DIR=self.folder.name)
        cached = Mock()
        with patch.object(db, 'source', return_value=self.source), patch.object(lp, 'source', return_value=cached):
            self.http.get.return_value = self.reply([])
            stats.get(bot, 'https://liquipedia.net/counterstrike/Imperial_Female')
            cached.get.assert_called_once()
            self.http.get.return_value = self.reply(status=429)
            with self.assertRaisesRegex(lp.LiquipediaError, '429'):
                stats.get(bot, stats.TOURNAMENTS['r6'][1])
            cached.get.assert_called_once()

    def test_ambiguous_or_unplayed_results_are_not_published(self):
        rows = sample('counterstrike', 'Example')
        regular = rows['match'][0]
        self.assertIsNone(db.played_series(dict(regular, walkover='1')))
        self.assertIsNone(db.played_series(dict(regular, winner='1')))
        self.assertIsNone(db.played_series(dict(regular, finished=0)))
        table = db.positions(rows['placement'], 2)
        self.assertIsNone(db.final_series([regular, regular], table))
        rows['placement'].extend(dict(row, prizepoolindex=4) for row in rows['placement'][:2])
        self.assertEqual(db.positions(rows['placement'], 2), [])
        self.assertFalse(db.full_table([dict(table[0], place='1-3'), table[1]], 2))

    def test_non_owner_cannot_create_drafts(self):
        bot = SimpleNamespace(OWNER_CHAT_ID=42, add_draft=Mock(), tg_send=Mock())
        stats.command(bot, 'draft all', 99)
        bot.add_draft.assert_not_called()
        bot.tg_send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
