"""Provider isolation and conservative reservation against PostgreSQL."""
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
class ProviderIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_modes_and_reservations(self):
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
            owner.execute("CREATE ROLE nexo_provider_test LOGIN PASSWORD 'ci-only-provider-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_provider_worker TO nexo_provider_test')
        try:
            from nexo_api.analysis_worker import claim,finish
            from nexo_api.provider_worker import claim_provider,finish_provider
            from nexo_api.simulated_provider import reserve
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            local=make_conninfo(DSN,user='nexo_worker_test',password='ci-only-worker-password')
            paid=make_conninfo(DSN,user='nexo_provider_test',password='ci-only-provider-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/crm/visits'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            def work(dsn,fn,*args,**kwargs):
                with psycopg.connect(dsn,autocommit=True) as conn:
                    return fn(conn,*args,**kwargs)
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def visit(key):
                    r=await http.post(root,headers={**auth('u'),'Idempotency-Key':key},json={'clientId':'c','propertyId':'p','date':'2026-12-01T10:30','transcript':'Cliente solicita una casa con jardín.'})
                    self.assertEqual(r.status_code,201,r.text)
                    return root+'/'+r.json()['item']['id']+'/analysis-jobs'
                url=await visit('qa-provider-visit-0001')
                async def enqueue(url,mode):
                    return await http.post(url,headers=auth('u'),json={'revision':1,'mode':mode})
                self.assertEqual((await enqueue(url,'provider')).status_code,403)
                with psycopg.connect(DSN) as owner:
                    owner.execute("INSERT INTO nexo.ai_provider_plans VALUES ('a',true,'openai','fixture-model',4000,1000,1000,1000000,1000000)")
                real=(await enqueue(url,'provider')).json()['id']
                test=(await enqueue(url,'local_test')).json()['id']
                self.assertNotEqual(real,test)
                self.assertEqual((await enqueue(url,'provider')).json()['id'],real)
                job=work(local,claim)
                self.assertEqual(job['id'],test)
                self.assertIsNone(work(local,claim))
                actual=work(paid,claim_provider)
                self.assertEqual((actual['id'],actual['model'],actual['reservedMicroUSD']),(real,'fixture-model',2000))
                self.assertIsNone(work(local,reserve,actual))
                self.assertFalse(work(local,finish,actual,result={'summary':'fake'}))
                self.assertFalse(work(paid,finish_provider,job,result={'summary':'wrong mode'},input_tokens=1,output_tokens=1))
                self.assertTrue(work(local,finish,job,result={'summary':'local'}))
                with self.assertRaises(psycopg.Error) as err:
                    work(paid,finish_provider,actual,result={'summary':'fixture'},input_tokens=1001,output_tokens=1)
                self.assertEqual(err.exception.sqlstate,'NX400')
                self.assertTrue(work(paid,finish_provider,actual,result={'summary':'Fixture provider'},input_tokens=100,output_tokens=20))
                self.assertFalse(work(paid,finish_provider,actual,result={'summary':'duplicate'},input_tokens=1,output_tokens=1))
                state=(await http.get(url+'/'+real,headers=auth('u'))).json()
                self.assertEqual((state['mode'],state['provider'],state['model'],state['status']),('provider','openai','fixture-model','succeeded'))
                url2=await visit('qa-provider-visit-0002')
                self.assertEqual((await enqueue(url2,'provider')).status_code,202)
                abandoned=work(paid,claim_provider)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.ai_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",(abandoned['id'],))
                self.assertIsNone(work(paid,claim_provider))
                state=(await http.get(url2+'/'+abandoned['id'],headers=auth('u'))).json()
                self.assertEqual((state['status'],state['errorCode'],state['attempts']),('failed','provider_outcome_unknown',1))
                url3=await visit('qa-provider-visit-0003')
                rid3=(await enqueue(url3,'provider')).json()['id']
                self.assertIsNone(work(paid,claim_provider))
                state=(await http.get(url3+'/'+rid3,headers=auth('u'))).json()
                self.assertEqual((state['errorCode'],state['attempts']),('budget_exhausted',0))
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT reserved,measured FROM nexo.ai_provider_monthly").fetchone(),(4000,120))
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.ai_provider_calls").fetchone()[0],2)
            for restricted,sql in [(local,'SELECT * FROM nexo.claim_provider_analysis()'),(paid,'SELECT * FROM nexo.claim_analysis()'),(paid,'SELECT * FROM nexo.ai_provider_calls'),(dsn,'SELECT * FROM nexo.ai_provider_plans')]:
                with psycopg.connect(restricted) as conn:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        with conn.transaction():
                            conn.execute(sql)
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_provider_test')
                owner.execute('DROP ROLE nexo_provider_worker')
                owner.execute('DROP ROLE nexo_worker_test')
                owner.execute('DROP ROLE nexo_ai_worker')
                owner.execute('DROP ROLE nexo_visit_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_market_public')
                owner.execute('DROP ROLE nexo_crm_reader')
