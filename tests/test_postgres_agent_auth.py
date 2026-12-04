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
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                owner.execute(migration.read_text())
            for wid,kind in [('a','agency'),('b','agency'),('solo','independent')]:
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,%s,1,0,'2026-10-01')",(wid,wid,kind))
            for uid,role,wid,kind in [('ana','advisor','a','agency'),('bruno','advisor','a','agency'),('admin','admin','a','agency'),('other','advisor','b','agency'),('adminb','admin','b','agency'),('solo','advisor','solo','independent')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,%s,%s,%s,%s,1,'2026-10-01','','','','','',%s,%s,'0')",(uid,uid,uid,role,digest,salt,wid,kind))
            for rid,uid,wid in [('c1','ana','a'),('c2','bruno','a'),('c3','other','b')]:
                owner.execute("INSERT INTO nexo.records VALUES (%s,'clients',%s,'2026-10-01',%s)",(rid,Jsonb({'id':rid,'advisorId':uid}),wid))
            for rid,uid,wid in [('p1','ana','a'),('p2','bruno','a'),('p3','other','b')]:
                owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES (%s,'properties',%s,'2026-10-01',%s)",
                    (rid,Jsonb({'id':rid,'title':rid,'advisorIds':[uid]}),wid))
            owner.execute("CREATE ROLE nexo_auth_test LOGIN PASSWORD 'ci-auth-only-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute('GRANT nexo_authenticator,nexo_client_writer,nexo_market_public TO nexo_auth_test')
        try:
            dsn=make_conninfo(DSN,user='nexo_auth_test',password='ci-auth-only-password')
            app=create_app(postgres_dsn=dsn,enable_agent_auth=True,enable_manager_auth=True,enable_client_writes=True,enable_marketplace=True,pool_max_size=2)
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
                preferences=detail+'/preferences'
                patch={'intent':'Venta','propertyType':'Casa','budget':300000,'currency':'BOB',
                       'bedrooms':2,'zones':['Centro',' Centro '],'needs':['Ascensor']}
                pref=await c.patch(preferences,headers=auth,json={'revision':2,'patch':patch})
                self.assertEqual(pref.status_code,200,pref.text)
                self.assertEqual(pref.json()['revision'],3)
                self.assertEqual(pref.json()['item']['zones'],['Centro'])
                self.assertEqual(pref.json()['item']['advisorId'],'ana')
                self.assertEqual((await c.patch(preferences,headers=auth,json={'revision':2,'patch':patch})).status_code,409)
                for bad in ({'budget':True},{'bedrooms':1.5},{'currency':'USD'},{'advisorId':'bruno'},{'zones':[{}]}):
                    self.assertEqual((await c.patch(preferences,headers=auth,json={'revision':3,'patch':bad})).status_code,400,bad)
                self.assertEqual((await c.patch(url+'/c2/preferences',headers=auth,json={'revision':1,'patch':patch})).status_code,404)
                with psycopg.connect(DSN) as owner:
                    common={'status':'Disponible','operation':'Venta','type':'Casa','zone':'centro','currency':'BOB','price':200000,'bedrooms':3}
                    for pid in ('p1','p2','p3'):
                        owner.execute("UPDATE nexo.records SET body=body||%s WHERE id=%s",(Jsonb(common),pid))
                    for pid,changes in [('p4',{'price':None}),('p5',{'currency':'USD'}),('p6',{'status':'Vendido'}),('p7',{})]:
                        record={**common,**changes,'id':pid,'title':pid,'advisorIds':['ana']}
                        owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES (%s,'properties',%s,'2026-10-01','a')",(pid,Jsonb(record)))
                matches=detail+'/matches'
                first=await c.get(matches+'?limit=1',headers=auth)
                self.assertEqual(first.status_code,200,first.text)
                result=first.json()
                self.assertEqual([x['property']['id'] for x in result['items']],['p1'])
                self.assertTrue(result['items'][0]['compatible'])
                self.assertEqual(result['unassessedPreferences'],['Ascensor'])
                self.assertEqual(result['clientRevision'],3)
                self.assertEqual(result['nextCursor'],'p1')
                tail=await c.get(matches+'?limit=1&after=p1',headers=auth)
                self.assertEqual([x['property']['id'] for x in tail.json()['items']],['p7'])
                self.assertIsNone(tail.json()['nextCursor'])
                overview=await c.get(matches+'?mode=all',headers=auth)
                self.assertEqual(overview.status_code,200,overview.text)
                candidates={x['property']['id']:x for x in overview.json()['items']}
                self.assertEqual(set(candidates),{'p1','p4','p5','p7'})
                self.assertEqual(candidates['p4']['unknown'],['Presupuesto en la misma moneda'])
                self.assertEqual(candidates['p5']['missing'],['Presupuesto en la misma moneda'])
                self.assertEqual((await c.get(url+'/c2/matches',headers=auth)).status_code,404)
                self.assertEqual((await c.get(matches+'?mode=invalid',headers=auth)).status_code,400)
                visits='/api/v2/crm/visits'
                visit_payload={'clientId':item['id'],'propertyId':'p1','date':'2026-12-04T10:30','transcript':'Notas de la visita'}
                visit_headers={**auth,'Idempotency-Key':'native-visit-fixture-001'}
                for other_key,other_payload in [('native-visit-forbidden-001',{**visit_payload,'clientId':'c2'}),
                                                ('native-visit-forbidden-002',{**visit_payload,'propertyId':'p3'})]:
                    rejected=await c.post(visits,headers={**auth,'Idempotency-Key':other_key},json=other_payload)
                    self.assertEqual(rejected.status_code,404,rejected.text)
                new_visit=await c.post(visits,headers=visit_headers,json=visit_payload)
                self.assertEqual(new_visit.status_code,201,new_visit.text)
                self.assertEqual(new_visit.json()['item']['status'],'Borrador')
                self.assertEqual(new_visit.json()['item']['advisorId'],'ana')
                repeated=await c.post(visits,headers=visit_headers,json=visit_payload)
                self.assertEqual(repeated.status_code,200,repeated.text)
                self.assertEqual(repeated.json(),new_visit.json())
                visit_url=visits+'/'+new_visit.json()['item']['id']
                edited=await c.patch(visit_url,headers=auth,json={'revision':1,'patch':{'transcript':'Notas revisadas'}})
                self.assertEqual(edited.status_code,200,edited.text)
                self.assertEqual(edited.json()['revision'],2)
                self.assertEqual((await c.patch(visit_url,headers=auth,json={'revision':1,'patch':{'transcript':'Obsoleto'}})).status_code,409)
                self.assertEqual((await c.patch(visit_url,headers=auth,json={'revision':2,'patch':{'propertyId':'p2'}})).status_code,400)
                self.assertEqual((await c.get(visit_url,headers=auth)).json(),edited.json())
                for kind,body,patch in [
                    ('events',{'title':'Llamar','date':'2026-12-04T11:30','type':'Seguimiento','status':'Pendiente',
                               'clientId':item['id'],'propertyId':'p1'},{'status':'Completada'}),
                    ('operations',{'clientId':item['id'],'propertyId':'p1','stage':'Contacto','currency':'BOB','value':200000},
                     {'stage':'Oferta','value':190000})]:
                    endpoint='/api/v2/crm/'+kind
                    headers={**auth,'Idempotency-Key':'native-'+kind+'-fixture-001'}
                    blocked=await c.post(endpoint,headers={**auth,'Idempotency-Key':'native-'+kind+'-foreign-001'},json={**body,'clientId':'c2'})
                    self.assertEqual(blocked.status_code,404,blocked.text)
                    created_record=await c.post(endpoint,headers=headers,json=body)
                    self.assertEqual(created_record.status_code,201,created_record.text)
                    self.assertEqual(created_record.json()['item']['advisorId'],'ana')
                    replay=await c.post(endpoint,headers=headers,json=body)
                    self.assertEqual(replay.status_code,200,replay.text)
                    self.assertEqual(replay.json(),created_record.json())
                    target=endpoint+'/'+created_record.json()['item']['id']
                    updated=await c.patch(target,headers=auth,json={'revision':1,'patch':patch})
                    self.assertEqual(updated.status_code,200,updated.text)
                    self.assertEqual(updated.json()['revision'],2)
                    self.assertEqual((await c.patch(target,headers=auth,json={'revision':1,'patch':patch})).status_code,409)
                    self.assertEqual((await c.patch(target,headers=auth,json={'revision':2,'patch':{'advisorId':'bruno'}})).status_code,400)
                    self.assertEqual((await c.get(target,headers=auth)).json(),updated.json())
                standalone=await c.post('/api/v2/crm/events',headers={**auth,'Idempotency-Key':'native-standalone-001'},
                    json={'title':'Recordatorio','date':'2026-12-04T12:00','type':'Otro','status':'Pendiente'})
                self.assertEqual(standalone.status_code,201,standalone.text)
                self.assertEqual(standalone.json()['item']['advisorId'],'ana')
                manager_login='/api/v2/auth/manager-login'
                self.assertEqual((await c.post(manager_login,json={'username':'ana','password':password})).status_code,401)
                manager=await c.post(manager_login,json={'username':'admin','password':password})
                self.assertEqual(manager.status_code,200,manager.text)
                self.assertEqual(manager.json()['user']['role'],'admin')
                mh={'Cookie':manager.headers['set-cookie'].split(';',1)[0]}
                self.assertEqual((await c.get('/api/v2/auth/manager-me',headers=mh)).json(),manager.json())
                self.assertEqual((await c.get('/api/v2/auth/agent-me',headers=mh)).status_code,401)
                market='/api/v2/marketplace'
                catalog=market+'/listings'
                manage=market+'/manage/properties/'
                inbox=market+'/manage/inquiries'
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.records SET body=body||%s WHERE id='p1'",
                        (Jsonb({'notes':'PRIVATE_NOTE','address':'PRIVATE_ADDRESS','ownerId':'c2','description':'PRIVATE_DESCRIPTION'}),))
                    owner.execute("INSERT INTO nexo.publications(id,property_id,workspace_id,publisher_id,status,blocked,body,created,updated) VALUES('old','p7','a','admin','published',0,%s,'2026','2026')",
                        (Jsonb({'title':'Old private snapshot','secret':'PRIVATE_LEGACY'}),))
                self.assertEqual((await c.get(catalog)).json()['items'],[])
                self.assertEqual((await c.get(catalog+'/old')).status_code,404)
                self.assertEqual((await c.get(manage+'p1',headers=auth)).status_code,403)
                self.assertEqual((await c.get(manage+'p3',headers=mh)).status_code,404)
                listing={'propertyRevision':1,'revision':0,'publication':{'status':'published','city':'Cochabamba',
                    'description':'Casa comercial','confirmPublication':True}}
                self.assertEqual((await c.put(manage+'p1',headers=auth,json=listing)).status_code,403)
                self.assertEqual((await c.put(manage+'p1',headers=mh,json={**listing,'publication':{**listing['publication'],'confirmPublication':False}})).status_code,409)
                published=await c.put(manage+'p1',headers=mh,json=listing)
                self.assertEqual(published.status_code,200,published.text)
                pub=published.json()
                pid=pub['id']
                self.assertEqual(pub['revision'],1)
                self.assertEqual((await c.put(manage+'p1',headers=mh,json=listing)).status_code,409)
                public=await c.get(catalog+'/'+pid)
                self.assertEqual(public.status_code,200,public.text)
                self.assertEqual(public.json()['description'],'Casa comercial')
                for secret in ('PRIVATE_NOTE','PRIVATE_ADDRESS','PRIVATE_DESCRIPTION','workspaceId','ownerId','advisorIds','propertyId'):
                    self.assertNotIn(secret,public.text)
                self.assertEqual([x['id'] for x in (await c.get(catalog+'?city=Cochabamba')).json()['items']],[pid])
                self.assertEqual((await c.get(catalog+'?city=Otro')).json()['items'],[])
                self.assertEqual((await c.patch('/api/v2/crm/properties/p1',headers=mh,json={'revision':1,'patch':{'price':250000}})).status_code,409)
                lead={'name':'Interesado','phone':'+59170000000','message':'Solicito información','consent':True}
                lh={'Idempotency-Key':'fixture-public-inquiry-0001'}
                lead_url=catalog+'/'+pid+'/inquiries'
                self.assertEqual((await c.post(lead_url,headers=lh,json={**lead,'consent':False})).status_code,400)
                self.assertEqual((await c.post(lead_url,headers=lh,json={**lead,'phone':'++59170000000'})).status_code,400)
                self.assertEqual((await c.post(lead_url,headers=lh,json=lead)).json(),{'ok':True})
                self.assertEqual((await c.post(lead_url,headers=lh,json=lead)).json(),{'ok':True})
                self.assertEqual((await c.post(lead_url,headers=lh,json={**lead,'message':'Otro'})).status_code,409)
                self.assertEqual((await c.get(inbox,headers=auth)).status_code,403)
                own=await c.get(inbox,headers=mh)
                self.assertEqual(own.status_code,200,own.text)
                self.assertEqual(len(own.json()['items']),1)
                self.assertEqual(own.json()['items'][0]['contact']['phone'],lead['phone'])
                other=await c.post(manager_login,json={'username':'adminb','password':password})
                self.assertEqual(other.status_code,200,other.text)
                bh={'Cookie':other.headers['set-cookie'].split(';',1)[0]}
                self.assertEqual((await c.get(inbox,headers=bh)).json()['items'],[])
                self.assertEqual((await c.get(manage+'p1',headers=bh)).status_code,404)
                inquiry_id=own.json()['items'][0]['id']
                self.assertEqual(own.json()['items'][0]['revision'],1)
                review=inbox+'/'+inquiry_id+'/review'
                candidates=inbox+'/'+inquiry_id+'/candidates'
                create={'revision':1,'review':{'action':'create','advisorId':'ana','role':'Comprador','currency':'BOB'}}
                self.assertEqual((await c.get(candidates,headers=mh)).json()['items'],[])
                self.assertEqual((await c.get(candidates,headers=auth)).status_code,403)
                self.assertEqual((await c.get(candidates,headers=bh)).status_code,404)
                self.assertEqual((await c.post(review,headers=auth,json=create)).status_code,403)
                self.assertEqual((await c.post(review,headers=bh,json=create)).status_code,404)
                self.assertEqual((await c.post(review,headers=mh,json={**create,'review':{**create['review'],'advisorId':'other'}})).status_code,400)
                converted=await c.post(review,headers=mh,json=create)
                self.assertEqual(converted.status_code,200,converted.text)
                conversion=converted.json()
                self.assertEqual((conversion['status'],conversion['revision']),('Convertida',2))
                cid=conversion['clientId']
                self.assertEqual((await c.post(review,headers=mh,json=create)).json(),conversion)
                self.assertEqual((await c.post(review,headers=mh,json={'revision':1,'review':{'action':'discard'}})).status_code,409)
                customer=await c.get(url+'/'+cid,headers=auth)
                self.assertEqual(customer.status_code,200,customer.text)
                self.assertEqual(customer.json()['item']['phone'],lead['phone'])
                self.assertEqual(customer.json()['item']['advisorId'],'ana')
                self.assertEqual((await c.get(url+'/'+cid,headers=bh)).status_code,404)
                self.assertEqual((await c.post(lead_url,headers={'Idempotency-Key':'fixture-public-inquiry-0002'},json=lead)).status_code,200)
                leads=(await c.get(inbox,headers=mh)).json()['items']
                next_id=next(x['id'] for x in leads if x['status']=='Nueva')
                next_review=inbox+'/'+next_id+'/review'
                same=(await c.get(inbox+'/'+next_id+'/candidates',headers=mh)).json()['items']
                self.assertEqual([x['id'] for x in same],[cid])
                self.assertEqual((await c.post(next_review,headers=mh,json=create)).status_code,409)
                self.assertEqual((await c.post(next_review,headers=mh,json={'revision':1,'review':{'action':'link','clientId':'c3'}})).status_code,404)
                self.assertEqual((await c.post(next_review,headers=mh,json={'revision':1,'review':{'action':'link','clientId':'c1'}})).status_code,409)
                linked=await c.post(next_review,headers=mh,json={'revision':1,'review':{'action':'link','clientId':cid}})
                self.assertEqual(linked.status_code,200,linked.text)
                self.assertEqual(linked.json()['clientId'],cid)
                self.assertEqual((await c.get(url+'/'+cid,headers=auth)).json(),customer.json())
                self.assertEqual((await c.post(lead_url,headers={'Idempotency-Key':'fixture-public-inquiry-0003'},json=lead)).status_code,200)
                third=next(x['id'] for x in (await c.get(inbox,headers=mh)).json()['items'] if x['status']=='Nueva')
                discarded=await c.post(inbox+'/'+third+'/review',headers=mh,json={'revision':1,'review':{'action':'discard'}})
                self.assertEqual(discarded.status_code,200,discarded.text)
                self.assertEqual(discarded.json()['status'],'Descartada')
                self.assertIsNone(discarded.json()['clientId'])
                with psycopg.connect(DSN) as owner:
                    self.assertEqual(owner.execute("SELECT count(*) FROM nexo.records WHERE kind='clients' AND workspace_id='a' AND body->>'phone'=%s",(lead['phone'],)).fetchone()[0],1)
                paused=await c.put(manage+'p1',headers=mh,json={'propertyRevision':1,'revision':1,'publication':{'status':'paused'}})
                self.assertEqual(paused.status_code,200,paused.text)
                self.assertEqual((await c.get(catalog+'/'+pid)).status_code,404)
                self.assertEqual((await c.post(lead_url,headers=lh,json=lead)).status_code,404)
                updated=await c.patch('/api/v2/crm/properties/p1',headers=mh,json={'revision':1,'patch':{'price':250000}})
                self.assertEqual(updated.status_code,200,updated.text)
                self.assertEqual(updated.json()['revision'],2)
                self.assertEqual((await c.put(manage+'p1',headers=mh,json={**listing,'revision':2})).status_code,409)
                republished=await c.put(manage+'p1',headers=mh,json={**listing,'propertyRevision':2,'revision':2})
                self.assertEqual(republished.status_code,200,republished.text)
                self.assertEqual((await c.get(catalog+'/'+pid)).json()['price'],250000)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.publications SET blocked=1 WHERE id=%s",(pid,))
                self.assertEqual((await c.get(catalog+'/'+pid)).status_code,404)
                self.assertEqual((await c.put(manage+'p1',headers=mh,json={**listing,'propertyRevision':2,'revision':3})).status_code,409)
                # Reports are snapshot totals, not revenue; advisor scope and currencies stay separate.
                report='/api/v2/reports/commercial'
                notifications='/api/v2/notifications'
                with psycopg.connect(DSN) as owner:
                    for rid,wid,adviser,kind,fields in [
                        ('alert-old','a','ana','events',{'status':'Pendiente','date':'2000-01-01T10:00','title':'Vencida'}),
                        ('alert-invalid','a','ana','events',{'status':'Pendiente','date':'2000-02-30T10:00','title':'Fecha inválida'}),
                        ('alert-future','a','ana','events',{'status':'Pendiente','date':'2999-01-01T10:00','title':'Futura'}),
                        ('alert-other','a','bruno','events',{'status':'Pendiente','date':'2000-01-01T10:00','title':'Otro asesor'}),
                        ('alert-foreign','b','other','events',{'status':'Pendiente','date':'2000-01-01T10:00','title':'Otro espacio'}),
                        ('alert-unassigned','a',None,'clients',{'name':'Sin asignar'}),
                        ('op-usd','a','bruno','operations',{'stage':'Oferta','currency':'USD','value':50000}),
                        ('op-unknown','a','ana','operations',{'stage':'Oferta','currency':'BOB','value':None}),
                        ('op-foreign','b','other','operations',{'stage':'Oferta','currency':'BOB','value':900000})]:
                        owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES (%s,%s,%s,'2026-10-01',%s)",
                            (rid,kind,Jsonb({'id':rid,'advisorId':adviser,**fields}),wid))
                    owner.execute("INSERT INTO nexo.inquiries(id,publication_id,workspace_id,publisher_id,body,status,created,core_request_key,core_digest) VALUES('alert-lead',%s,'a','admin',%s,'Nueva','2026','fixture-alert-lead-001',%s)",
                        (pid,Jsonb({'phone':'+59171111111','name':'Privado'}),'a'*64))
                self.assertEqual((await c.get(report,headers=auth)).status_code,403)
                self.assertEqual((await c.get(report)).status_code,401)
                self.assertEqual((await c.get(report+'?advisor=other',headers=mh)).status_code,404)
                snapshot=await c.get(report,headers=mh)
                self.assertEqual(snapshot.status_code,200,snapshot.text)
                stats=snapshot.json()
                self.assertEqual(stats['basis'],'current_state_not_revenue')
                self.assertEqual(stats['counts']['unassignedClients'],1)
                self.assertEqual(stats['inquiries'],{'new':1,'converted':2,'discarded':1})
                amounts={(x['stage'],x['currency']):(x['declaredValue'],x['count'],x['unknownValue']) for x in stats['pipeline']}
                self.assertEqual(amounts[('Oferta','BOB')],(190000,2,1))
                self.assertEqual(amounts[('Oferta','USD')],(50000,1,0))
                filtered=await c.get(report+'?advisor=ana',headers=mh)
                self.assertEqual(filtered.status_code,200,filtered.text)
                self.assertEqual(filtered.json()['pipeline'][0]['currency'],'BOB')
                self.assertIsNone(filtered.json()['inquiries'])
                foreign=await c.get(report,headers=bh)
                self.assertEqual(foreign.json()['pipeline'][0]['declaredValue'],900000)
                agent_alerts=await c.get(notifications,headers=auth)
                self.assertEqual(agent_alerts.status_code,200,agent_alerts.text)
                by_id={x['id']:x for x in agent_alerts.json()['items']}
                self.assertEqual(by_id['alert-old']['category'],'overdue')
                self.assertTrue({'alert-other','alert-invalid','alert-future','alert-foreign','alert-lead','alert-unassigned'}.isdisjoint(by_id))
                all_alerts=await c.get(notifications,headers=mh)
                self.assertEqual(all_alerts.status_code,200,all_alerts.text)
                ids={x['id'] for x in all_alerts.json()['items']}
                self.assertTrue({'alert-old','alert-other','alert-lead','alert-unassigned'}<=ids)
                self.assertNotIn('alert-foreign',ids)
                self.assertNotIn('+59171111111',all_alerts.text)
                first_alert=await c.get(notifications+'?limit=1',headers=mh)
                page=first_alert.json()
                second_alert=await c.get(notifications+'?limit=1&after='+page['nextCursor'],headers=mh)
                self.assertNotEqual(page['items'][0]['id'],second_alert.json()['items'][0]['id'])
                self.assertEqual((await c.get(notifications+'?after=bad',headers=auth)).status_code,400)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.records SET body=body||%s WHERE id='alert-old'",(Jsonb({'status':'Completada'}),))
                self.assertNotIn('alert-old',{x['id'] for x in (await c.get(notifications,headers=auth)).json()['items']})
                team='/api/v2/team/advisors'
                self.assertEqual((await c.get(team,headers=auth)).status_code,403)
                self.assertEqual((await c.get(team)).status_code,401)
                page=await c.get(team+'?limit=1',headers=mh)
                self.assertEqual(page.status_code,200,page.text)
                self.assertEqual([x['id'] for x in page.json()['items']],['ana'])
                tail=await c.get(team+'?after='+page.json()['nextCursor'],headers=mh)
                self.assertEqual([x['id'] for x in tail.json()['items']],['bruno'])
                self.assertEqual((await c.get(team+'?limit=101',headers=mh)).status_code,400)
                new_account={'username':'newadvisor','name':'Asesor nuevo','password':'new-fixture-password'}
                self.assertIn((await c.post(team,headers=auth,json=new_account)).status_code,(401,403))
                self.assertEqual((await c.post(team,headers=mh,json={**new_account,'role':'admin'})).status_code,400)
                self.assertEqual((await c.post(team,headers={**mh,'Origin':'https://foreign.example'},json=new_account)).status_code,403)
                created=await c.post(team,headers=mh,json=new_account)
                self.assertEqual(created.status_code,201,created.text)
                advisor=created.json()['item'];aid=advisor['id']
                self.assertEqual((advisor['workspaceId'],advisor['role'],advisor['active']),('a','advisor',True))
                self.assertNotIn('password_hash',advisor);self.assertNotIn('salt',advisor)
                self.assertEqual((await c.post(team,headers=mh,json=new_account)).status_code,409)
                self.assertEqual((await c.patch(team+'/other/status',headers=mh,json={'active':False})).status_code,404)
                self.assertEqual((await c.patch(team+'/admin/status',headers=mh,json={'active':False})).status_code,404)
                target=team+'/'+aid
                first=await c.post(login,json={'username':'newadvisor','password':new_account['password']})
                self.assertEqual(first.status_code,200,first.text)
                first_cookie={'Cookie':first.headers['set-cookie'].split(';',1)[0]}
                reset=await c.post(target+'/password',headers=mh,json={'password':'replacement-fixture-password'})
                self.assertEqual(reset.status_code,200,reset.text)
                self.assertEqual((await c.get(me,headers=first_cookie)).status_code,401)
                self.assertEqual((await c.get(url,headers=first_cookie)).status_code,401)
                self.assertEqual((await c.post(login,json={'username':'newadvisor','password':new_account['password']})).status_code,401)
                second=await c.post(login,json={'username':'newadvisor','password':'replacement-fixture-password'})
                self.assertEqual(second.status_code,200,second.text)
                second_cookie={'Cookie':second.headers['set-cookie'].split(';',1)[0]}
                disabled=await c.patch(target+'/status',headers=mh,json={'active':False})
                self.assertEqual(disabled.status_code,200,disabled.text)
                self.assertFalse(disabled.json()['item']['active'])
                self.assertEqual((await c.get(me,headers=second_cookie)).status_code,401)
                self.assertEqual((await c.post(login,json={'username':'newadvisor','password':'replacement-fixture-password'})).status_code,401)
                activated=await c.patch(target+'/status',headers=mh,json={'active':True})
                self.assertEqual(activated.status_code,200,activated.text)
                self.assertEqual((await c.get(me,headers=second_cookie)).status_code,401)
                self.assertEqual((await c.post(login,json={'username':'newadvisor','password':'replacement-fixture-password'})).status_code,200)
                # Subscription caps apply to real CRM and management writes, not just the dashboard.
                import asyncio
                sub='/api/v2/subscription'
                self.assertEqual((await c.get(sub,headers=mh)).json(),{'managed':False})
                self.assertEqual((await c.get(sub,headers=auth)).status_code,403)
                with psycopg.connect(DSN) as owner:
                    existing_clients=owner.execute("SELECT count(*) FROM nexo.records WHERE workspace_id='a' AND kind='clients'").fetchone()[0]
                    existing_properties=owner.execute("SELECT count(*) FROM nexo.records WHERE workspace_id='a' AND kind='properties'").fetchone()[0]
                    owner.execute("INSERT INTO nexo.workspace_subscriptions(workspace_id,plan_code,status,advisor_limit,client_limit,property_limit,analysis_attempts,analysis_characters,provider_budget,transcription_calls,transcription_bytes) VALUES('a','fixture','active',3,%s,%s,20,20000,10000,5,100000)",(existing_clients+1,existing_properties))
                    self.assertEqual(owner.execute("SELECT monthly_attempts,monthly_characters FROM nexo.ai_usage_limits WHERE workspace_id='a'").fetchone(),(20,20000))
                    self.assertEqual(owner.execute("SELECT enabled,monthly_calls FROM nexo.transcription_plans WHERE workspace_id='a'").fetchone(),(False,5))
                    with self.assertRaises(psycopg.Error) as rejected,owner.transaction():
                        owner.execute("UPDATE nexo.transcription_plans SET monthly_calls=6 WHERE workspace_id='a'")
                    self.assertEqual(rejected.exception.sqlstate,'NX402')
                self.assertEqual((await c.get(sub,headers=bh)).json(),{'managed':False})
                summary=await c.get(sub,headers=mh)
                self.assertEqual(summary.status_code,200,summary.text)
                self.assertEqual(summary.json()['counts']['advisors'],3)
                self.assertEqual(summary.json()['limits']['clients'],existing_clients+1)
                self.assertEqual((await c.post(team,headers=mh,json={**new_account,'username':'quota-advisor'})).status_code,402)
                property_payload={'title':'Otra casa','zone':'Centro','operation':'Venta','currency':'BOB','type':'Casa','status':'Disponible','price':100000}
                self.assertEqual((await c.post('/api/v2/crm/properties',headers={**mh,'Idempotency-Key':'quota-property-001'},json=property_payload)).status_code,402)
                async def add_quota(n):
                    return await c.post(url,headers={**auth,'Idempotency-Key':'quota-client-fixture-'+str(n)},json={**payload,'name':'Quota '+str(n)})
                results=await asyncio.gather(add_quota(1),add_quota(2))
                self.assertEqual(sorted(r.status_code for r in results),[201,402],[r.text for r in results])
                winner=1 if results[0].status_code==201 else 2
                self.assertEqual((await add_quota(winner)).status_code,200)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.workspace_subscriptions SET status='restricted' WHERE workspace_id='a'")
                    self.assertEqual(owner.execute("SELECT monthly_attempts FROM nexo.ai_usage_limits WHERE workspace_id='a'").fetchone()[0],0)
                    self.assertEqual(owner.execute("SELECT monthly_calls FROM nexo.transcription_plans WHERE workspace_id='a'").fetchone()[0],0)
                self.assertEqual((await c.get(url,headers=auth)).status_code,200)
                self.assertEqual((await add_quota(3)).status_code,402)
                with psycopg.connect(DSN) as owner:
                    owner.execute("UPDATE nexo.workspace_subscriptions SET status='active' WHERE workspace_id='a'")
                    self.assertEqual(owner.execute("SELECT monthly_attempts FROM nexo.ai_usage_limits WHERE workspace_id='a'").fetchone()[0],20)
                # Self-service password change and all-session revocation across two devices.
                password_url='/api/v2/auth/agent-password'
                all_url='/api/v2/auth/agent-logout-all'
                first_bruno=await c.post(login,json={'username':'bruno','password':password})
                second_bruno=await c.post(login,json={'username':'bruno','password':password})
                self.assertEqual(first_bruno.status_code,200,first_bruno.text)
                self.assertEqual(second_bruno.status_code,200,second_bruno.text)
                br1={'Cookie':first_bruno.headers['set-cookie'].split(';',1)[0]}
                br2={'Cookie':second_bruno.headers['set-cookie'].split(';',1)[0]}
                old_client=await c.get(url+'/c2',headers=br1)
                self.assertEqual(old_client.status_code,200,old_client.text)
                self.assertEqual((await c.post(password_url,headers=br1,json={'currentPassword':password,'newPassword':password})).status_code,400)
                new_password='bruno-replacement-fixture-123'
                change={'currentPassword':password,'newPassword':new_password}
                self.assertEqual((await c.post(password_url,headers={**br1,'Origin':'https://foreign.example'},json=change)).status_code,403)
                self.assertEqual((await c.post('/api/v2/auth/manager-password',headers=br1,json=change)).status_code,401)
                self.assertEqual((await c.post(password_url,headers=br1,json={**change,'currentPassword':'incorrect'})).status_code,401)
                self.assertEqual((await c.get(me,headers=br2)).status_code,200)
                changed=await c.post(password_url,headers=br1,json=change)
                self.assertEqual(changed.status_code,200,changed.text)
                self.assertEqual(changed.json(),{'ok':True,'reauthenticate':True})
                self.assertIn('Max-Age=0',changed.headers['set-cookie'])
                for stale in (br1,br2):
                    self.assertEqual((await c.get(me,headers=stale)).status_code,401)
                    self.assertEqual((await c.get(url,headers=stale)).status_code,401)
                self.assertEqual((await c.post(login,json={'username':'bruno','password':password})).status_code,401)
                fresh=await c.post(login,json={'username':'bruno','password':new_password})
                self.assertEqual(fresh.status_code,200,fresh.text)
                br3={'Cookie':fresh.headers['set-cookie'].split(';',1)[0]}
                self.assertEqual((await c.get(url+'/c2',headers=br3)).json(),old_client.json())
                fresh2=await c.post(login,json={'username':'bruno','password':new_password})
                self.assertEqual(fresh2.status_code,200,fresh2.text)
                br4={'Cookie':fresh2.headers['set-cookie'].split(';',1)[0]}
                self.assertEqual((await c.post(all_url,headers=br3,json={'currentPassword':new_password})).status_code,200)
                self.assertEqual((await c.get(me,headers=br4)).status_code,401)
                latest=await c.post(login,json={'username':'bruno','password':new_password})
                self.assertEqual(latest.status_code,200,latest.text)
                br5={'Cookie':latest.headers['set-cookie'].split(';',1)[0]}
                for _ in range(2):
                    self.assertEqual((await c.post(all_url,headers=br5,json={'currentPassword':'incorrect'})).status_code,401)
                self.assertEqual((await c.post(all_url,headers=br5,json={'currentPassword':new_password})).status_code,429)
                self.assertEqual((await c.get(me,headers=br5)).status_code,200)
                # Manager self-service is separate from advisor authentication.
                manager_change=await c.post('/api/v2/auth/manager-password',headers=bh,
                    json={'currentPassword':password,'newPassword':'adminb-replacement-fixture-123'})
                self.assertEqual(manager_change.status_code,200,manager_change.text)
                self.assertEqual((await c.get('/api/v2/auth/manager-me',headers=bh)).status_code,401)
                self.assertEqual((await c.get('/api/v2/auth/manager-me',headers=mh)).status_code,200)
                with psycopg.connect(DSN) as owner:
                    self.assertEqual(owner.execute("SELECT action FROM nexo.audit WHERE record_id='bruno' AND action LIKE 'self_%' ORDER BY id").fetchall(),
                        [('self_password_change_v2',),('self_revoke_sessions_v2',)])
                self.assertEqual((await c.post('/api/v2/auth/manager-logout',headers=mh)).status_code,200)
                self.assertEqual((await c.get('/api/v2/auth/manager-me',headers=mh)).status_code,401)
                with psycopg.connect(DSN) as owner:
                    self.assertEqual(owner.execute("SELECT action FROM nexo.audit WHERE record_id=%s ORDER BY id",(aid,)).fetchall(),
                        [('create_advisor_v2',),('reset_advisor_password_v2',),('deactivate_advisor_v2',),('activate_advisor_v2',)])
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
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute("SELECT * FROM nexo.account_security_probe('invalid','advisor')")
                with runtime.transaction():
                    runtime.execute('SET LOCAL ROLE nexo_market_public')
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute('SELECT * FROM nexo.inquiries')
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute('SELECT nexo.manager_inquiries(NULL,\'\',25)')
                with runtime.transaction():
                    runtime.execute('SET LOCAL ROLE nexo_authenticator')
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege),runtime.transaction():
                        runtime.execute('SELECT * FROM nexo.users')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_auth_test')
                owner.execute('DROP ROLE nexo_authenticator')
                owner.execute('DROP ROLE nexo_market_public')
                owner.execute('DROP ROLE nexo_provider_worker')
                owner.execute('DROP ROLE nexo_ai_worker')
                owner.execute('DROP ROLE nexo_client_writer')
                owner.execute('DROP ROLE nexo_crm_reader')
