"""End-to-end ASGI/PG tests against the disposable integration database."""
import importlib.util
import os
from pathlib import Path
import time
import unittest

import accounts

DSN = os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[1]
AVAILABLE = all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))


@unittest.skipUnless(DSN and AVAILABLE, 'Requires PostgreSQL and ASGI integration dependencies')
class PostgresAPI(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_read_and_revocation(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport, AsyncClient
        from nexo_api.app import create_app

        token = 'qa-session-token'
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0], 'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            owner.execute((ROOT/'migrations/postgres/0001_baseline.sql').read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,0,'2026-10-01')", (wid,wid))
            owner.execute("INSERT INTO nexo.users VALUES ('u','qa','QA','advisor','hash','salt',1,'2026-10-01','','','','','','a','agency','0')")
            owner.execute("INSERT INTO nexo.users VALUES ('v','qb','QB','advisor','hash','salt',1,'2026-10-01','','','','','','b','agency','0')")
            owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)', (accounts.token_hash(token),'u',int(time.time())+600))
            owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)', (accounts.token_hash('qa-other-token'),'v',int(time.time())+600))
            for rid, wid, advisor in [('a1','a','u'),('a2','a','other'),('a3','a','u'),('b1','b','v')]:
                owner.execute("INSERT INTO nexo.records VALUES (%s,'clients',%s,'2026-10-01',%s)", (rid,Jsonb({'id':rid,'advisorId':advisor}),wid))
            owner.execute((ROOT/'migrations/postgres/0002_crm_read_rls.sql').read_text())
            owner.execute((ROOT/'migrations/postgres/0003_session_read.sql').read_text())
            owner.execute("CREATE ROLE nexo_api_test LOGIN PASSWORD 'ci-only-api-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_crm_reader TO nexo_api_test')
        try:
            dsn = make_conninfo(DSN,user='nexo_api_test',password='ci-only-api-password')
            app = create_app(postgres_dsn=dsn, pool_max_size=1, pool_timeout=0.5)
            url = '/api/v2/crm/clients'
            auth = {'Cookie':accounts.COOKIE+'='+token}
            async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                self.assertEqual((await client.get('/readyz')).status_code,200)
                self.assertEqual((await client.get(url)).status_code,401)
                self.assertEqual((await client.get(url,headers={'Cookie':accounts.COOKIE+'=forged'})).status_code,401)
                first = await client.get(url+'?limit=1',headers=auth)
                self.assertEqual(first.status_code,200,first.text)
                self.assertEqual([x['id'] for x in first.json()['items']],['a1'])
                self.assertEqual(first.json()['nextCursor'],'a1')
                second = await client.get(url+'?limit=1&after=a1',headers=auth)
                self.assertEqual([x['id'] for x in second.json()['items']],['a3'])
                self.assertIsNone(second.json()['nextCursor'])
                self.assertEqual(first.headers['Cache-Control'],'no-store')
                self.assertEqual((await client.get(url+'?workspaceId=b',headers=auth)).status_code,400)
                self.assertEqual((await client.get(url+'?limit=1&limit=2',headers=auth)).status_code,400)
                self.assertEqual((await client.post(url,headers=auth)).status_code,405)
                # Force reuse of one physical connection by different tenants.
                import asyncio
                other = {'Cookie':accounts.COOKIE+'=qa-other-token'}
                for _ in range(3):
                    a,b = await asyncio.gather(client.get(url,headers=auth),
                                               client.get(url,headers=other))
                    self.assertEqual(a.status_code,200,a.text)
                    self.assertEqual(b.status_code,200,b.text)
                    self.assertEqual([x['id'] for x in a.json()['items']],['a1','a3'])
                    self.assertEqual([x['id'] for x in b.json()['items']],['b1'])
                pool = app.state.pg_pool
                with pool.connection() as conn:
                    pid = conn.execute('SELECT pg_backend_pid()').fetchone()[0]
                    conn.execute("SELECT set_config('nexo.workspace_id','a',false)")
                    # Pool is full: fail within a bounded interval, not an unbounded wait.
                    unavailable = await client.get(url,headers=auth)
                    self.assertEqual(unavailable.status_code,503,unavailable.text)
                    self.assertEqual((await client.get('/healthz')).status_code,200)
                with pool.connection() as conn:
                    self.assertEqual(conn.execute('SELECT pg_backend_pid()').fetchone()[0],pid)
                    self.assertFalse(conn.execute("SELECT current_setting('nexo.workspace_id',true)").fetchone()[0])
                self.assertEqual((await client.get(url,headers=auth)).status_code,200)
                for sql, restore in [
                    ("UPDATE nexo.sessions SET expires=0", "UPDATE nexo.sessions SET expires=2000000000"),
                    ("UPDATE nexo.users SET active=0", "UPDATE nexo.users SET active=1"),
                    ("UPDATE nexo.workspaces SET active=0 WHERE id='a'", "UPDATE nexo.workspaces SET active=1 WHERE id='a'"),
                ]:
                    with psycopg.connect(DSN) as owner:
                        owner.execute(sql)
                    self.assertEqual((await client.get(url,headers=auth)).status_code,401)
                    with psycopg.connect(DSN) as owner:
                        owner.execute(restore)
                with psycopg.connect(DSN) as owner:
                    owner.execute('DELETE FROM nexo.sessions')
                self.assertEqual((await client.get(url,headers=auth)).status_code,401)
            self.assertIsNone(app.state.pg_pool)
            self.assertTrue(pool.closed)
            for table in ('users','sessions','workspaces'):
                with psycopg.connect(dsn) as reader:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        reader.execute('SELECT * FROM nexo.'+table)
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_api_test')
                owner.execute('DROP ROLE nexo_crm_reader')
