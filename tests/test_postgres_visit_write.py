"""Visit drafts, authorization, immutable confirmed records, concurrent links."""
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
class VisitWrite(unittest.IsolatedAsyncioTestCase):
    async def test_drafts_and_transfer(self):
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
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,0,'2026-10-01')",(wid,wid))
            for uid,wid,role in [('m','a','admin'),('u','a','advisor'),('v','a','advisor'),('x','b','advisor')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,%s,%s,'hash','salt',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,uid,role,wid))
                owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)',(accounts.token_hash('token-'+uid),uid,int(time.time())+600))
            for rid,kind,body,wid in [
                ('c','clients',{'id':'c','advisorId':'u'},'a'),
                ('p','properties',{'id':'p','advisorIds':['u']},'a'),
                ('q','properties',{'id':'q','advisorIds':['v']},'a'),
                ('foreign','properties',{'id':'foreign','advisorIds':['x']},'b'),
                ('confirmed','visits',{'id':'confirmed','advisorId':'u','clientId':'c','propertyId':'p','status':'Confirmada','sheet':{'summary':'Original'}},'a'),
                ('evidence','visits',{'id':'evidence','advisorId':'u','clientId':'c','propertyId':'p','status':'Borrador','audioId':'audio-old'},'a')]:
                owner.execute('INSERT INTO nexo.records VALUES (%s,%s,%s,%s,%s)',(rid,kind,Jsonb(body),'2026-10-01',wid))
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                if migration.name!='0001_baseline.sql':
                    owner.execute(migration.read_text())
            owner.execute("CREATE ROLE nexo_visit_test LOGIN PASSWORD 'ci-only-visit-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_visit_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/crm/visits'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            data={'clientId':'c','propertyId':'p','date':'2026-12-01T10:30','transcript':'Texto de prueba'}
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def create(uid,payload,key='qa-visit-key-0001'):
                    return await http.post(root,headers={**auth(uid),'Idempotency-Key':key},json=payload)
                async def patch(rid,uid,rev,fields):
                    return await http.patch(root+'/'+rid,headers=auth(uid),json={'revision':rev,'patch':fields})
                for uid in ('v','x'):
                    self.assertEqual((await create(uid,data)).status_code,404)
                self.assertEqual((await create('u',{**data,'propertyId':'foreign'})).status_code,404)
                self.assertEqual((await create('m',{**data,'propertyId':'q'})).status_code,409)
                self.assertEqual((await create('u',{**data,'status':'Confirmada'})).status_code,400)
                self.assertEqual((await create('u',{**data,'date':'2026-02-30T10:00'})).status_code,400)
                results=await asyncio.gather(create('u',data),create('u',data))
                self.assertEqual(sorted(r.status_code for r in results),[200,201],[r.text for r in results])
                self.assertEqual(results[0].json(),results[1].json())
                item=results[0].json()['item'];rid=item['id']
                self.assertEqual((item['recordedById'],item['advisorId'],item['status']),('u','u','Borrador'))
                self.assertEqual((await create('u',{**data,'transcript':'Otro'})).status_code,409)
                self.assertEqual((await patch(rid,'u',1,{'clientId':'other'})).status_code,400)
                self.assertEqual((await patch('confirmed','u',1,{'transcript':'Nuevo'})).status_code,409)
                self.assertEqual((await patch('evidence','u',1,{'transcript':'Nuevo'})).status_code,409)
                updates=await asyncio.gather(patch(rid,'u',1,{'transcript':'Uno'}),patch(rid,'u',1,{'transcript':'Dos'}))
                self.assertEqual(sorted(r.status_code for r in updates),[200,409])
                # Race new visit creation with client transfer. If create wins,
                # transfer moves it; if transfer wins, old advisor cannot create.
                created,transfer=await asyncio.gather(
                    create('u',data,key='qa-visit-key-0002'),
                    http.post('/api/v2/crm/clients/c/assignment',headers=auth('m'),json={'revision':1,'advisorId':'v'}))
                self.assertEqual(transfer.status_code,200,transfer.text)
                self.assertIn(created.status_code,(201,404))
                self.assertEqual((await http.get(root+'/'+rid,headers=auth('u'))).status_code,404)
                moved=(await http.get(root+'/'+rid,headers=auth('v'))).json()
                self.assertEqual((moved['item']['advisorId'],moved['item']['recordedById']),('v','u'))
                self.assertEqual(moved['revision'],3)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.records WHERE kind='visits' AND body->>'advisorId'='u'").fetchone()[0],0)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='update_visit_v2'").fetchone()[0],1)
                self.assertEqual(owner.execute("SELECT body->'sheet' FROM nexo.records WHERE id='confirmed'").fetchone()[0],{'summary':'Original'})
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='create_visit_v2'").fetchone()[0],1+(created.status_code==201))
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_visit_test')
                owner.execute('DROP ROLE nexo_provider_worker')
                owner.execute('DROP ROLE nexo_ai_worker')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_market_public')
                owner.execute('DROP ROLE nexo_crm_reader')
