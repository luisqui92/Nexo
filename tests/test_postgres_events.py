"""Real PostgreSQL agenda integration and concurrent assignment tests."""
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
class Events(unittest.IsolatedAsyncioTestCase):
    async def test_agenda_and_transfer(self):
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
                ('foreign','properties',{'id':'foreign','advisorIds':['x']},'b')]:
                owner.execute('INSERT INTO nexo.records VALUES (%s,%s,%s,%s,%s)',(rid,kind,Jsonb(body),'2026-10-01',wid))
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                if migration.name!='0001_baseline.sql':
                    owner.execute(migration.read_text())
            owner.execute("CREATE ROLE nexo_visit_test LOGIN PASSWORD 'ci-only-visit-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_visit_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/crm/events'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            data={'title':'Llamar al cliente','date':'2026-12-03T09:00','type':'Llamada','status':'Pendiente'}
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def create(uid,payload,key='qa-event-key-00001'):
                    return await http.post(root,headers={**auth(uid),'Idempotency-Key':key},json=payload)
                async def patch(rid,uid,rev,fields):
                    return await http.patch(root+'/'+rid,headers=auth(uid),json={'revision':rev,'patch':fields})
                linked={**data,'clientId':'c','propertyId':'p'}
                for uid in ('v','x'):
                    self.assertEqual((await create(uid,linked)).status_code,404)
                self.assertEqual((await create('u',{**data,'advisorId':'v'})).status_code,403)
                self.assertEqual((await create('m',{**linked,'advisorId':'v'})).status_code,409)
                self.assertEqual((await create('m',{**linked,'propertyId':'q'})).status_code,409)
                self.assertEqual((await create('u',{**data,'propertyId':'foreign'})).status_code,404)
                for bad in ({'date':'2026-02-30T10:00'},{'status':'Inventado'},{'title':''},{'type':'X'}):
                    self.assertEqual((await create('u',{**data,**bad})).status_code,400)
                results=await asyncio.gather(create('u',linked),create('u',linked))
                self.assertEqual(sorted(r.status_code for r in results),[200,201],[r.text for r in results])
                self.assertEqual(results[0].json(),results[1].json())
                rid=results[0].json()['item']['id']
                self.assertEqual((await create('u',{**linked,'title':'Otro'})).status_code,409)
                personal=await create('u',data,'qa-event-key-00002')
                self.assertEqual(personal.status_code,201,personal.text)
                self.assertEqual(personal.json()['item']['advisorId'],'u')
                team=await create('m',data,'qa-event-key-00003')
                self.assertEqual(team.status_code,201,team.text)
                self.assertIsNone(team.json()['item']['advisorId'])
                delegated=await create('m',{**data,'advisorId':'v','propertyId':'q'},'qa-event-key-00004')
                self.assertEqual(delegated.status_code,201,delegated.text)
                self.assertEqual((await patch(rid,'v',1,{'status':'Completada'})).status_code,404)
                self.assertEqual((await patch(rid,'u',1,{'clientId':None})).status_code,400)
                changes=await asyncio.gather(patch(rid,'u',1,{'date':'2026-12-04T10:00'}),patch(rid,'u',1,{'date':'2026-12-05T11:00'}))
                self.assertEqual(sorted(r.status_code for r in changes),[200,409],[r.text for r in changes])
                self.assertEqual((await patch(rid,'u',2,{'status':'Completada'})).status_code,200)
                created,transfer=await asyncio.gather(
                    create('u',linked,'qa-event-key-00005'),
                    http.post('/api/v2/crm/clients/c/assignment',headers=auth('m'),json={'revision':1,'advisorId':'v'}))
                self.assertEqual(transfer.status_code,200,transfer.text)
                self.assertIn(created.status_code,(201,404))
                self.assertEqual((await http.get(root+'/'+rid,headers=auth('u'))).status_code,404)
                moved=(await http.get(root+'/'+rid,headers=auth('v'))).json()
                self.assertEqual((moved['item']['advisorId'],moved['item']['createdById'],moved['item']['status']),('v','u','Completada'))
                self.assertEqual(moved['revision'],4)
                self.assertEqual((await http.get(root+'/'+personal.json()['item']['id'],headers=auth('u'))).status_code,200)
                self.assertEqual((await http.get(root+'/'+team.json()['item']['id'],headers=auth('u'))).status_code,404)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.records WHERE kind='events' AND body->>'clientId'='c' AND body->>'advisorId'='u'").fetchone()[0],0)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='status_event_v2'").fetchone()[0],1)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='create_event_v2'").fetchone()[0],4+(created.status_code==201))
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
