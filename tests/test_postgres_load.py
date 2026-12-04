"""Bounded synthetic ASGI/PostgreSQL workload; no network or paid providers."""
import asyncio
import importlib.util
import math
import os
from pathlib import Path
import time
import unittest
import accounts

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT=Path(__file__).resolve().parents[1]
AVAILABLE=all(importlib.util.find_spec(n) is not None for n in ('fastapi','httpx','psycopg','psycopg_pool'))

@unittest.skipUnless(DSN and AVAILABLE,'Requires disposable PostgreSQL and ASGI')
class PostgresLoad(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_multitenant_workload(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from httpx import ASGITransport,AsyncClient
        from nexo_api.app import create_app
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                owner.execute(migration.read_text())
            for tenant in range(4):
                wid=f'load{tenant}'
                owner.execute("INSERT INTO nexo.workspaces VALUES(%s,%s,'agency',1,0,'2026-10-01')",(wid,wid))
                for suffix,role in [('a','advisor'),('b','advisor'),('m','admin')]:
                    uid=wid+'-'+suffix
                    owner.execute("INSERT INTO nexo.users VALUES(%s,%s,%s,%s,'fixture','fixture',1,'2026-10-01','','','','','',%s,'agency','0')",(uid,uid,uid,role,wid))
                    owner.execute("INSERT INTO nexo.sessions VALUES(%s,%s,4102444800)",(accounts.token_hash(uid+'-token'),uid))
                owner.execute("""INSERT INTO nexo.records(id,kind,body,updated,workspace_id)
                  SELECT id,'clients',jsonb_build_object('id',id,'advisorId',advisor,'name','Synthetic client',
                  'intent','Venta','propertyType','Casa','budget',300000,'currency','BOB','bedrooms',2,'zones',jsonb_build_array('Centro')),
                  '2026-10-01',%s FROM (
                   SELECT %s||'-c-'||lpad(i::text,5,'0') id,%s||CASE WHEN i%%2=0 THEN '-a' ELSE '-b' END advisor
                   FROM generate_series(1,3000) i) q""",(wid,wid,wid))
                owner.execute("""INSERT INTO nexo.records(id,kind,body,updated,workspace_id)
                  SELECT id,'properties',jsonb_build_object('id',id,'advisorIds',jsonb_build_array(advisor),'title','Synthetic house',
                  'status','Disponible','operation','Venta','type','Casa','price',200000,'currency','BOB','bedrooms',3,'zone','Centro'),
                  '2026-10-01',%s FROM (
                   SELECT %s||'-p-'||lpad(i::text,5,'0') id,%s||CASE WHEN i%%2=0 THEN '-a' ELSE '-b' END advisor
                   FROM generate_series(1,3000) i) q""",(wid,wid,wid))
                owner.execute("""INSERT INTO nexo.records(id,kind,body,updated,workspace_id)
                  SELECT id,'events',jsonb_build_object('id',id,'advisorId',advisor,'title','Synthetic follow-up',
                  'status','Pendiente','date','2000-01-01T09:00'), '2026-10-01',%s FROM (
                  SELECT %s||'-e-'||lpad(i::text,5,'0') id,%s||CASE WHEN i%%2=0 THEN '-a' ELSE '-b' END advisor
                  FROM generate_series(1,300) i) q""",(wid,wid,wid))
            self.assertEqual(owner.execute('SELECT count(*) FROM nexo.records').fetchone()[0],25200)
            owner.execute("CREATE ROLE nexo_load_test LOGIN PASSWORD 'ci-only-load-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute("GRANT nexo_client_writer TO nexo_load_test")
        try:
            with psycopg.connect(DSN,autocommit=True) as owner:
                owner.execute('ANALYZE nexo.records')
            dsn=make_conninfo(DSN,user='nexo_load_test',password='ci-only-load-password')
            app=create_app(postgres_dsn=dsn,pool_max_size=4,pool_timeout=3,enable_client_writes=True)
            latencies=[]
            def headers(uid): return {'Cookie':accounts.COOKIE+'='+uid+'-token'}
            async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as client:
                async def timed(path,uid):
                    start=time.perf_counter()
                    result=await client.get(path,headers=headers(uid))
                    latencies.append(time.perf_counter()-start)
                    self.assertEqual(result.status_code,200,result.text)
                    return result.json()
                async def work(tenant,letter):
                    wid=f'load{tenant}'
                    uid=wid+'-'+letter
                    parity=0 if letter=='a' else 1
                    after=''
                    seen=set()
                    for turn in range(4):
                        page=await timed('/api/v2/crm/clients?limit=25&after='+after,uid)
                        self.assertEqual(len(page['items']),25)
                        for item in page['items']:
                            self.assertEqual(item['workspaceId'],wid)
                            self.assertEqual(item['advisorId'],uid)
                            self.assertNotIn(item['id'],seen)
                            seen.add(item['id'])
                        after=page['nextCursor']
                        self.assertIsNotNone(after)
                        props=await timed('/api/v2/crm/properties?limit=25',uid)
                        self.assertEqual(len(props['items']),25)
                        self.assertTrue(all(p['workspaceId']==wid and p['advisorIds']==[uid] for p in props['items']))
                        first_id=2 if parity==0 else 1
                        matches=await timed(f'/api/v2/crm/clients/{wid}-c-{first_id:05d}/matches?limit=25',uid)
                        self.assertEqual(len(matches['items']),25)
                        self.assertTrue(all(m['compatible'] and m['property']['workspaceId']==wid and m['property']['advisorIds']==[uid] for m in matches['items']))
                        alerts=await timed('/api/v2/notifications?limit=25',uid)
                        self.assertEqual(len(alerts['items']),25)
                        self.assertTrue(all(a['advisorId']==uid and a['id'].startswith(wid+'-') for a in alerts['items']))
                    self.assertEqual(len(seen),100)
                started=time.perf_counter()
                await asyncio.wait_for(asyncio.gather(*(work(i,k) for i in range(4) for k in ('a','b'))),timeout=90)
                for i in range(4):
                    stats=await timed('/api/v2/reports/commercial',f'load{i}-m')
                    self.assertEqual(stats['counts']['clients'],3000)
                    self.assertEqual(stats['counts']['availableProperties'],3000)
                    self.assertEqual(stats['counts']['pendingEvents'],300)
                self.assertEqual((await client.get('/api/v2/crm/clients/load1-c-00002/matches',headers=headers('load0-a'))).status_code,404)
                self.assertEqual((await client.get('/api/v2/reports/commercial',headers=headers('load0-a'))).status_code,403)
                self.assertEqual((await client.get('/api/v2/crm/clients',headers=headers('invalid'))).status_code,401)
                ordered=sorted(latencies)
                p95=ordered[math.ceil(.95*len(ordered))-1]
                print(f'NEXO_LOAD records=25200 requests={len(ordered)} concurrency=8 pool=4 p95_ms={p95*1000:.1f} max_ms={max(ordered)*1000:.1f} elapsed_s={time.perf_counter()-started:.2f}',flush=True)
                # Broad regression guard, not a production SLA or hosting benchmark.
                self.assertLess(p95,5.0)
                self.assertEqual(len(ordered),132)
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                for role in ('nexo_load_test','nexo_market_public','nexo_authenticator','nexo_provider_worker','nexo_ai_worker','nexo_client_writer','nexo_crm_reader'):
                    owner.execute('DROP ROLE '+role)
