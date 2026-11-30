"""Statistics coverage and durable change notifications, without network or sends."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liquipedia_source as lp
import liquipedia_stats as stats
import liquipedia_monitor as mon

URL = mon.DEFAULTS[1]


class StatisticsTests(unittest.TestCase):
    def test_normalization_keeps_rendered_places_and_drops_scores(self):
        result = stats.normalize({'teamCount': 2, 'standings': [
            {'place':'1','participant':'A','usdPrize':100,'score':[99,99]},
            {'place':'2','participant':'B','usdPrize':0}],
            'results':[{'tournament':'Event','date':'2026-01-01','place':'1st','prizeUsd':100,'score':'99:99'}],
            'totalWinningsUsd':100})
        self.assertEqual(result['standingsCoverage'], 'complete')
        self.assertNotIn('score',json.dumps(result))
        self.assertEqual(result['standings'][1]['usdPrize'],0)

    def test_partial_missing_and_invalid_values_do_not_become_zero(self):
        result=stats.normalize({'teamCount':10,'standings':[{'place':'1','participant':'A','usdPrize':float('nan')}],
                                'totalWinningsUsd':True})
        self.assertEqual(result['standingsCoverage'],'partial')
        self.assertIsNone(result['standings'][0]['usdPrize'])
        self.assertIsNone(result['totalWinningsUsd'])
        self.assertEqual(stats.normalize({})['standingsCoverage'],'unavailable')

    def test_report_discloses_scope_and_prize_mismatch(self):
        record={'name':'Test','pageUrl':URL,'prizePoolUsd':100}
        record.update(stats.normalize({'teamCount':2,'standings':[{'place':'1','participant':'A','usdPrize':90}]}))
        text=stats.render(record,1794400000)
        self.assertIn('Полнота таблицы не подтверждена',text)
        self.assertIn('Сумма выплат отличается',text)
        self.assertIn('win rate',text)
        empty=stats.render({'name':'Test','pageUrl':URL},1794400000)
        self.assertIn('не нулевой результат',empty)

    def test_volatile_times_and_table_order_are_not_changes(self):
        a={'scrapedAt':'a','standings':[{'place':'1','participant':'A'},{'place':'2','participant':'B'}]}
        b={'scrapedAt':'b','standings':list(reversed(a['standings']))}
        self.assertEqual(mon.projection(a),mon.projection(b))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.now=1794400000
        self.bot=SimpleNamespace(DATA_DIR=self.temp.name,OWNER_CHAT_ID=12,tg_send=Mock(return_value=[9]))
        self.monitor=mon.Monitor(self.bot,clock=lambda:self.now)
        self.adapter=Mock()
        self.record={'name':'Tournament','pageTitle':'Event','pageUrl':URL,'wiki':'valorant','prizePoolUsd':100,
                     'standings':[{'place':'1','participant':'A','usdPrize':100}], 'standingsCoverage':'complete'}
        self.adapter.get.side_effect=lambda *a,**kw:(dict(self.record),self.now,False)
        self.patch=patch.object(lp,'source',return_value=self.adapter);self.patch.start();self.addCleanup(self.patch.stop)
        self.monitor.add(URL);self.monitor.enable()

    def test_baseline_is_silent_unchanged_does_not_notify_after_restart(self):
        self.monitor.tick();self.bot.tg_send.assert_not_called()
        self.now+=mon.INTERVAL+1
        mon.Monitor(self.bot,clock=lambda:self.now).tick()
        self.assertEqual(self.adapter.get.call_count,2)
        self.bot.tg_send.assert_not_called()
        self.assertEqual(self.monitor.changes(),'Изменений после базовой проверки пока нет.')

    def test_change_sends_once_and_survives_restart(self):
        self.monitor.tick();self.now+=mon.INTERVAL+1
        self.record['prizePoolUsd']=200
        self.monitor.tick()
        self.assertEqual(self.bot.tg_send.call_count,1)
        self.assertEqual(self.bot.tg_send.call_args.args[0],12)
        self.assertIn('Было: 100',self.bot.tg_send.call_args.args[1])
        self.assertIn('не подтверждённый трансфер',self.bot.tg_send.call_args.args[1])
        mon.Monitor(self.bot,clock=lambda:self.now).tick()
        self.assertEqual(self.bot.tg_send.call_count,1)
        self.assertIn('Стало: 200',self.monitor.changes())

    def test_stale_or_missing_table_does_not_erase_baseline(self):
        self.monitor.tick()
        with mon.database(self.monitor.path) as db:
            previous=db.execute('SELECT baseline FROM watches').fetchone()['baseline']
        for stale in (True,False):
            self.now+=mon.INTERVAL+1
            self.adapter.get.side_effect=lambda *a,**kw: (dict(self.record,standings=[]),self.now,stale)
            self.monitor.tick()
            with mon.database(self.monitor.path) as db:
                row=db.execute('SELECT baseline,error FROM watches').fetchone()
            self.assertEqual(row['baseline'],previous);self.assertTrue(row['error'])
        self.bot.tg_send.assert_not_called()

    def test_unknown_delivery_is_not_retried_and_is_in_history(self):
        self.monitor.tick();self.now+=mon.INTERVAL+1
        self.record['prizePoolUsd']=200
        self.bot.tg_send.side_effect=RuntimeError('unknown')
        self.monitor.tick();self.now+=mon.INTERVAL+1;self.monitor.tick()
        self.assertEqual(self.bot.tg_send.call_count,1)
        self.assertIn('200',self.monitor.changes())
        with mon.database(self.monitor.path) as db:
            self.assertEqual(db.execute('SELECT delivery FROM changes').fetchone()['delivery'],'uncertain')

    def test_disabled_expired_and_removed_watches_make_no_requests(self):
        self.monitor.disable();self.monitor.tick();self.adapter.get.assert_not_called()
        self.monitor.enable();self.now+=mon.PILOT+1
        self.monitor.tick();self.adapter.get.assert_not_called()
        with self.assertRaises(lp.LiquipediaError):self.monitor.enable()

    def test_off_during_network_call_does_not_send_or_commit_a_change(self):
        self.monitor.tick();self.now+=mon.INTERVAL+1
        self.record['prizePoolUsd']=200
        def stop(*a,**kw):
            self.monitor.disable()
            return self.record,self.now,False
        self.adapter.get.side_effect=stop
        self.monitor.tick()
        self.bot.tg_send.assert_not_called()
        self.assertNotIn('200',self.monitor.changes())

    def test_duplicate_add_remove_readd_and_limit(self):
        self.assertEqual(self.monitor.add(URL),1)
        with mon.database(self.monitor.path) as db:db.execute('UPDATE watches SET active=0')
        self.assertEqual(self.monitor.add(URL),1)
        for i in range(4):self.monitor.add('https://liquipedia.net/valorant/Team_'+str(i))
        with self.assertRaises(lp.LiquipediaError):self.monitor.add('https://liquipedia.net/valorant/Extra')

    def test_other_users_cannot_manage_monitoring(self):
        mon.command(self.bot,'off',999)
        self.bot.tg_send.assert_not_called()


if __name__=='__main__':unittest.main()
