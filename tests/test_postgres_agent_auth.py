"""PostgreSQL authentication + CRM read from one database. No external services."""
import importlib.util
import os
from pathlib import Path
import unittest
import accounts

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT=Path(__file__).resolve().parents[1]
AVAILABLE=all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))

@unittest.skipUnless(DSN and AVAILABLE,'Requires disposable PostgreSQL and ASGI')
class PostgresAgentAuth(unittest.IsolatedAsyncioTestCase):
    async def test_login_scope_and_revocation(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport,AsyncClient
        from nexo_api.app import create_app
        password='fixture-password-123'
        digest,salt=accounts.password_values(password)
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            for name in ('0001_baseline.sql','0002_crm_read_rls.sql','0003_session_read.sql','0004_client_write.sql','0005_client_create.sql','0021_agent_auth.sql'):
                owner.execute((ROOT/'migrations/postgres'/name).read_text())
            for wid,kind in [('a','agency'),('b','agency'),('solo','independent')]:
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,%s,1,0,'2026-10-01')",(wid,wid,kind))
            for uid,role,wid,kind in [('ana','advisor','a','agency'),('bruno','advisor','a','agency'),('admin','admin','a','agency'),('other','advisor','b','agency'),('solo','advisor','solo','independent')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,%s,%s,%s,%s,1,'2026-10-01','','','','','',%s,%s,'0')",(uid,uid,uid,role,digest,salt,wid,kind))
            for rid,uid,wid in [('c1','ana','a'),('c2','bruno','a'),('c3','other','b')]:
                owner.execute("INSERT INTO nexo.records VALUES (%s,'clients',%s,'2026-10-01',%s)",(rid,Jsonb({'id':rid,'advisorId':uid}),wid))
            owner.execute("CREATE ROLE nexo_auth_test LOGIN PASSWORD 'ci-auth-only-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_authenticator,nexo_client_writer TO nexo_auth_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_auth_test',password='ci-auth-only-password')
            app=create_app(postgres_dsn=dsn,enable_agent_auth=True,enable_client_writes=True,pool_max_size=2)
            login='/api/v2/auth/agent-login'
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as c:
                for name in ('admin','solo','missing'):
                    r=await c.post(login,json={'username':name,'password':password})
                    self.assertEqual(r.status_code,401,r.text)
                    self.assertNotIn('set-cookie',r.headers)
                r=await c.post(login,json={'username':'ana','password':password},headers={'Origin':'https://other.example'})
                self.assertEqual(r.status_code,403)
                r=await c.post(login,json={'username':'ana','password':'wrong'})
                self.assertEqual(r.status_code,401)
                r=await c.post(login,json={'username':'ana','password':password})
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(r.json()['user'],{'id':'ana','username':'ana','name':'ana','role':'advisor','workspaceId':'a','workspaceKind':'agency'})
                header=r.headers['set-cookie']
                for flag in ('HttpOnly','SameSite=Strict','Secure','Path=/api/v2'):
                    self.assertIn(flag,header)
                auth={'Cookie':header.split(';',1)[0]}
                me='/api/v2/auth/agent-me'
                url='/api/v2/crm/clients'
                self.assertEqual((await c.get(me,headers=auth)).json(),r.json())
                response=await c.get(url,headers=auth)
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual([x['id'] for x in response.json()['items']],['c1'])
                payload={'name':'Cliente de prueba','role':'Comprador','currency':'BOB','phone':'123','notes':'Fixture'}
                write_headers={**auth,'Idempotency-Key':'native-create-fixture-001'}
                created=await c.post(url,headers=write_headers,json=payload)
                self.assertEqual(created.status_code,201,created.text)
                item=created.json()['item']
                self.assertEqual(item['advisorId'],'ana')
                self.assertEqual(item['workspaceId'],'a')
                replay=await c.post(url,headers=write_headers,json=payload)
                self.assertEqual(replay.status_code,200,replay.text)
                self.assertEqual(replay.json(),created.json())
                detail=url+'/'+item['id']
                changed=await c.patch(detail,headers=auth,json={'revision':1,'patch':{'notes':'Actualizado'}})
                self.assertEqual(changed.status_code,200,changed.text)
                self.assertEqual(changed.json()['revision'],2)
                self.assertEqual((await c.patch(detail,headers=auth,json={'revision':1,'patch':{'name':'Obsoleto'}})).status_code,409)
                self.assertEqual((await c.patch(detail,headers=auth,json={'revision':2,'patch':{'advisorId':'bruno'}})).status_code,400)
                self.assertEqual((await c.patch(url+'/c2',headers=auth,json={'revision':1,'patch':{'name':'Ajeno'}})).status_code,404)
                self.assertEqual((await c.get(detail,headers=auth)).json(),changed.json())
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.users SET active=0 WHERE id='ana'")
                self.assertEqual((await c.get(me,headers=auth)).status_code,401)
                self.assertEqual((await c.get(url,headers=auth)).status_code,401)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.users SET active=1 WHERE id='ana'")
                self.assertEqual((await c.post('/api/v2/auth/agent-logout',headers=auth)).status_code,200)
                self.assertEqual((await c.get(url,headers=auth)).status_code,401)
                for _ in range(8):
                    self.assertEqual((await c.post(login,json={'username':'limited','password':'wrong'})).status_code,401)
                self.assertEqual((await c.post(login,json={'username':'limited','password':'wrong'})).status_code,429)
            with psycopg.connect(dsn) as runtime:
                with runtime.transaction():
                    runtime.execute('SET LOCAL ROLE nexo_crm_reader')
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute("SELECT * FROM nexo.agent_login_probe('ana')")
                with runtime.transaction():
                    runtime.execute('SET LOCAL ROLE nexo_authenticator')
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute('SELECT * FROM nexo.users')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_auth_test')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
