"""Verify assignment parity, permissions and rollback against real PostgreSQL."""
import importlib.util
import os
from pathlib import Path
import time
import unittest

import accounts

DSN = os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[1]
AVAILABLE = all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))


@unittest.skipUnless(DSN and AVAILABLE,'Requires PostgreSQL laboratory')
class ClientAssignment(unittest.IsolatedAsyncioTestCase):
    async def test_transfer_preserves_authorship_and_rejects_cross_tenant(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport, AsyncClient
        from nexo_api.app import create_app

        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            owner.execute((ROOT/'migrations/postgres/0001_baseline.sql').read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,0,'2026-10-01')",(wid,wid))
            for uid,wid,role in [('manager','a','admin'),('u','a','advisor'),('v','a','advisor'),('foreign','b','advisor')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,'QA',%s,'hash','salt',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,role,wid))
                owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)',(accounts.token_hash('token-'+uid),uid,int(time.time())+600))
            rows=[('c','clients',{'id':'c','name':'Original','advisorId':'u'},'a'),
                  ('p','properties',{'id':'p','advisorIds':['u']},'a'),
                  ('visit','visits',{'id':'visit','clientId':'c','propertyId':'p','advisorId':'u','recordedById':'u','confirmedById':'u'},'a'),
                  ('operation','operations',{'id':'operation','clientId':'c','propertyId':'p','advisorId':'u'},'a'),
                  ('event','events',{'id':'event','clientId':'c','advisorId':'u'},'a'),
                  ('p-other','properties',{'id':'p-other','advisorIds':['foreign']},'b'),
                  ('broken','clients',{'id':'broken','advisorId':'u'},'a'),
                  ('broken-visit','visits',{'id':'broken-visit','clientId':'broken','propertyId':'p-other','advisorId':'u'},'a')]
            for rid,kind,body,wid in rows:
                owner.execute('INSERT INTO nexo.records VALUES (%s,%s,%s,%s,%s)',(rid,kind,Jsonb(body),'2026-10-01',wid))
            for migration in sorted((ROOT/'migrations/postgres').glob('000[2-6]_*.sql')):
                owner.execute(migration.read_text())
            owner.execute("CREATE ROLE nexo_assignment_test LOGIN PASSWORD 'ci-only-assignment-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_assignment_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_assignment_test',password='ci-only-assignment-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True)
            endpoint='/api/v2/crm/clients'
            def auth(uid): return {'Cookie':accounts.COOKIE+'=token-'+uid}
            body={'revision':1,'advisorId':'v'}
            async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def transfer(rid,uid,payload):
                    return await http.post(endpoint+'/'+rid+'/assignment',headers=auth(uid),json=payload)
                self.assertEqual((await transfer('c','u',body)).status_code,403)
                self.assertEqual((await transfer('c','manager',{**body,'advisorId':'foreign'})).status_code,400)
                self.assertEqual((await transfer('broken','manager',body)).status_code,409)
                moved=await transfer('c','manager',body)
                self.assertEqual(moved.status_code,200,moved.text)
                self.assertEqual(moved.json()['transferred'],3)
                self.assertEqual(moved.json()['propertiesGranted'],1)
                self.assertEqual(moved.json()['revision'],2)
                self.assertEqual((await transfer('c','manager',body)).status_code,409)
                self.assertEqual((await http.get(endpoint+'/c',headers=auth('u'))).status_code,404)
                self.assertEqual((await http.get(endpoint+'/c',headers=auth('v'))).status_code,200)
                visit=(await http.get('/api/v2/crm/visits',headers=auth('v'))).json()['items'][0]
                self.assertEqual((visit['advisorId'],visit['recordedById'],visit['confirmedById']),('v','u','u'))
                prop=(await http.get('/api/v2/crm/properties',headers=auth('v'))).json()['items'][0]
                self.assertEqual(prop['advisorIds'],['u','v'])
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT body->>'advisorId',revision FROM nexo.records WHERE id='broken-visit'").fetchone(),('u',1))
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE actor_id='manager' AND workspace_id='a'").fetchone()[0],5)
            # Verify inherited login permissions do not bypass the update guard.
            with psycopg.connect(dsn) as reader:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with reader.transaction():
                        reader.execute("SELECT set_config('nexo.workspace_id','a',true),set_config('nexo.user_id','manager',true),set_config('nexo.user_role','admin',true)")
                        reader.execute("UPDATE nexo.records SET body=body || '{\"advisorId\":\"foreign\"}'::jsonb, revision=revision+1 WHERE id='c'")
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_assignment_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
