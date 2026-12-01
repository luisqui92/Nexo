"""Real PostgreSQL and ASGI tests for property edits and marketplace protection."""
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
class PropertyWrite(unittest.IsolatedAsyncioTestCase):
    async def test_property_permissions_revision_and_publication_guard(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport,AsyncClient
        from nexo_api.app import create_app

        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            owner.execute((ROOT/'migrations/postgres/0001_baseline.sql').read_text())
            for wid,kind in [('a','agency'),('b','independent')]:
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,%s,1,0,'2026-10-01')",(wid,wid,kind))
            for uid,wid,role,kind in [('m','a','admin','agency'),('u','a','advisor','agency'),('v','a','advisor','agency'),('i','b','advisor','independent')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,'QA',%s,'hash','salt',1,'2026-10-01','','','','','',%s,%s,'0')",(uid,uid,role,wid,kind))
                owner.execute('INSERT INTO nexo.sessions VALUES (%s,%s,%s)',(accounts.token_hash('token-'+uid),uid,int(time.time())+600))
            for rid,wid,advisor in [('p','a','u'),('published','a','u'),('other','b','i')]:
                body={'id':rid,'title':'Casa','zone':'Centro','operation':'Venta','currency':'USD','price':90000,'status':'Disponible','advisorIds':[advisor],'ownerId':None}
                owner.execute("INSERT INTO nexo.records VALUES (%s,'properties',%s,'2026-10-01',%s)",(rid,Jsonb(body),wid))
            owner.execute("INSERT INTO nexo.publications VALUES ('pub','published','a','m','published',0,'{}','2026-10-01','2026-10-01')")
            for migration in sorted((ROOT/'migrations/postgres').glob('000[2-7]_*.sql')):
                owner.execute(migration.read_text())
            owner.execute("CREATE ROLE nexo_property_test LOGIN PASSWORD 'ci-only-property-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer TO nexo_property_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_property_test',password='ci-only-property-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            root='/api/v2/crm/properties/'
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                async def patch(rid,uid,data,rev=1):
                    return await client.patch(root+rid,headers=auth(uid),json={'revision':rev,'patch':data})
                self.assertEqual((await client.get(root+'p',headers=auth('u'))).status_code,200)
                for uid in ('v','i'):
                    self.assertEqual((await client.get(root+'p',headers=auth(uid))).status_code,404)
                self.assertEqual((await patch('p','u',{'price':1})).status_code,403)
                for data in ({'advisorIds':['v']},{'ownerId':'x'},{'price':-1},{'title':''}):
                    self.assertEqual((await patch('p','m',data)).status_code,400)
                self.assertEqual((await patch('published','m',{'price':1})).status_code,409)
                responses=await asyncio.gather(patch('p','m',{'price':91000}),patch('p','m',{'price':92000}))
                self.assertEqual(sorted(r.status_code for r in responses),[200,409],[r.text for r in responses])
                winner=next(r.json() for r in responses if r.status_code==200)
                self.assertEqual(winner['revision'],2)
                self.assertEqual(winner['item']['advisorIds'],['u'])
                self.assertEqual((await client.get(root+'p',headers=auth('m'))).json(),winner)
                self.assertEqual((await patch('other','i',{'title':'Otra casa'})).status_code,200)
                self.assertEqual((await client.get(root+'p')).status_code,401)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='update_property_v2'").fetchone()[0],2)
                self.assertEqual(owner.execute("SELECT body->>'price',revision FROM nexo.records WHERE id='published'").fetchone(),('90000',1))
            with psycopg.connect(dsn) as conn:
                with self.assertRaises(psycopg.Error) as error:
                    conn.execute("SELECT * FROM nexo.edit_property(%s,'p',2,%s)",(accounts.token_hash('token-m'),Jsonb({'advisorIds':['v']})))
                self.assertEqual(error.exception.sqlstate,'NX400')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_property_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
