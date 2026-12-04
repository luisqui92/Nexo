"""Simulated monetary reservations against real PostgreSQL."""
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
class ProviderBudget(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_reservations(self):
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
            from nexo_api.simulated_provider import reserve,settle,simulate
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            worker_dsn=make_conninfo(DSN,user='nexo_worker_test',password='ci-only-worker-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/crm/visits'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            def work(fn,*args,**kwargs):
                with psycopg.connect(worker_dsn,autocommit=True) as conn:
                    return fn(conn,*args,**kwargs)
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def enqueue(key,uid='u',cid='c',pid='p'):
                    r=await http.post(root,headers={**auth(uid),'Idempotency-Key':key},json={'clientId':cid,'propertyId':pid,'date':'2026-12-01T10:30','transcript':'Cliente solicita una casa con jardín.'})
                    self.assertEqual(r.status_code,201,r.text)
                    r=await http.post(root+'/'+r.json()['item']['id']+'/analysis-jobs',headers=auth(uid),json={'revision':1})
                    self.assertEqual(r.status_code,202,r.text)
                await enqueue('qa-budget-visit-0001')
                await enqueue('qa-budget-visit-0002')
                first,second=work(claim),work(claim)
                self.assertIsNone(work(reserve,first)) # default deny
                with psycopg.connect(DSN) as owner:
                    # 1000 + 1000 units at 1 USD/million units = 2000 microUSD.
                    owner.execute("INSERT INTO nexo.ai_simulated_plans VALUES ('a',2000,1000,1000,1000000,1000000)")
                results=await asyncio.gather(asyncio.to_thread(work,reserve,first),asyncio.to_thread(work,reserve,second))
                self.assertEqual(sum(r is not None for r in results),1)
                job,limits=next((j,r) for j,r in zip((first,second),results) if r is not None)
                self.assertEqual(limits['reservedMicroUSD'],2000)
                self.assertIsNone(work(reserve,job))
                self.assertFalse(work(settle,{**job,'lease':'invalid'},1,1))
                with self.assertRaises(psycopg.Error) as error:
                    work(settle,job,1001,1)
                self.assertEqual(error.exception.sqlstate,'NX400')
                result,i,o=simulate(job['transcript'],limits)
                self.assertTrue(work(settle,job,i,o))
                self.assertFalse(work(settle,job,i,o))
                self.assertTrue(work(finish,job,result=result))
                other=second if job['id']==first['id'] else first
                self.assertIsNone(work(reserve,other)) # measured smaller, no refund
                self.assertTrue(work(finish,other,error='permanent'))
                with psycopg.connect(DSN) as owner:
                    self.assertEqual(owner.execute("SELECT reserved,measured FROM nexo.ai_simulated_monthly WHERE workspace_id='a'").fetchone(),(2000,i+o))
                    owner.execute("UPDATE nexo.ai_simulated_plans SET monthly_budget=4000 WHERE workspace_id='a'")
                await enqueue('qa-budget-visit-0003')
                expired=work(claim)
                self.assertIsNotNone(work(reserve,expired))
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.ai_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",(expired['id'],))
                retry=work(claim)
                self.assertEqual(retry['id'],expired['id'])
                self.assertFalse(work(settle,expired,1,1))
                self.assertIsNone(work(reserve,retry)) # crash still consumes reservation
                self.assertTrue(work(finish,retry,error='permanent'))
                with psycopg.connect(DSN) as owner:
                    owner.execute("INSERT INTO nexo.ai_simulated_plans VALUES ('b',2000,1000,1000,1000000,1000000)")
                    owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES ('cb','clients',%s,'2026-12-01','b')",(Jsonb({'id':'cb','advisorId':'x'}),))
                await enqueue('qa-budget-visit-0004','x','cb','foreign')
                independent=work(claim)
                self.assertIsNotNone(work(reserve,independent))
                self.assertTrue(work(finish,independent,error='permanent'))
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT workspace_id,reserved FROM nexo.ai_simulated_monthly ORDER BY workspace_id").fetchall(),[('a',4000),('b',2000)])
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_simulated_calls").fetchone()[0],3)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_simulated_calls WHERE settled_at IS NULL").fetchone()[0],2)
            for restricted,sql in [(dsn,"SELECT * FROM nexo.reserve_simulated_call('x','y')"),(worker_dsn,'SELECT * FROM nexo.ai_simulated_plans'),(worker_dsn,'SELECT * FROM nexo.ai_simulated_calls')]:
                with psycopg.connect(restricted) as conn:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        with conn.transaction():
                            conn.execute(sql)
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
