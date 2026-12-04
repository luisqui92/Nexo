"""Real queue admission, worker permissions, lease fencing and retries."""
import asyncio
import importlib.util
import os
from pathlib import Path
import time
import unittest

import accounts

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT=Path(__file__).resolve().parents[1]
AVAILABLE=all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))


@unittest.skipUnless(DSN and AVAILABLE,'Requires PostgreSQL laboratory')
class AIQueue(unittest.IsolatedAsyncioTestCase):
    async def test_queue_and_fencing(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport,AsyncClient
        from nexo_api.app import create_app
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            owner.execute((ROOT/'migrations/postgres/0001_baseline.sql').read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,1,'2026-10-01')",(wid,wid))
            for uid,wid,role in [('m','a','admin'),('u','a','advisor'),('v','a','advisor'),('x','b','advisor')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,%s,%s,'hash','salt',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,uid,role,wid))
                owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)',(accounts.token_hash('token-'+uid),uid,int(time.time())+600))
            for rid,kind,body,wid in [
                ('c','clients',{'id':'c','advisorId':'u'},'a'),
                ('p','properties',{'id':'p','advisorIds':['u']},'a'),
                ('q','properties',{'id':'q','advisorIds':['v']},'a'),
                ('foreign','properties',{'id':'foreign','advisorIds':['x']},'b')]:
                owner.execute('INSERT INTO nexo.records VALUES (%s,%s,%s,%s,%s)',(rid,kind,Jsonb(body),'2026-10-01',wid))
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                if migration.name!='0001_baseline.sql':
                    owner.execute(migration.read_text())
            owner.execute("CREATE ROLE nexo_visit_test LOGIN PASSWORD 'ci-only-visit-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_visit_test')
            owner.execute("CREATE ROLE nexo_worker_test LOGIN PASSWORD 'ci-only-worker-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_ai_worker TO nexo_worker_test')
        try:
            from nexo_api.analysis_worker import claim,finish
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            worker_dsn=make_conninfo(DSN,user='nexo_worker_test',password='ci-only-worker-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/crm/visits'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            def take():
                with psycopg.connect(worker_dsn,autocommit=True) as conn:
                    return claim(conn)
            def complete(job,**kwargs):
                with psycopg.connect(worker_dsn,autocommit=True) as conn:
                    return finish(conn,job,**kwargs)
            def force(sql,params):
                with psycopg.connect(DSN) as owner:
                    owner.execute(sql,params)
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def visit(key):
                    response=await http.post(root,headers={**auth('u'),'Idempotency-Key':key},json={'clientId':'c','propertyId':'p','date':'2026-12-01T10:30','transcript':'Cliente solicita una casa con jardín.'})
                    self.assertEqual(response.status_code,201,response.text)
                    return response.json()['item']['id']
                rid=await visit('qa-ai-visit-key-0001')
                url=root+'/'+rid+'/analysis-jobs'
                self.assertEqual((await http.post(url,headers=auth('x'),json={'revision':1})).status_code,404)
                force("UPDATE nexo.workspaces SET ai_enabled=0 WHERE id=%s",('a',))
                self.assertEqual((await http.post(url,headers=auth('u'),json={'revision':1})).status_code,403)
                force("UPDATE nexo.workspaces SET ai_enabled=1 WHERE id=%s",('a',))
                enqueued=await asyncio.gather(*[http.post(url,headers=auth('u'),json={'revision':1}) for _ in range(2)])
                self.assertEqual(sorted(r.status_code for r in enqueued),[200,202],[r.text for r in enqueued])
                jid=enqueued[0].json()['id']
                self.assertEqual(enqueued[1].json()['id'],jid)
                results=await asyncio.gather(asyncio.to_thread(take),asyncio.to_thread(take))
                jobs=[j for j in results if j is not None]
                self.assertEqual(len(jobs),1)
                first=jobs[0]
                self.assertEqual(first['transcript'],'Cliente solicita una casa con jardín.')
                self.assertEqual(first['attempt'],1)
                self.assertEqual((await http.get(url+'/'+jid,headers=auth('v'))).status_code,404)
                force("UPDATE nexo.ai_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",(jid,))
                second=take()
                self.assertEqual(second['attempt'],2)
                self.assertNotEqual(first['lease'],second['lease'])
                self.assertFalse(complete(first,result={'summary':'Viejo'}))
                self.assertTrue(complete(second,error='temporary'))
                self.assertIsNone(take())
                force("UPDATE nexo.ai_jobs SET available_at=clock_timestamp()-interval '1 second' WHERE id=%s",(jid,))
                third=take()
                self.assertEqual(third['attempt'],3)
                self.assertTrue(complete(third,result={'summary':'Casa con jardín','needs':['Jardín']}))
                self.assertFalse(complete(third,result={'summary':'Duplicado'}))
                state=(await http.get(url+'/'+jid,headers=auth('u'))).json()
                self.assertEqual((state['status'],state['attempts'],state['stale']),('succeeded',3,False))
                self.assertEqual(state['result']['needs'],['Jardín'])
                edited=await http.patch(root+'/'+rid,headers=auth('u'),json={'revision':1,'patch':{'transcript':'Nuevo texto de conversación.'}})
                self.assertEqual(edited.status_code,200,edited.text)
                state=(await http.get(url+'/'+jid,headers=auth('u'))).json()
                self.assertTrue(state['stale'])
                self.assertIsNone(state['result'])
                next_job=await http.post(url,headers=auth('u'),json={'revision':2})
                self.assertEqual(next_job.status_code,202,next_job.text)
                running=take()
                force("UPDATE nexo.workspaces SET ai_enabled=0 WHERE id=%s",('a',))
                self.assertFalse(complete(running,result={'summary':'No autorizado'}))
                state=(await http.get(url+'/'+running['id'],headers=auth('u'))).json()
                self.assertEqual(state['status'],'cancelled')
                force("UPDATE nexo.workspaces SET ai_enabled=1 WHERE id=%s",('a',))
                rid2=await visit('qa-ai-visit-key-0002')
                response=await http.post(root+'/'+rid2+'/analysis-jobs',headers=auth('u'),json={'revision':1})
                self.assertEqual(response.status_code,202,response.text)
                job=take()
                for attempt in (2,3):
                    self.assertTrue(complete(job,error='temporary'))
                    force("UPDATE nexo.ai_jobs SET available_at=clock_timestamp()-interval '1 second' WHERE id=%s",(job['id'],))
                    job=take()
                    self.assertEqual(job['attempt'],attempt)
                self.assertTrue(complete(job,error='temporary'))
                self.assertIsNone(take())
                state=(await http.get(root+'/'+rid2+'/analysis-jobs/'+job['id'],headers=auth('u'))).json()
                self.assertEqual(state['status'],'failed')
                # End-to-end local runner: two independent worker connections
                # consume two jobs and persist results without modifying CRM.
                from nexo_api.worker_runner import run_worker,local_processor
                from threading import Event
                from psycopg.pq import TransactionStatus
                ids=[]
                for index in (3,4):
                    fresh=await visit(f'qa-ai-visit-key-000{index}')
                    fresh_url=root+'/'+fresh+'/analysis-jobs'
                    enqueued=await http.post(fresh_url,headers=auth('u'),json={'revision':1})
                    self.assertEqual(enqueued.status_code,202,enqueued.text)
                    ids.append((fresh_url,enqueued.json()['id']))
                def execute():
                    with psycopg.connect(worker_dsn,autocommit=True) as conn:
                        def process(text):
                            self.assertEqual(conn.info.transaction_status,TransactionStatus.IDLE)
                            return local_processor(text)
                        from contextlib import nullcontext
                        return run_worker(lambda:nullcontext(conn),Event(),database_errors=(psycopg.Error,),processor=process,once=True)
                codes=await asyncio.gather(asyncio.to_thread(execute),asyncio.to_thread(execute))
                self.assertEqual(codes,[0,0])
                for fresh_url,jid in ids:
                    state=(await http.get(fresh_url+'/'+jid,headers=auth('u'))).json()
                    self.assertEqual((state['status'],state['attempts']),('succeeded',1))
                    self.assertTrue(state['result']['summary'].startswith('Prueba local (sin análisis IA): '))
                # All prior processing claims reserve usage, including expired
                # attempts and temporary failures. Never charge duplicate enqueue.
                usage=(await http.get('/api/v2/ai/usage',headers=auth('m'))).json()
                self.assertEqual((usage['attempts'],usage['attemptLimit']), (9,100))
                self.assertEqual((await http.get('/api/v2/ai/usage',headers=auth('u'))).status_code,403)
                self.assertEqual((await http.get('/api/v2/ai/usage')).status_code,401)
                force("INSERT INTO nexo.ai_usage_limits VALUES (%s,%s,%s)",('a',10,1000000))
                pairs=[]
                for index in (5,6):
                    fresh=await visit(f'qa-ai-visit-key-000{index}')
                    fresh_url=root+'/'+fresh+'/analysis-jobs'
                    response=await http.post(fresh_url,headers=auth('u'),json={'revision':1})
                    self.assertEqual(response.status_code,202,response.text)
                    pairs.append((fresh_url,response.json()['id']))
                claimed=await asyncio.gather(asyncio.to_thread(take),asyncio.to_thread(take))
                active=[j for j in claimed if j is not None]
                self.assertEqual(len(active),1)
                self.assertTrue(complete(active[0],result={'summary':'Último intento permitido'}))
                states=[(await http.get(u+'/'+jid,headers=auth('u'))).json() for u,jid in pairs]
                self.assertEqual(sorted(s['status'] for s in states),['failed','succeeded'])
                self.assertEqual(next(s for s in states if s['status']=='failed')['errorCode'],'quota_exhausted')
                usage=(await http.get('/api/v2/ai/usage',headers=auth('m'))).json()
                self.assertEqual((usage['attempts'],usage['attemptLimit']),(10,10))
                # Character quota independently blocks processing.
                force("UPDATE nexo.ai_usage_limits SET monthly_attempts=100,monthly_characters=%s WHERE workspace_id='a'",(usage['characters'],))
                fresh=await visit('qa-ai-visit-key-0007')
                fresh_url=root+'/'+fresh+'/analysis-jobs'
                response=await http.post(fresh_url,headers=auth('u'),json={'revision':1})
                self.assertEqual(response.status_code,202,response.text)
                self.assertIsNone(take())
                state=(await http.get(fresh_url+'/'+response.json()['id'],headers=auth('u'))).json()
                self.assertEqual(state['errorCode'],'quota_exhausted')
                self.assertEqual(state['attempts'],0)
                # A separate workspace is not affected by A's exhausted quota.
                force("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES ('cb','clients',%s,'2026-12-01','b')",(Jsonb({'id':'cb','advisorId':'x'}),))
                response=await http.post(root,headers={**auth('x'),'Idempotency-Key':'qa-ai-tenant-b-0001'},json={'clientId':'cb','propertyId':'foreign','date':'2026-12-01T10:30','transcript':'Cliente solicita un departamento.'})
                self.assertEqual(response.status_code,201,response.text)
                b_url=root+'/'+response.json()['item']['id']+'/analysis-jobs'
                response=await http.post(b_url,headers=auth('x'),json={'revision':1})
                self.assertEqual(response.status_code,202,response.text)
                other=take()
                self.assertIsNotNone(other)
                self.assertTrue(complete(other,result={'summary':'Prueba B'}))
            for restricted,sql in [(dsn,'SELECT * FROM nexo.claim_analysis()'),(worker_dsn,'SELECT * FROM nexo.records'),(worker_dsn,'SELECT * FROM nexo.ai_jobs'),(dsn,'SELECT * FROM nexo.ai_monthly_usage'),(worker_dsn,'SELECT * FROM nexo.ai_attempts')]:
                with psycopg.connect(restricted) as conn:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        with conn.transaction():
                            conn.execute(sql)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_jobs").fetchone()[0],9)
                self.assertEqual(owner.execute("SELECT attempts FROM nexo.ai_monthly_usage WHERE workspace_id='a'").fetchone()[0],10)
                self.assertEqual(owner.execute("SELECT attempts FROM nexo.ai_monthly_usage WHERE workspace_id='b'").fetchone()[0],1)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_attempts").fetchone()[0],11)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_attempts WHERE outcome='expired'").fetchone()[0],1)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_attempts WHERE outcome='claimed'").fetchone()[0],0)
                self.assertIsNone(owner.execute("SELECT body->>'sheet' FROM nexo.records WHERE id=%s",(rid,)).fetchone()[0])
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_worker_test')
                owner.execute('DROP ROLE nexo_provider_worker')
                owner.execute('DROP ROLE nexo_ai_worker')
                owner.execute('DROP ROLE nexo_visit_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_market_public')
                owner.execute('DROP ROLE nexo_crm_reader')
