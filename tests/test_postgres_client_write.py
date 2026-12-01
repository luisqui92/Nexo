"""Exercise real PostgreSQL optimistic concurrency and atomic auditing via ASGI."""
import asyncio
import importlib.util
import os
from pathlib import Path
import time
import unittest

import accounts

DSN = os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[1]
AVAILABLE = all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))


@unittest.skipUnless(DSN and AVAILABLE, 'Requires PostgreSQL laboratory')
class ClientWrite(unittest.IsolatedAsyncioTestCase):
    async def test_edit_conflict_audit_and_tenant_scope(self):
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
            for uid,wid in [('u','a'),('v','b'),('w','a')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,'QA','advisor','hash','salt',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,wid))
                owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)',(accounts.token_hash('token-'+uid),uid,int(time.time())+600))
            owner.execute("INSERT INTO nexo.records VALUES ('client-a','clients',%s,'2026-10-01','a')",(Jsonb({'id':'client-a','name':'Original','advisorId':'u','currency':'USD','role':'Comprador'}),))
            for migration in ('0002_crm_read_rls.sql','0003_session_read.sql','0004_client_write.sql','0005_client_create.sql'):
                owner.execute((ROOT/'migrations/postgres'/migration).read_text())
            owner.execute("CREATE ROLE nexo_write_test LOGIN PASSWORD 'ci-only-write-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_write_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_write_test',password='ci-only-write-password')
            app=create_app(postgres_dsn=dsn, enable_client_writes=True, pool_max_size=2)
            url='/api/v2/crm/clients/client-a'
            def auth(uid):
                return {'Cookie':accounts.COOKIE+'=token-'+uid}
            async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                original=await client.get(url,headers=auth('u'))
                self.assertEqual(original.status_code,200,original.text)
                self.assertEqual(original.json()['revision'],1)
                for uid in ('v','w'):
                    self.assertEqual((await client.get(url,headers=auth(uid))).status_code,404)
                    self.assertEqual((await client.patch(url,headers=auth(uid),json={'revision':1,'patch':{'name':'Forbidden'}})).status_code,404)
                self.assertEqual((await client.patch(url,headers=auth('u'),json={'revision':1,'patch':{'advisorId':'w'}})).status_code,400)
                self.assertEqual((await client.patch(url,headers={**auth('u'),'Origin':'https://foreign.example'},json={'revision':1,'patch':{'name':'X'}})).status_code,403)
                self.assertEqual((await client.patch(url,json={'revision':1,'patch':{'name':'X'}})).status_code,401)
                responses=await asyncio.gather(*[client.patch(url,headers=auth('u'),json={'revision':1,'patch':{'name':name}}) for name in ('First','Second')])
                self.assertEqual(sorted(r.status_code for r in responses),[200,409])
                winner=next(r.json() for r in responses if r.status_code==200)
                self.assertEqual(winner['revision'],2)
                self.assertEqual((await client.get(url,headers=auth('u'))).json(),winner)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT action,record_id,workspace_id,actor_id FROM nexo.audit").fetchall(),[('update_client_v2','client-a','a','u')])
                self.assertEqual(owner.execute("SELECT body->>'advisorId',revision FROM nexo.records WHERE id='client-a'").fetchone(),('u',2))
            # Reuse the app in a fresh lifecycle for concurrent creation.
            async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                endpoint = '/api/v2/crm/clients'
                key = 'qa-create-key-0001'
                headers = {**auth('u'),'Idempotency-Key':key}
                data = {'name':'Nuevo','role':'Comprador','currency':'USD'}
                self.assertEqual((await client.post(endpoint,headers=auth('u'),json=data)).status_code,400)
                self.assertEqual((await client.post(endpoint,headers=headers,json={**data,'workspaceId':'b'})).status_code,400)
                self.assertEqual((await client.post(endpoint,headers={**headers,'Origin':'https://foreign.example'},json=data)).status_code,403)
                results = await asyncio.gather(*[client.post(endpoint,headers=headers,json=data) for _ in range(2)])
                self.assertEqual(sorted(r.status_code for r in results),[200,201],[r.text for r in results])
                self.assertEqual(results[0].json(),results[1].json())
                item = results[0].json()['item']
                self.assertEqual((item['workspaceId'],item['advisorId'],item['createdById']),('a','u','u'))
                self.assertEqual((await client.post(endpoint,headers=headers,json={**data,'name':'Otro'})).status_code,409)
                other=await client.post(endpoint,headers={**auth('v'),'Idempotency-Key':key},json=data)
                self.assertEqual(other.status_code,201,other.text)
                self.assertNotEqual(item['id'],other.json()['item']['id'])
                self.assertEqual((await client.get(endpoint+'/'+item['id'],headers=auth('v'))).status_code,404)
                self.assertEqual((await client.post(endpoint,headers={**headers,'Cookie':'nexo_session=forged'},json=data)).status_code,401)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.client_creation_requests').fetchone()[0],2)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='create_client_v2'").fetchone()[0],2)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.records WHERE kind='clients'").fetchone()[0],3)
            # Database-level guard: direct role cannot change protected fields.
            with psycopg.connect(dsn) as conn:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with conn.transaction():
                        conn.execute('SET LOCAL ROLE nexo_client_writer')
                        conn.execute("SELECT set_config('nexo.workspace_id','a',true),set_config('nexo.user_id','u',true),set_config('nexo.user_role','advisor',true)")
                        conn.execute("UPDATE nexo.records SET body=body || '{\"currency\":\"BOB\"}'::jsonb, revision=revision+1 WHERE id='client-a'")
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_write_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
