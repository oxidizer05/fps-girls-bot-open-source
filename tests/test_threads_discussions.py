"""Bounded spend, resumable reads, neutral poll validation and private delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import sqlite3
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('OPENAI_API_KEY','test')
os.environ['DATA_DIR']=tempfile.mkdtemp(prefix='threads_poll_bot_')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot
import threads_discussions as t
import requests

NOW=datetime(2026,11,7,12,tzinfo=timezone.utc).timestamp()

def post(**values):
    return dict(text='Gaming with strangers: how do you decide who to team up with?',
        post_url='https://www.threads.com/@sample/post/abc123',created_at=datetime.fromtimestamp(NOW-3600,timezone.utc).isoformat(),
        like_count=50,reply_count=6,**values)

def poll(**values):
    p=dict(decision='offer',category='team_communication',region='international',risk='low',
        question='What helps you choose new teammates?',options=['Shared goals','Communication style','Similar schedules','Need more context'],
        source_ids=[0],reason_ru='Есть свежая тема про игру вместе.',bridge_ru='Важно для поиска команды FPS Girls.',
        moderation_ru='Не обобщать по полу, обсуждать личный опыт.')
    p.update(values);return p


class ThreadsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.now=NOW
        self.store=t.Store(self.temp.name,clock=lambda:self.now)
        self.store.enable(True)
        self.bot=NS(DATA_DIR=self.temp.name,OWNER_CHAT_ID=12,client=Mock(),tg_send=Mock(),
                    tg_api=Mock(return_value={'ok':True,'result':{'message_id':9}}))
        self.collector=Mock()
        self.collector.quote.return_value='0.0.440'
        self.collector.start.return_value='RUN1'
        self.collector.read.return_value={'actId':t.ACTOR,'status':'SUCCEEDED'}
        self.collector.items.return_value=[post()]
        self.engine=t.Engine(self.bot,self.store,self.collector)

    def models(self,review=None):
        return patch.object(t,'model_call',side_effect=[poll(),review or {'approve':True,'sensitive':False,'reason_ru':'Проверено: вопрос о выборе команды, без навязывания.'}])

    def test_atomic_budget_never_exceeds_three_dollars(self):
        def reserve(i):
            try:self.store.reserve(str(i),200000);return True
            except t.DiscussionError:return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(reserve,range(40))),15)
        self.assertEqual(self.store.used(),t.CAP)
        self.assertIsNone(self.store.claim())
        self.now=datetime(2026,12,1,0,tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.store.used(),0)
        self.assertIsNotNone(self.store.claim())

    def test_claim_and_restart_preserve_cadence_and_conservative_reserve(self):
        first=self.store.claim();self.assertIsNotNone(first)
        self.assertEqual(self.store.used(),t.ACTOR_RESERVE+2*t.MODEL_RESERVE)
        self.store.update(first['id'],'no_topics')
        restarted=t.Store(self.temp.name,clock=lambda:self.now)
        self.assertIsNone(restarted.claim())
        self.now+=t.INTERVAL
        self.assertIsNotNone(restarted.claim())

    def test_now_bypasses_cadence_without_changing_schedule_setting(self):
        first=self.store.claim();self.store.update(first['id'],'no_topics')
        self.store.enable(False)
        self.now+=1
        with self.models():self.engine.command('now',12)
        self.collector.start.assert_called_once()
        self.assertFalse(self.store.enabled())
        self.assertEqual(self.store.job()['manual'],1)
        self.bot.tg_api.assert_called_once()
        self.assertIsNone(self.store.claim())

    def test_manual_waiting_job_finishes_after_restart_while_auto_is_off(self):
        self.store.enable(False)
        self.collector.read.return_value={'actId':t.ACTOR,'status':'RUNNING'}
        self.engine.tick(manual=True)
        self.assertEqual(self.store.job()['manual'],1)
        self.assertFalse(self.store.enabled())
        self.now+=60
        self.collector.read.return_value={'actId':t.ACTOR,'status':'SUCCEEDED'}
        restarted=t.Store(self.temp.name,clock=lambda:self.now)
        with self.models():t.Engine(self.bot,restarted,self.collector).tick()
        self.collector.start.assert_called_once()
        self.bot.tg_api.assert_called_once()
        self.assertFalse(restarted.enabled())

    def test_now_checks_running_job_without_starting_another_or_reserving_again(self):
        self.collector.read.return_value={'actId':t.ACTOR,'status':'RUNNING'}
        self.engine.tick();used=self.store.used()
        self.engine.tick(manual=True)
        self.collector.start.assert_called_once()
        self.assertEqual(self.store.used(),used)
        self.assertEqual(self.collector.read.call_count,2)

    def test_force_keeps_monthly_limit_and_active_job_guard(self):
        job=self.store.claim()
        self.assertIsNone(self.store.claim(force=True))
        self.store.update(job['id'],'no_topics')
        self.store.reserve('fill',t.CAP-self.store.used())
        self.assertIsNone(self.store.claim(force=True))
        self.engine.tick(manual=True)
        self.collector.start.assert_not_called()

    def test_migration_preserves_old_job_with_manual_default_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'threads_discussions.sqlite3'
            db=sqlite3.connect(path)
            db.execute('CREATE TABLE jobs (id TEXT PRIMARY KEY,at REAL NOT NULL,state TEXT NOT NULL,run_id TEXT,build TEXT,next_poll REAL NOT NULL DEFAULT 0,sources TEXT,detail TEXT)')
            db.execute('INSERT INTO jobs(id,at,state) VALUES (?,?,?)',('old',NOW,'no_topics'))
            db.commit();db.close()
            migrated=t.Store(folder,clock=lambda:NOW)
            self.assertEqual(migrated.job()['id'],'old')
            self.assertEqual(migrated.job()['manual'],0)
            self.assertIsNone(migrated.claim())

    def test_now_is_owner_only_and_manual_recovery_delivers_ready_proposal(self):
        self.engine.command('now',999)
        self.collector.start.assert_not_called()
        self.store.enable(False)
        job=self.store.claim(force=True)
        self.store.save(job['id'],poll(),t.normalise([post()],NOW))
        self.store.update(job['id'],'ready')
        self.engine.tick()
        self.bot.tg_api.assert_called_once()

    def test_manual_editorial_skip_reports_completion_once_without_another_paid_run(self):
        skip=poll(decision='skip',question='',options=[],source_ids=[],reason_ru='Нет подходящей связи с FPS Girls.')
        with patch.object(t,'model_call',return_value=skip) as model:
            self.engine.tick(manual=True)
            used=self.store.used()
            self.engine.tick()
        model.assert_called_once();self.collector.start.assert_called_once()
        self.bot.tg_api.assert_called_once()
        text=self.bot.tg_api.call_args.kwargs['text']
        self.assertIn('подходящая тема для опроса не выбрана',text)
        self.assertIn(skip['reason_ru'],text)
        self.assertEqual(self.bot.tg_api.call_args.kwargs['chat_id'],12)
        self.assertEqual(self.store.used(),used)
        self.assertEqual(self.store.job()['result_notice'],'sent')

    def test_manual_reviewer_rejection_reports_reason_without_offering_question(self):
        with self.models({'approve':False,'sensitive':True,'reason_ru':'Навязывание ответа.'}):
            self.engine.tick(manual=True)
        self.bot.tg_api.assert_called_once()
        self.assertIn('Формулировка не прошла',self.bot.tg_api.call_args.kwargs['text'])
        self.assertIn('Навязывание ответа.',self.bot.tg_api.call_args.kwargs['text'])
        self.assertNotIn('reply_markup',self.bot.tg_api.call_args.kwargs)

    def test_manual_failure_has_final_message_and_unknown_start_is_not_retried(self):
        self.collector.start.side_effect=t.DiscussionError('unknown')
        self.engine.tick(manual=True)
        t.Engine(self.bot,self.store,self.collector).tick()
        self.collector.start.assert_called_once()
        self.bot.tg_api.assert_called_once()
        self.assertIn('Готового опроса нет',self.bot.tg_api.call_args.kwargs['text'])

    def test_completed_old_manual_job_is_reported_after_migration_without_paid_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            db=sqlite3.connect(Path(folder)/'threads_discussions.sqlite3')
            db.execute('CREATE TABLE jobs (id TEXT PRIMARY KEY,at REAL NOT NULL,state TEXT NOT NULL,run_id TEXT,build TEXT,next_poll REAL NOT NULL DEFAULT 0,sources TEXT,detail TEXT,manual INTEGER NOT NULL DEFAULT 0)')
            db.execute('INSERT INTO jobs(id,at,state,manual) VALUES (?,?,?,?)',('old',NOW,'no_topics',1))
            db.commit();db.close()
            migrated=t.Store(folder,clock=lambda:NOW)
            engine=t.Engine(self.bot,migrated,self.collector)
            with patch.object(t,'model_call') as model:
                engine.tick();engine.tick()
            model.assert_not_called();self.collector.start.assert_not_called()
            self.bot.tg_api.assert_called_once()
            self.assertEqual(migrated.used(),0)
            self.assertEqual(migrated.job()['result_notice'],'sent')

    def test_unknown_final_delivery_is_not_resent_after_restart(self):
        job=self.store.claim(force=True);self.store.update(job['id'],'no_topics')
        used=self.store.used();self.bot.tg_api.side_effect=RuntimeError('lost response')
        self.engine.tick()
        t.Engine(self.bot,self.store,self.collector).tick()
        self.bot.tg_api.assert_called_once()
        self.collector.start.assert_not_called()
        self.assertEqual(self.store.used(),used)
        self.assertEqual(self.store.job()['result_notice'],'unknown')

    def test_notice_claim_is_atomic_and_requires_matching_state_and_manual_flag(self):
        job=self.store.claim(force=True);self.store.update(job['id'],'no_topics')
        self.assertFalse(self.store.take_notice(job['id'],'waiting'))
        self.assertTrue(self.store.take_notice(job['id'],'no_topics'))
        self.assertFalse(self.store.take_notice(job['id'],'no_topics'))
        self.store.finish_notice(job['id'],'sent',123)
        self.assertEqual(self.store.job()['result_message_id'],123)

    def test_waiting_and_completed_statuses_are_explained_in_russian(self):
        self.collector.read.return_value={'actId':t.ACTOR,'status':'RUNNING'}
        self.engine.command('now',12)
        self.assertIn('Поиск ещё выполняется',self.bot.tg_send.call_args.args[1])
        job=self.store.job();self.store.update(job['id'],'no_topics')
        self.engine.command('status',12)
        self.assertIn('подходящая тема не выбрана',self.bot.tg_send.call_args.args[1])

    def test_external_trials_are_counted_once(self):
        seed=t.compact({'id':'pilot','at':NOW,'micros':320000})
        one=t.Store(self.temp.name,clock=lambda:self.now,external=seed)
        two=t.Store(self.temp.name,clock=lambda:self.now,external=seed)
        self.assertEqual(one.used(),320000);self.assertEqual(two.used(),320000)

    def test_normalise_requires_fresh_date_and_preserves_unknown_metrics(self):
        raw=post();raw.pop('reply_count');raw['like_count']=30
        self.assertIsNone(t.normalise([raw],NOW)[0]['replies'])
        for change in [{'created_at':None},{'created_at':'2026-11-07T01:00:00'},
                       {'created_at':'2026-11-08T01:00:00Z'},{'created_at':'2026-10-01T01:00:00Z'},
                       {'post_url':'https://localhost/@a/post/b'},{'post_url':'https://www.threads.com@evil.example/@a/post/b'},
                       {'is_reply':True},{'like_count':0,'reply_count':0}]:
            self.assertEqual(t.normalise([dict(post(),**change)],NOW),[],change)
        self.assertEqual(len(t.normalise([post(),post()],NOW)),1)

    def test_poll_limits_sources_language_and_sensitive_category(self):
        sources=t.normalise([post()],NOW)
        self.assertEqual(t.validate(poll(category='eligibility_rules'),sources,[])['risk'],'sensitive')
        ru=poll(region='cis',question='Как выбираете команду?',options=['По целям','По общению','По расписанию','Пока не знаю'])
        self.assertEqual(t.validate(ru,sources,[])['region'],'cis')
        for change in [{'question':'Русский вопрос'}, {'options':['Same','same']}, {'source_ids':[99]},
                       {'question':'Read https://evil.example'}, {'options':['😀'*13,'Other']}, {'region':'unknown'}]:
            with self.assertRaises(t.DiscussionError):t.validate(poll(**change),sources,[])
        with self.assertRaises(t.DiscussionError):t.validate(poll(),sources,['team_communication'])

    def test_one_private_proposal_and_no_second_paid_scan_for_48_hours(self):
        with self.models() as model:
            self.engine.tick();self.engine.tick()
        self.assertEqual(model.call_count,2)
        self.collector.start.assert_called_once()
        self.bot.tg_api.assert_called_once()
        self.assertEqual(self.bot.tg_api.call_args.args,('sendMessage',))
        self.assertEqual(self.bot.tg_api.call_args.kwargs['chat_id'],12)
        self.assertIn('ответы 6',self.bot.tg_api.call_args.kwargs['text'])
        self.assertIn('Содержание ответов не прочитано',self.bot.tg_api.call_args.kwargs['text'])

    def test_editorial_rejection_and_empty_search_produce_no_offer(self):
        with self.models({'approve':False,'sensitive':True,'reason_ru':'Варианты навязывают отношение к группе.'}):
            self.engine.tick()
        self.assertEqual(self.store.job()['state'],'review_rejected')
        self.bot.tg_api.assert_not_called()
        self.now+=t.INTERVAL
        self.collector.items.return_value=[]
        with patch.object(t,'model_call') as model:self.engine.tick()
        model.assert_not_called();self.bot.tg_api.assert_not_called()

    def test_unknown_start_is_not_retried_even_after_restart(self):
        self.collector.start.side_effect=t.DiscussionError('unknown')
        self.engine.tick()
        t.Engine(self.bot,self.store,self.collector).tick()
        self.collector.start.assert_called_once()
        self.assertGreater(self.store.used(),0)

    def test_running_run_and_transient_read_error_resume_same_id(self):
        self.collector.read.side_effect=t.DiscussionError('temporary')
        self.engine.tick()
        self.assertEqual(self.store.job()['state'],'waiting')
        self.now+=301
        self.collector.read.side_effect=None
        with self.models():self.engine.tick()
        self.collector.start.assert_called_once()
        self.assertEqual(self.collector.read.call_args.args,('RUN1',))

    def test_analysis_claim_and_delivery_claim_are_atomic(self):
        job=self.store.claim();self.store.update(job['id'],'waiting',run_id='RUN1')
        self.assertTrue(self.store.take_analysis(job['id']))
        self.assertFalse(self.store.take_analysis(job['id']))
        number=self.store.save(job['id'],poll(),t.normalise([post()],NOW))
        self.assertTrue(self.store.take_delivery(number,False))
        self.assertFalse(self.store.take_delivery(number,False))

    def test_stored_proposal_recovers_crash_between_save_and_ready_state(self):
        job=self.store.claim();self.store.update(job['id'],'analysing')
        self.store.save(job['id'],poll(),t.normalise([post()],NOW))
        with patch.object(t,'model_call') as model:self.engine.tick()
        model.assert_not_called();self.collector.start.assert_not_called()
        self.bot.tg_api.assert_called_once()

    def test_schema_uses_actual_source_ids_and_repeated_sources_are_not_reoffered(self):
        self.assertEqual(t.schema([{'id':6}])['properties']['source_ids']['items']['enum'],[6])
        with self.models():self.engine.tick()
        self.now+=t.INTERVAL
        with patch.object(t,'model_call') as model:self.engine.tick()
        model.assert_not_called()
        self.assertEqual(self.bot.tg_api.call_count,1)

    def test_paused_job_finishes_existing_read_without_new_model_or_offer(self):
        job=self.store.claim();self.store.update(job['id'],'waiting',run_id='RUN1')
        self.store.enable(False)
        with patch.object(t,'model_call') as model:self.engine.tick()
        model.assert_not_called();self.bot.tg_api.assert_not_called()
        self.collector.start.assert_not_called()
        self.assertEqual(self.store.job()['state'],'disabled')

    def test_ready_after_restart_is_delivered_but_unknown_delivery_is_not_repeated(self):
        job=self.store.claim();number=self.store.save(job['id'],poll(),t.normalise([post()],NOW))
        self.store.update(job['id'],'ready')
        self.bot.tg_api.side_effect=RuntimeError('connection lost')
        self.engine.tick();self.engine.tick()
        self.bot.tg_api.assert_called_once()
        self.assertEqual(self.store.proposal(number)['state'],'delivery_unknown')
        self.bot.tg_api.side_effect=None
        self.engine.deliver(number,explicit=True)
        self.assertEqual(self.bot.tg_api.call_count,2)

    def test_owner_controls_and_manual_package_never_write_to_threads(self):
        job=self.store.claim();number=self.store.save(job['id'],poll(),t.normalise([post()],NOW))
        self.engine.command('off',999)
        self.assertTrue(self.store.enabled())
        self.engine.command('off',12)
        self.assertFalse(self.store.enabled())
        self.engine.callback('tidea',str(number))
        self.assertTrue(all(c.args[0]=='sendMessage' for c in self.bot.tg_api.call_args_list))
        self.collector.start.assert_not_called()
        with patch.object(bot,'tg_api'),patch.object(t,'runtime') as runtime:
            bot.handle_callback({'from':{'id':-1},'data':'tidea:1'})
            runtime.assert_not_called()

    def test_collector_timeout_never_retries_post_and_hides_secret(self):
        session=Mock();session.request.side_effect=requests.Timeout('SECRET')
        collector=t.Collector('SECRET_TOKEN',session)
        with self.assertRaises(t.DiscussionError) as caught:collector.start('0.0.440',['gaming'])
        self.assertNotIn('SECRET',str(caught.exception))
        session.request.assert_called_once()
        self.assertEqual(session.request.call_args.args[0],'POST')
        self.assertEqual(session.request.call_args.kwargs['params']['maxTotalChargeUsd'],'0.08')
        self.assertFalse(session.request.call_args.kwargs['allow_redirects'])
        self.assertEqual(session.request.call_args.kwargs['json']['mode'],'search')

    def test_quote_checks_reviewed_build_and_new_platform_charges(self):
        price={'startedAt':'2020-01-01T00:00:00Z','pricingModel':'PAY_PER_EVENT','pricingPerEvent':{'actorChargeEvents':{
            'apify-actor-start':{'eventPriceUsd':0.02},'apify-default-dataset-item':{'eventPriceUsd':0.0025}}}}
        collector=t.Collector('test')
        with patch.object(collector,'call',return_value={'data':{'pricingInfos':[price]}}) as call:
            self.assertEqual(collector.quote(),t.BUILD)
            call.assert_called_once()
        price['isPPEPlatformUsagePaidByUser']=True
        with patch.object(collector,'call',return_value={'data':{'pricingInfos':[price]}}) as call:
            with self.assertRaises(t.DiscussionError):collector.quote()
            call.assert_called_once()

    def test_model_request_is_small_no_tools_and_no_automatic_retry(self):
        client=Mock()
        client.with_options.return_value.responses.create.return_value=NS(status='completed',output=[],output_text='{}',usage=NS(input_tokens=500,output_tokens=2))
        self.assertEqual(t.model_call(client,t.RULES,{},t.schema(),'test',1000),{})
        self.assertEqual(client.with_options.call_args.kwargs['max_retries'],0)
        args=client.with_options.return_value.responses.create.call_args.kwargs
        self.assertNotIn('tools',args);self.assertEqual(args['reasoning'],{'effort':'none'})
        self.assertFalse(args['store'])
        with self.assertRaises(t.DiscussionError):t.model_call(client,t.RULES,{'body':'x'*30000},t.schema(),'test',1000)


if __name__=='__main__':unittest.main()
