"""Media upload reservations and authorization against PostgreSQL."""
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
class MediaIntents(unittest.IsolatedAsyncioTestCase):
    async def test_reservations_and_access(self):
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
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,1,'2026-10-01')",(wid,wid))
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
            owner.execute("CREATE ROLE nexo_worker_test LOGIN PASSWORD 'ci-only-worker-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_ai_worker TO nexo_worker_test')
            owner.execute("CREATE ROLE nexo_provider_test LOGIN PASSWORD 'ci-only-provider-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_provider_worker TO nexo_provider_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2)
            root='/api/v2/media'
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}
            doc={'filename':'documento.pdf','mime':'application/pdf','sizeBytes':83886080,'sha256':'a'*64}
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                async def reserve(uid,rid,key='qa-media-key-00001',payload=doc):
                    return await http.post(root+'/records/'+rid+'/uploads',headers={**auth(uid),'Idempotency-Key':key},json=payload)
                self.assertEqual((await reserve('x','c')).status_code,404)
                self.assertEqual((await reserve('v','c')).status_code,404)
                self.assertEqual((await reserve('u','p')).status_code,403)
                for bad in ({'filename':'../x.pdf'},{'sizeBytes':0},{'mime':'text/html'},{'sha256':'bad'}):
                    self.assertEqual((await reserve('u','c',payload={**doc,**bad})).status_code,400)
                responses=await asyncio.gather(reserve('u','c'),reserve('u','c'))
                self.assertEqual(sorted(r.status_code for r in responses),[200,201],[r.text for r in responses])
                self.assertEqual(responses[0].json(),responses[1].json())
                item=responses[0].json()
                self.assertEqual(item['status'],'pending')
                self.assertNotIn('objectKey',item)
                url=root+'/uploads/'+item['id']
                self.assertEqual((await http.get(url,headers=auth('x'))).status_code,404)
                self.assertEqual((await http.get(url,headers=auth('v'))).status_code,404)
                self.assertEqual((await http.get(url)).status_code,401)
                self.assertEqual((await reserve('u','c',payload={**doc,'filename':'otro.pdf'})).status_code,409)
                other=await reserve('m','p','qa-media-key-00002')
                self.assertEqual(other.status_code,201,other.text)
                third=await reserve('u','c','qa-media-key-00003')
                self.assertEqual(third.status_code,201,third.text)
                self.assertEqual((await reserve('u','c','qa-media-key-00004')).status_code,429)
                self.assertEqual((await http.post(url+'/cancel',headers=auth('v'),json={})).status_code,404)
                cancelled=await http.post(url+'/cancel',headers=auth('u'),json={})
                self.assertEqual(cancelled.json()['status'],'cancelled')
                self.assertEqual((await reserve('u','c')).json()['status'],'cancelled')
                new=await reserve('u','c','qa-media-key-00004')
                self.assertEqual(new.status_code,201,new.text)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.media_uploads SET expires_at=clock_timestamp()-interval '1 second' WHERE id=%s",(new.json()['id'],))
                self.assertEqual((await http.get(root+'/uploads/'+new.json()['id'],headers=auth('u'))).json()['status'],'expired')
                self.assertEqual((await reserve('u','c','qa-media-key-00005')).status_code,201)
                transfer=await http.post('/api/v2/crm/clients/c/assignment',headers=auth('m'),json={'revision':1,'advisorId':'v'})
                self.assertEqual(transfer.status_code,200,transfer.text)
                self.assertEqual((await http.get(url,headers=auth('u'))).status_code,404)
                self.assertEqual((await http.get(url,headers=auth('v'))).status_code,200)
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.files').fetchone()[0],0)
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.media_uploads').fetchone()[0],5)
                key=owner.execute('SELECT object_key FROM nexo.media_uploads WHERE id=%s',(item['id'],)).fetchone()[0]
                self.assertTrue(key.startswith('private/'))
                self.assertNotIn('documento.pdf',key)
            with psycopg.connect(dsn) as conn:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with conn.transaction():
                        conn.execute('SELECT * FROM nexo.media_uploads')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_provider_test')
                owner.execute('DROP ROLE nexo_provider_worker')
                owner.execute('DROP ROLE nexo_worker_test')
                owner.execute('DROP ROLE nexo_ai_worker')
                owner.execute('DROP ROLE nexo_visit_test')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_market_public')
                owner.execute('DROP ROLE nexo_crm_reader')
