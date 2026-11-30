"""Live-observed Pixelated Pulse schema, independent receipt and restart safety."""
from contextlib import closing
from decimal import Decimal
import copy
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
os.environ.setdefault('OPENAI_API_KEY','test')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import apify_x
import social_api
import requests

TEXT='CS2 registration is open.\n\nSource: https://example.org/cup'
ENV={'X_PUBLISH_PROVIDER':'apify','APIFY_TOKEN':'secret-apify','X_AUTH_TOKEN':'secret-cookie'}
ITEM={'url':'https://x.com/i/web/status/789'}
WRITER={'run_id':'run123','cost_usd':'0.0026','started_at':'2026-11-04T16:16:58Z','finished_at':'2026-11-04T16:17:35Z'}
POST={'id':'789','url':'https://x.com/FPS_Girls_/status/789','text':TEXT.replace('https://example.org/cup','https://t.co/abc'),
      'createdAt':'Wed Nov 04 16:17:29 +0000 2026','isRetweet':False,'isReply':False,
      'author':{'id':'1110988653289975811','userName':'FPS_Girls_'},
      'entities':{'urls':[{'url':'https://t.co/abc','expanded_url':'https://example.org/cup'}]}}
PRICE={'data':{'pricingInfos':[{'startedAt':'2020-01-01T00:00:00Z','pricingModel':'FREE'}]}}
EVENTS={'list-query':{'eventTieredPricingUsd':{'FREE':{'tieredEventPriceUsd':0.016}}},'get-tweet-query':{}}
for word in ('one','two','three','four','five'):
    EVENTS['dataset-item-tier-'+word]={'eventTieredPricingUsd':{'FREE':{'tieredEventPriceUsd':0.0004}}}
READ_PRICE={'data':{'pricingInfos':[{'startedAt':'2020-01-01T00:00:00Z','pricingModel':'PAY_PER_EVENT',
            'minimalMaxTotalChargeUsd':0.02,'pricingPerEvent':{'actorChargeEvents':EVENTS}}]}}


def response(data,status=200):
    value=Mock(status_code=status)
    value.json.return_value=data
    return value


def run(actor,**extra):
    return {'data':{'actId':actor,'status':'SUCCEEDED','defaultDatasetId':'dataset1',
                   'startedAt':WRITER['started_at'],'finishedAt':WRITER['finished_at'],'usageTotalUsd':0.0026,**extra}}


