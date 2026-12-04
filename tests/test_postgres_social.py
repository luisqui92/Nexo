"""Manual social inbox isolation, idempotency and live commercial facts."""
import os
from pathlib import Path
import unittest
import accounts

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(DSN,'Requires disposable PostgreSQL')
class PostgresSocial(unittest.IsolatedAsyncioTestCase):
    async def test_manual_inbox(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.types.json import Jsonb
        from httpx import ASGITransport,AsyncClient
        from nexo_api.app import create_app
        from scripts.bootstrap_core import ROLE_NAMES
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            for p in sorted((ROOT/'migrations/postgres').glob('*.sql')): owner.execute(p.read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES(%s,%s,'agency',1,0,'2026-10-01')",(wid,wid))
                for role in ('admin','advisor'):
                    uid=wid+'-'+role
                    owner.execute("INSERT INTO nexo.users VALUES(%s,%s,%s,%s,'hash','salt',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,uid,role,wid))
                    owner.execute('INSERT INTO nexo.sessions VALUES(%s,%s,4102444800)',(accounts.token_hash(uid+'-token'),uid))
                owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES(%s,'properties',%s,'2026-10-01',%s)",
                    (wid+'-p',Jsonb({'id':wid+'-p','title':'Casa','zone':'Centro','price':250000,'currency':'BOB','status':'Disponible','notes':'PRIVATE OWNER','operation':'Venta'}),wid))
            owner.execute("CREATE ROLE nexo_social_test LOGIN PASSWORD 'ci-only-social-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_client_writer,nexo_authenticator TO nexo_social_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_social_test',password='ci-only-social-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,enable_manager_auth=True)
            def auth(uid): return {'Cookie':accounts.COOKIE+'='+uid+'-token'}
            path='/api/v2/social/inbox'
            body={'channel':'facebook','kind':'comment','externalKey':'manual-001','message':'¿Precio?','propertyId':'a-p'}
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as c:
                self.assertEqual((await c.post(path,headers=auth('a-advisor'),json=body)).status_code,403)
                self.assertEqual((await c.post(path,headers=auth('b-admin'),json=body)).status_code,404)
                r=await c.post(path,headers=auth('a-admin'),json=body)
                self.assertEqual(r.status_code,200,r.text)
                item=r.json()
                self.assertIn('250000 BOB',item['draft'])
                self.assertNotIn('PRIVATE OWNER',r.text)
                self.assertEqual(item['draftSource'],'verified_template_not_ai')
                self.assertEqual((await c.post(path,headers=auth('a-admin'),json=body)).json()['id'],item['id'])
                self.assertEqual((await c.post(path,headers=auth('a-admin'),json={**body,'message':'Otra pregunta'})).status_code,409)
                self.assertEqual((await c.get(path,headers=auth('b-admin'))).json()['items'],[])
                self.assertEqual((await c.post(path+'/'+item['id']+'/handled',headers=auth('b-admin'),json={'confirmHandled':True})).status_code,404)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.records SET body=jsonb_set(body,'{status}','\"Vendido\"') WHERE id='a-p'")
                latest=(await c.get(path,headers=auth('a-admin'))).json()['items'][0]
                self.assertFalse(latest['facts']['available'])
                self.assertNotIn('250000',latest['draft'])
                self.assertEqual((await c.post(path+'/'+item['id']+'/handled',headers=auth('a-admin'),json={'confirmHandled':False})).status_code,400)
                self.assertEqual((await c.post(path+'/'+item['id']+'/handled',headers=auth('a-admin'),json={'confirmHandled':True})).json()['status'],'handled')
                self.assertEqual((await c.get(path,headers=auth('a-admin'))).json()['items'],[])
                self.assertEqual(len((await c.get(path+'?status=handled',headers=auth('a-admin'))).json()['items']),1)
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_social_test')
                for role in reversed(ROLE_NAMES): owner.execute('DROP ROLE '+role)
