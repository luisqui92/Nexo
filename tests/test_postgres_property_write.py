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
            for rid,wid,advisor in [('owner-a','a','u'),('owner-b','b','i')]:
                owner.execute("INSERT INTO nexo.records VALUES (%s,'clients',%s,'2026-10-01',%s)",(rid,Jsonb({'id':rid,'role':'Propietario','advisorId':advisor}),wid))
            owner.execute("INSERT INTO nexo.records VALUES ('visit-p','visits',%s,'2026-10-01','a')",(Jsonb({'id':'visit-p','propertyId':'p','advisorId':'u','recordedById':'u'}),))
            for migration in sorted((ROOT/'migrations/postgres').glob('000[2-9]_*.sql')):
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
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                endpoint='/api/v2/crm/properties'
                data={'title':'Nueva casa','zone':'Centro','operation':'Venta','currency':'USD','type':'Casa','status':'Disponible','price':100000}
                async def create(uid,payload,key='qa-property-key-0001'):
                    return await client.post(endpoint,headers={**auth(uid),'Idempotency-Key':key},json=payload)
                self.assertEqual((await create('u',data)).status_code,403)
                self.assertEqual((await create('m',{**data,'ownerId':'owner-b'})).status_code,400)
                self.assertEqual((await create('m',{**data,'advisorIds':['i']})).status_code,400)
                self.assertEqual((await create('m',{**data,'price':-1})).status_code,400)
                self.assertEqual((await create('m',{**data,'workspaceId':'b'})).status_code,400)
                self.assertEqual((await create('i',{**data,'advisorIds':['u']})).status_code,403)
                payload={**data,'ownerId':'owner-a','advisorIds':['u','v']}
                results=await asyncio.gather(create('m',payload),create('m',payload))
                self.assertEqual(sorted(r.status_code for r in results),[200,201],[r.text for r in results])
                self.assertEqual(results[0].json(),results[1].json())
                item=results[0].json()['item']
                self.assertEqual(item['ownerId'],'owner-a')
                self.assertEqual(item['advisorIds'],['u','v'])
                self.assertEqual((await create('m',{**payload,'price':1})).status_code,409)
                self.assertEqual((await client.get(root+item['id'],headers=auth('v'))).status_code,200)
                self.assertEqual((await client.get(root+item['id'],headers=auth('i'))).status_code,404)
                independent=await create('i',{**data,'ownerId':'owner-b'})
                self.assertEqual(independent.status_code,201,independent.text)
                self.assertEqual(independent.json()['item']['advisorIds'],['i'])
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='create_property_v2'").fetchone()[0],2)
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.property_creation_requests').fetchone()[0],2)
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.publications').fetchone()[0],1)
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                async def change(rid,uid,rev,**data):
                    return await client.post(root+rid+'/relationships',headers=auth(uid),json={'revision':rev,**data})
                self.assertEqual((await change('p','u',2,advisorIds=['u','v'])).status_code,403)
                self.assertEqual((await change('p','m',2,advisorIds=['i'])).status_code,400)
                self.assertEqual((await change('p','m',2,ownerId='owner-b')).status_code,400)
                self.assertEqual((await change('p','m',2,advisorIds=['v'],ownerId='owner-a')).status_code,409)
                self.assertEqual((await change('published','m',1,ownerId='owner-a')).status_code,409)
                self.assertEqual((await change('other','m',2,advisorIds=[])).status_code,404)
                unchanged=await client.get(root+'p',headers=auth('m'))
                self.assertIsNone(unchanged.json()['item']['ownerId'])
                self.assertEqual(unchanged.json()['revision'],2)
                moved=await change('p','m',2,advisorIds=['v','u','u'],ownerId='owner-a')
                self.assertEqual(moved.status_code,200,moved.text)
                self.assertEqual(moved.json()['revision'],3)
                self.assertEqual(moved.json()['item']['advisorIds'],['u','v'])
                self.assertEqual(moved.json()['item']['ownerId'],'owner-a')
                self.assertEqual((await client.get(root+'p',headers=auth('v'))).status_code,200)
                self.assertEqual((await change('p','m',2,ownerId=None)).status_code,409)
                same=await change('p','m',3,advisorIds=['u','v'],ownerId='owner-a')
                self.assertEqual(same.json()['revision'],3)
                self.assertEqual((await change('other','i',2,advisorIds=['i'])).status_code,403)
                independent=await change('other','i',2,ownerId='owner-b')
                self.assertEqual(independent.status_code,200,independent.text)
                self.assertEqual(independent.json()['item']['ownerId'],'owner-b')
                cleared=await change('other','i',3,ownerId=None)
                self.assertEqual(cleared.status_code,200,cleared.text)
                self.assertIsNone(cleared.json()['item']['ownerId'])
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='link_property_owner_v2'").fetchone()[0],3)
                self.assertEqual(owner.execute("SELECT body->>'advisorId',revision FROM nexo.records WHERE id='visit-p'").fetchone(),('u',1))
            with psycopg.connect(dsn) as conn:
                with self.assertRaises(psycopg.Error) as error:
                    with conn.transaction():
                        conn.execute("SELECT * FROM nexo.update_property_relationships(%s,'p',3,%s)",(accounts.token_hash('token-u'),Jsonb({'advisorIds':['v']})))
                self.assertEqual(error.exception.sqlstate,'NX403')
            with psycopg.connect(dsn) as conn:
                with self.assertRaises(psycopg.Error) as error:
                    conn.execute("SELECT * FROM nexo.edit_property(%s,'p',3,%s)",(accounts.token_hash('token-m'),Jsonb({'advisorIds':['v']})))
                self.assertEqual(error.exception.sqlstate,'NX400')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_property_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