class ActorTests(unittest.TestCase):
    def setUp(self):
        self.session=Mock()
        self.actor=apify_x.ApifyX(dict(ENV),self.session)

    def test_price_guard_and_public_request(self):
        self.session.request.return_value=response(PRICE)
        self.assertEqual(self.actor.quote(),Decimal('0.02'))
        self.assertEqual(self.session.request.call_args.kwargs['headers'],{})
        changed=copy.deepcopy(PRICE)
        changed['data']['pricingInfos'][0]['pricingModel']='PAY_PER_EVENT'
        self.session.request.return_value=response(changed)
        with self.assertRaises(apify_x.PriceChanged): self.actor.quote()

    def test_browser_input_and_caps(self):
        self.session.request.return_value=response({'data':{'id':'run123'}})
        self.assertEqual(self.actor.start(TEXT),'run123')
        call=self.session.request.call_args
        self.assertEqual(call.kwargs['json'],{'postingMethod':'browser','tweetText':TEXT,'twitterAuthToken':'secret-cookie'})
        self.assertEqual(call.kwargs['params']['build'],'1.0.5')
        self.assertEqual(call.kwargs['params']['maxTotalChargeUsd'],'0.02')
        self.assertEqual(call.kwargs['params']['restartOnError'],'false')
        self.assertFalse(call.kwargs['allow_redirects'])
        self.assertNotIn('secret',call.args[1])

    def test_pause_and_timeout_no_retries_or_secret_leak(self):
        self.actor.env['X_APIFY_PAUSED']='true'
        with self.assertRaises(apify_x.ApifyError): self.actor.start(TEXT)
        self.session.request.assert_not_called()
        self.actor.env['X_APIFY_PAUSED']='false'
        self.session.request.side_effect=requests.Timeout('secret-cookie')
        with self.assertRaises(apify_x.ApifyError) as error: self.actor.start(TEXT)
        self.assertNotIn('secret',str(error.exception))
        self.assertEqual(self.session.request.call_count,1)

    def test_browser_report_always_requires_readback(self):
        self.session.request.side_effect=[response(run(apify_x.ACTOR)),response([
            {'success':True,'method':'browser','tweetText':TEXT}])]
        with self.assertRaises(apify_x.NeedsVerification) as pending: self.actor.result('run123',TEXT)
        self.assertEqual(pending.exception.writer['cost_usd'],'0.0026')
        self.assertEqual(pending.exception.writer['started_at'],WRITER['started_at'])

    def test_foreign_or_failed_run_cannot_confirm(self):
        for value in (run('foreign'),run(apify_x.ACTOR,status='FAILED')):
            self.session.request.side_effect=[response(value)]
            with self.assertRaises(apify_x.ApifyError): self.actor.result('run123',TEXT)
        self.assertTrue(all(call.args[0]=='GET' for call in self.session.request.call_args_list))

    def test_reader_input_has_no_cookie_and_is_capped(self):
        self.session.request.side_effect=[response(READ_PRICE),response({'data':{'id':'verify123'}})]
        self.assertEqual(self.actor.start_verification(WRITER),'verify123')
        call=self.session.request.call_args
        self.assertEqual(call.kwargs['json'],{'searchTerms':['from:FPS_Girls_ since:2026-11-04'],'sort':'Latest','maxItems':5})
        self.assertNotIn('secret-cookie',str(call))
        self.assertEqual(call.kwargs['params']['memory'],256)

    def test_read_price_increase_stops_before_start(self):
        changed=copy.deepcopy(READ_PRICE)
        changed['data']['pricingInfos'][0]['pricingPerEvent']['actorChargeEvents']['list-query']['eventTieredPricingUsd']['FREE']['tieredEventPriceUsd']=1
        self.session.request.return_value=response(changed)
        with self.assertRaises(apify_x.ApifyError): self.actor.start_verification(WRITER)
        self.assertEqual(self.session.request.call_count,1)

    def test_receipt_requires_author_time_text_and_expanded_url(self):
        self.session.request.side_effect=[response(run(apify_x.READER,usageTotalUsd=0.016)),response([POST])]
        self.assertEqual(self.actor.verification_result('verify123',TEXT,WRITER),{'url':POST['url'],'cost_usd':'0.016'})
        mutations=[{'author':{'id':'wrong','userName':'FPS_Girls_'}},
                   {'author':{'id':apify_x.EXPECTED_USER_ID,'userName':'other'}},
                   {'createdAt':'Wed Nov 04 15:00:00 +0000 2026'},
                   {'entities':{'urls':[{'url':'https://t.co/abc','expanded_url':'https://evil.example'}]}},
                   {'isRetweet':True},{'url':'https://evil.example/789'},{'text':'different'}]
        for change in mutations:
            self.session.request.side_effect=[response(run(apify_x.READER)),response([{**copy.deepcopy(POST),**change}])]
            with self.assertRaises(apify_x.ApifyError): self.actor.verification_result('verify123',TEXT,WRITER)
        self.session.request.side_effect=[response(run(apify_x.READER)),response([POST,POST])]
        with self.assertRaises(apify_x.ApifyError): self.actor.verification_result('verify123',TEXT,WRITER)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env=dict(ENV)
        self.client=social_api.SocialAPI(self.temp.name,env=self.env,session=Mock())
        factory=patch.object(apify_x,'ApifyX')
        self.actor=factory.start().return_value
        self.addCleanup(factory.stop)
        self.actor.start.return_value='run123'
        self.actor.result.side_effect=apify_x.NeedsVerification(WRITER)
        self.actor.start_verification.return_value='verify123'
        self.actor.verification_result.return_value={'url':POST['url'],'cost_usd':'0.016'}

    def test_two_jobs_reserve_before_write_and_repeat_is_free(self):
        self.assertEqual(self.client.publish('x',1,TEXT),POST['url'])
        self.actor.start.assert_called_once()
        self.actor.start_verification.assert_called_once_with(WRITER)
        with closing(sqlite3.connect(self.client.path)) as db:
            self.assertEqual(db.execute('SELECT sum(cost) FROM budget').fetchone()[0],42000)
        self.assertEqual(self.client.publish('x',1,TEXT),POST['url'])
        self.assertEqual(self.actor.verification_result.call_count,1)
        self.assertIn('0.016',self.client.status())

    def test_resume_readback_after_restart_and_provider_switch(self):
        self.actor.verification_result.side_effect=apify_x.StillRunning('pending')
        with self.assertRaises(social_api.SocialAPIError): self.client.publish('x',1,TEXT)
        self.actor.verification_result.side_effect=None
        self.env['X_PUBLISH_PROVIDER']='official'
        recovered=social_api.SocialAPI(self.temp.name,env=self.env,session=Mock())
        self.assertEqual(recovered.publish('x',1,TEXT),POST['url'])
        self.actor.start.assert_called_once()
        self.actor.start_verification.assert_called_once()

    def test_lost_reader_start_never_restarts_either_job(self):
        self.actor.start_verification.side_effect=apify_x.ApifyError('unknown')
        for _ in range(2):
            with self.assertRaises(social_api.SocialAPIError): self.client.publish('x',1,TEXT)
        self.actor.start.assert_called_once()
        self.actor.start_verification.assert_called_once()

    def test_external_trial_spend_is_reserved_only_once_across_restarts(self):
        self.env['X_API_EXTERNAL_SPEND']='{"id":"trial-20261104","usd":"0.04","at":"2026-11-04T00:00:00Z"}'
        self.client.status()
        self.client.status()
        recovered=social_api.SocialAPI(self.temp.name,env=self.env,session=Mock())
        recovered.status()
        with closing(sqlite3.connect(self.client.path)) as db:
            self.assertEqual(db.execute('SELECT sum(cost) FROM budget').fetchone()[0],40000)
        self.client.publish('x',1,TEXT)
        with closing(sqlite3.connect(self.client.path)) as db:
            self.assertEqual(db.execute('SELECT sum(cost) FROM budget').fetchone()[0],82000)

    def test_invalid_previous_spend_stops_paid_requests(self):
        self.env['X_API_EXTERNAL_SPEND']='{"id":"trial","usd":"NaN","at":"2026-11-04T00:00:00Z"}'
        with self.assertRaises(social_api.SocialAPIError):
            self.client.publish('x',1,TEXT)
        self.actor.start.assert_not_called()

    def test_full_cost_reserved_or_no_post(self):
        with closing(self.client._db()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self.client._reserve(db,4970000)
        with self.assertRaises(social_api.SocialAPIError): self.client.publish('x',1,TEXT)
        self.actor.start.assert_not_called()


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = dict(ENV)
        self.client = social_api.SocialAPI(self.temp.name, env=self.env, session=Mock())
        self.factory = patch.object(apify_x, 'ApifyX')
        self.actor = self.factory.start().return_value
        self.addCleanup(self.factory.stop)
        self.actor.quote.return_value = Decimal('0.00521')
        self.actor.start.return_value = 'run123'
        self.actor.result.return_value = {'url': ITEM['url'], 'cost_usd': '0.00521', 'run_id': 'run123'}

    def used(self):
        with closing(sqlite3.connect(self.client.path)) as db:
            return db.execute('SELECT coalesce(sum(cost),0) FROM budget').fetchone()[0]

    def test_apify_success_shared_dedup_and_manual_switch_never_post_twice(self):
        self.assertEqual(self.client.publish('x', 1, TEXT), ITEM['url'])
        self.assertEqual(self.used(), 42000)
        self.env['X_PUBLISH_PROVIDER'] = 'official'
        self.assertEqual(self.client.publish('x', 1, TEXT), ITEM['url'])
        self.actor.start.assert_called_once_with(TEXT)
        self.assertEqual(self.used(), 42000)
        self.assertIn('0.00521', self.client.status() if self.env.update(X_PUBLISH_PROVIDER='apify') is None else '')

    def test_in_progress_run_resumes_after_restart_and_provider_switch(self):
        self.actor.result.side_effect = apify_x.StillRunning('ещё выполняется')
        with self.assertRaisesRegex(social_api.SocialAPIError, 'выполняется'):
            self.client.publish('x', 1, TEXT)
        self.env['X_PUBLISH_PROVIDER'] = 'official'
        self.actor.result.side_effect = None
        recovered = social_api.SocialAPI(self.temp.name, env=self.env, session=Mock())
        self.assertEqual(recovered.publish('x', 1, TEXT), ITEM['url'])
        self.actor.start.assert_called_once()
        self.actor.result.assert_called_with('run123', TEXT)
        self.assertEqual(self.used(), 43000)

    def test_start_timeout_never_falls_back_or_restarts_without_run_id(self):
        self.actor.start.side_effect = apify_x.ApifyError('unknown')
        with self.assertRaises(social_api.SocialAPIError):
            self.client.publish('x', 1, TEXT)
        self.env['X_PUBLISH_PROVIDER'] = 'official'
        with self.assertRaisesRegex(social_api.SocialAPIError, 'повтор заблокирован'):
            self.client.publish('x', 1, TEXT)
        self.actor.start.assert_called_once()
        self.client.session.request.assert_not_called()

    def test_known_run_failure_only_reads_original_and_never_starts_again(self):
        self.actor.result.side_effect = apify_x.ApifyError('unknown')
        for _ in range(2):
            with self.assertRaises(social_api.SocialAPIError):
                self.client.publish('x', 1, TEXT)
        self.actor.start.assert_called_once()
        self.assertEqual(self.actor.result.call_count, 2)

    def test_preflight_expensive_falls_back_only_before_run_start(self):
        self.actor.quote.side_effect = apify_x.PriceChanged('expensive')
        self.env.update({'X_API_KEY': 'key', 'X_API_SECRET': 'secret', 'X_ACCESS_TOKEN': 'token',
                         'X_ACCESS_TOKEN_SECRET': 'token-secret', 'X_BILLING_LIMIT_CONFIRMED': 'true'})
        with patch.object(self.client.__class__, '_identity', return_value={'id': '123'}), \
             patch.object(self.client.__class__, '_request', return_value={'data': {'id': '789'}}):
            self.assertTrue(self.client.publish('x', 1, TEXT).endswith('/789'))
        self.actor.start.assert_not_called()
        self.assertEqual(self.used(), 210000)

    def test_price_above_official_disables_apify_only_for_future_posts(self):
        self.actor.result.return_value = {'url': ITEM['url'], 'cost_usd': '0.25', 'run_id': 'run123'}
        self.assertEqual(self.client.publish('x', 1, TEXT), ITEM['url'])
        # No official credentials: future request stops instead of silently starting another Actor.
        with self.assertRaises(social_api.SocialAPIError):
            self.client.publish('x', 2, TEXT)
        self.actor.start.assert_called_once()

    def test_budget_is_shared_and_protected_before_paid_run_start(self):
        with closing(self.client._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.client._reserve(db, 4_990_000)
        with self.assertRaisesRegex(social_api.SocialAPIError, 'Лимит X'):
            self.client.publish('x', 1, TEXT)
        self.actor.start.assert_not_called()

    def test_confirmed_success_cannot_be_overwritten_by_delayed_failure(self):
        self.client.publish('x', 1, TEXT)
        self.client._finish('x', 1, 'uncertain')
        self.assertEqual(self.client.publish('x', 1, TEXT), ITEM['url'])
        self.actor.start.assert_called_once()



if __name__ == '__main__':
    unittest.main()
