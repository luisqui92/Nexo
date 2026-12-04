"""Real PostgreSQL confirmation, atomic rollback and evidence protection."""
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
class VisitConfirmation(unittest.IsolatedAsyncioTestCase):
    async def test_confirmation_transaction(self):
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
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def create(key):
                    response=await http.post(root,headers={**auth('u'),'Idempotency-Key':key},json={'clientId':'c','propertyId':'p','date':'2026-12-01T10:30','transcript':'Texto'})
                    self.assertEqual(response.status_code,201,response.text)
                    return response.json()['item']['id']
                rid=await create('qa-confirm-key-0001')
                sheet={'summary':'Cliente interesado','needs':['Balcón','Balcón'],'zones':['Centro'],
                       'budget':100000,'currency':'USD','nextStep':'Llamar','followUp':'2026-12-03'}
                payload={'revision':1,'sheet':sheet,'updateClient':True,'createFollowUp':True}
                async def confirm(uid,body,record=rid):
                    return await http.post(root+'/'+record+'/confirm',headers=auth(uid),json=body)
                self.assertEqual((await confirm('v',payload)).status_code,404)
                self.assertEqual((await confirm('x',payload)).status_code,404)
                self.assertEqual((await confirm('u',payload,'evidence')).status_code,409)
                self.assertEqual((await confirm('u',{**payload,'sheet':{**sheet,'followUp':'2026-02-30'}})).status_code,400)
                self.assertEqual((await confirm('u',{**payload,'sheet':{**sheet,'currency':None}})).status_code,400)
                self.assertEqual((await confirm('u',{**payload,'sheet':{**sheet,'needs':[1]}})).status_code,400)
                before=(await http.get('/api/v2/crm/clients/c',headers=auth('u'))).json()
                self.assertEqual(before['revision'],1)
                responses=await asyncio.gather(confirm('u',payload),confirm('u',payload))
                self.assertEqual(sorted(r.status_code for r in responses),[200,409],[r.text for r in responses])
                result=next(r.json() for r in responses if r.status_code==200)
                self.assertEqual(result['item']['sheet'],sheet)
                self.assertEqual((result['item']['confirmedById'],result['revision'],result['clientUpdated']),('u',2,True))
                self.assertTrue(result['eventId'])
                client=(await http.get('/api/v2/crm/clients/c',headers=auth('u'))).json()
                self.assertEqual(client['item']['needs'],['Balcón'])
                self.assertEqual(client['item']['budget'],100000)
                self.assertEqual(client['revision'],2)
                events=(await http.get('/api/v2/crm/events',headers=auth('u'))).json()['items']
                self.assertEqual(len(events),1)
                self.assertEqual((events[0]['id'],events[0]['visitId'],events[0]['date']),(result['eventId'],rid,'2026-12-03T09:00'))
                self.assertEqual((await http.patch(root+'/'+rid,headers=auth('u'),json={'revision':2,'patch':{'transcript':'Alterado'}})).status_code,409)
                another=await create('qa-confirm-key-0002')
                minimal=await confirm('u',{'revision':1,'sheet':{'summary':'Sin actualización'}},another)
                self.assertEqual(minimal.status_code,200,minimal.text)
                self.assertFalse(minimal.json()['clientUpdated'])
                self.assertIsNone(minimal.json()['eventId'])
                transfer=await http.post('/api/v2/crm/clients/c/assignment',headers=auth('m'),json={'revision':2,'advisorId':'v'})
                self.assertEqual(transfer.status_code,200,transfer.text)
                moved=(await http.get(root+'/'+rid,headers=auth('v'))).json()['item']
                self.assertEqual(moved['sheet'],sheet)
                self.assertEqual((moved['advisorId'],moved['confirmedById'],moved['recordedById']),('v','u','u'))
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='confirm_visit_v2'").fetchone()[0],2)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.records WHERE kind='events'").fetchone()[0],1)
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with owner.transaction():
                        owner.execute("UPDATE nexo.records SET body=body||%s WHERE id=%s",(Jsonb({'sheet':{}}),rid))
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
