"""Private media transfer and integrity against real PostgreSQL."""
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
class MediaTransfer(unittest.IsolatedAsyncioTestCase):
    async def test_verified_bytes_and_authorization(self):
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
                ('visit-a','visits',{'id':'visit-a','advisorId':'u','clientId':'c','propertyId':'p','status':'Borrador'},'a'),
                ('visit-b','visits',{'id':'visit-b','advisorId':'u','clientId':'c','propertyId':'p','status':'Borrador'},'a'),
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
            import tempfile
            import hashlib
            from nexo_api.object_store import LocalObjectStore
            dsn=make_conninfo(DSN,user='nexo_visit_test',password='ci-only-visit-password')
            root='/api/v2/media'
            data=b'%PDF-1.7 laboratory fixture'
            doc={'filename':'documento.pdf','mime':'application/pdf','sizeBytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
            def auth(uid):return {'Cookie':accounts.COOKIE+'=token-'+uid}

            class ChangingStore(LocalObjectStore):
                change=False
                def put_verified(self,*args):
                    measured=super().put_verified(*args)
                    if self.change:
                        self.change=False
                        # Simulate a record mutation after object write, before
                        # finalization, using the trusted fixture owner.
                        with psycopg.connect(DSN) as owner:
                            owner.execute("UPDATE nexo.records SET revision=revision+1 WHERE id='c'")
                    return measured

            with tempfile.TemporaryDirectory() as folder:
                store=ChangingStore(folder)
                app=create_app(postgres_dsn=dsn,enable_client_writes=True,pool_max_size=2,media_store=store)
                async with app.router.lifespan_context(app),AsyncClient(transport=ASGITransport(app=app),base_url='http://localhost') as http:
                    async def reserve(key):
                        response=await http.post(root+'/records/c/uploads',headers={**auth('u'),'Idempotency-Key':key},json=doc)
                        self.assertEqual(response.status_code,201,response.text)
                        return root+'/uploads/'+response.json()['id'],response.json()['id']
                    async def put(url,uid='u',payload=data,mime='application/pdf',extra=None):
                        return await http.put(url+'/content',headers={**auth(uid),'Content-Type':mime,**(extra or {})},content=payload)
                    listing=root+'/records/c/uploads'
                    self.assertEqual((await http.get(listing,headers=auth('u'))).json()['items'],[])
                    self.assertEqual((await http.get(listing,headers=auth('v'))).status_code,404)
                    url,fid=await reserve('qa-transfer-key-0001')
                    self.assertEqual((await http.get(listing,headers=auth('u'))).json()['items'],[])
                    self.assertEqual((await put(url,'x')).status_code,404)
                    self.assertEqual((await put(url,'v')).status_code,404)
                    self.assertEqual((await put(url,'m')).status_code,404)
                    self.assertEqual((await put(url,mime='text/html')).status_code,415)
                    self.assertEqual((await put(url,extra={'Origin':'https://example.invalid'})).status_code,403)
                    self.assertEqual((await put(url,payload=b'wrong')).status_code,400)
                    self.assertEqual((await put(url,payload=b'x'*len(data))).status_code,400)
                    self.assertEqual((await http.get(url,headers=auth('u'))).json()['status'],'pending')
                    self.assertEqual([p for p in Path(folder).rglob('*') if p.is_file()],[])
                    self.assertEqual((await http.get(url+'/content',headers=auth('u'))).status_code,404)
                    result=await put(url)
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertEqual(result.json()['status'],'verified')
                    self.assertIsNotNone(result.json()['verifiedAt'])
                    page=(await http.get(listing+'?limit=1',headers=auth('u'))).json()
                    self.assertEqual(page['items'],[result.json()])
                    self.assertEqual(page['nextCursor'],fid)
                    self.assertEqual((await http.get(listing+'?after='+fid,headers=auth('u'))).json()['items'],[])
                    self.assertNotIn('objectKey',result.json())
                    downloaded=await http.get(url+'/content',headers=auth('u'))
                    self.assertEqual(downloaded.status_code,200,downloaded.text)
                    self.assertEqual(downloaded.content,data)
                    self.assertEqual(downloaded.headers['content-type'],'application/octet-stream')
                    self.assertIn('attachment;',downloaded.headers['content-disposition'])
                    self.assertEqual(downloaded.headers['cache-control'],'no-store')
                    for uid in ('v','x'):
                        self.assertEqual((await http.get(url+'/content',headers=auth(uid))).status_code,404)
                    self.assertEqual((await http.get(url+'/content')).status_code,401)
                    repeated=await put(url)
                    self.assertEqual(repeated.json(),result.json())
                    cancelled=await http.post(url+'/cancel',headers=auth('u'),json={})
                    self.assertEqual(cancelled.json()['status'],'verified')
                    url2,fid2=await reserve('qa-transfer-key-0002')
                    store.change=True
                    changed=await put(url2)
                    self.assertEqual(changed.status_code,409,changed.text)
                    self.assertEqual((await http.get(url2,headers=auth('u'))).json()['status'],'pending')
                    self.assertEqual((await put(url2)).status_code,409)
                    url3,fid3=await reserve('qa-transfer-key-0003')
                    cancelled=await http.post(url3+'/cancel',headers=auth('u'),json={})
                    self.assertEqual(cancelled.json()['status'],'cancelled')
                    self.assertEqual((await put(url3)).status_code,409)
                    visit='/api/v2/crm/visits/visit-a'
                    audio=b'\x00\x00\x00\x18ftypM4A '+b'fixture'
                    metadata={'filename':'grabacion.m4a','mime':'audio/mp4','sizeBytes':len(audio),'sha256':hashlib.sha256(audio).hexdigest()}
                    reserve_audio=root+'/records/visit-a/uploads'
                    audio_headers={**auth('u'),'Idempotency-Key':'qa-audio-visit-0001'}
                    self.assertEqual((await http.post(reserve_audio,headers=audio_headers,json=metadata)).status_code,409)
                    self.assertEqual((await http.post(visit+'/recording-consent',headers=auth('v'),json={'revision':1,'consent':True})).status_code,404)
                    self.assertEqual((await http.post(visit+'/recording-consent',headers=auth('u'),json={'revision':1,'consent':False})).status_code,400)
                    consent=await http.post(visit+'/recording-consent',headers=auth('u'),json={'revision':1,'consent':True})
                    self.assertEqual(consent.status_code,200,consent.text)
                    self.assertEqual(consent.json()['revision'],2)
                    self.assertEqual(consent.json()['item']['recordingConsentById'],'u')
                    reservation=await http.post(reserve_audio,headers=audio_headers,json=metadata)
                    self.assertEqual(reservation.status_code,201,reservation.text)
                    aid=reservation.json()['id'];audio_url=root+'/uploads/'+aid
                    link_body={'revision':2,'uploadId':aid}
                    self.assertEqual((await http.post(visit+'/audio',headers=auth('u'),json=link_body)).status_code,409)
                    uploaded=await put(audio_url,payload=audio,mime='audio/mp4')
                    self.assertEqual(uploaded.status_code,200,uploaded.text)
                    self.assertEqual((await http.post('/api/v2/crm/visits/visit-b/audio',headers=auth('u'),json=link_body)).status_code,404)
                    self.assertEqual((await http.post(visit+'/audio',headers=auth('v'),json=link_body)).status_code,404)
                    self.assertEqual((await http.post(visit+'/audio',headers=auth('u'),json={**link_body,'revision':1})).status_code,409)
                    linked=await http.post(visit+'/audio',headers=auth('u'),json=link_body)
                    self.assertEqual(linked.status_code,200,linked.text)
                    self.assertEqual(linked.json()['item']['audioId'],aid)
                    self.assertEqual(linked.json()['revision'],3)
                    self.assertEqual((await http.post(visit+'/audio',headers=auth('u'),json=link_body)).json(),linked.json())
                    self.assertEqual((await http.post(reserve_audio,headers={**audio_headers,'Idempotency-Key':'qa-audio-visit-0002'},json=metadata)).status_code,409)
                    self.assertEqual((await http.patch(visit,headers=auth('u'),json={'revision':3,'patch':{'transcript':'Overwrite'}})).status_code,409)
                    transcriptions=visit+'/transcription-jobs'
                    self.assertEqual((await http.post(transcriptions,headers=auth('u'),json={'revision':3})).status_code,403)
                    with psycopg.connect(DSN) as owner:
                        owner.execute("INSERT INTO nexo.transcription_plans VALUES('a',true,'gpt-4o-mini-transcribe',10,1000000)")
                    denied=await http.post(transcriptions,headers=auth('v'),json={'revision':3})
                    self.assertEqual(denied.status_code,404,denied.text)
                    enqueued=await http.post(transcriptions,headers=auth('u'),json={'revision':3})
                    self.assertEqual(enqueued.status_code,202,enqueued.text)
                    jid=enqueued.json()['id']
                    repeated=await http.post(transcriptions,headers=auth('u'),json={'revision':3})
                    self.assertEqual(repeated.status_code,200,repeated.text)
                    self.assertEqual(repeated.json()['id'],jid)
                    from nexo_api.transcription_worker import run_once,claim
                    provider_dsn=make_conninfo(DSN,user='nexo_provider_test',password='ci-only-provider-password')
                    sent=[]
                    async def mock_transcribe(job,source,**kwargs):
                        sent.append(source.read())
                        return 'El cliente necesita tres dormitorios.'
                    def cycle():
                        with psycopg.connect(provider_dsn,autocommit=True) as conn:
                            return run_once(conn,store=store,api_key='fixture-provider-key',transcriber=mock_transcribe)
                    self.assertEqual(await asyncio.to_thread(cycle),'succeeded')
                    self.assertEqual(await asyncio.to_thread(cycle),'idle')
                    self.assertEqual(sent,[audio])
                    read_job=await http.get(transcriptions+'/'+jid,headers=auth('u'))
                    self.assertEqual(read_job.json()['text'],'El cliente necesita tres dormitorios.')
                    self.assertEqual((await http.get(transcriptions+'/'+jid,headers=auth('v'))).status_code,404)
                    analysis_url=visit+'/analysis-jobs'
                    confirm_body={'revision':3,'sheet':{'summary':'Tres dormitorios'}}
                    self.assertEqual((await http.post(analysis_url,headers=auth('u'),json={'revision':3})).status_code,409)
                    self.assertEqual((await http.post(visit+'/confirm',headers=auth('u'),json=confirm_body)).status_code,409)
                    review_url=transcriptions+'/'+jid+'/review'
                    review={'revision':3,'text':'El cliente busca tres dormitorios y jardín.','reviewed':True}
                    self.assertEqual((await http.post(review_url,headers=auth('v'),json=review)).status_code,404)
                    self.assertEqual((await http.post(review_url,headers=auth('u'),json={**review,'reviewed':False})).status_code,400)
                    self.assertEqual((await http.post(review_url,headers=auth('u'),json={**review,'revision':2})).status_code,409)
                    reviewed=await http.post(review_url,headers=auth('u'),json=review)
                    self.assertEqual(reviewed.status_code,200,reviewed.text)
                    self.assertEqual(reviewed.json()['revision'],4)
                    self.assertEqual(reviewed.json()['item']['audioId'],aid)
                    self.assertEqual(reviewed.json()['item']['transcript'],review['text'])
                    self.assertEqual((await http.post(review_url,headers=auth('u'),json=review)).json(),reviewed.json())
                    self.assertEqual((await http.get(transcriptions+'/'+jid,headers=auth('u'))).json()['text'],'El cliente necesita tres dormitorios.')
                    with psycopg.connect(DSN) as owner:
                        owner.execute("INSERT INTO nexo.ai_provider_plans VALUES('a',true,'openai','fixture-model',4000,1000,1000,1000000,1000000)")
                    analysis=await http.post(analysis_url,headers=auth('u'),json={'revision':4,'mode':'provider'})
                    self.assertEqual(analysis.status_code,202,analysis.text)
                    from nexo_api.provider_worker import claim_provider,finish_provider
                    with psycopg.connect(provider_dsn,autocommit=True) as conn:
                        sheet_job=claim_provider(conn)
                        self.assertEqual(sheet_job['id'],analysis.json()['id'])
                        self.assertEqual(sheet_job['transcript'],review['text'])
                        self.assertTrue(finish_provider(conn,sheet_job,result={'summary':'Tres dormitorios y jardín'},input_tokens=100,output_tokens=20))
                    generated=await http.get(analysis_url+'/'+analysis.json()['id'],headers=auth('u'))
                    self.assertEqual(generated.json()['result'],{'summary':'Tres dormitorios y jardín'})
                    self.assertEqual((await http.post(visit+'/confirm',headers=auth('u'),json=confirm_body)).status_code,409)
                    confirmed=await http.post(visit+'/confirm',headers=auth('u'),json={'revision':4,'sheet':generated.json()['result']})
                    self.assertEqual(confirmed.status_code,200,confirmed.text)
                    self.assertEqual(confirmed.json()['item']['status'],'Confirmada')
                    self.assertEqual(confirmed.json()['item']['audioId'],aid)
                    self.assertEqual(confirmed.json()['item']['reviewedTranscriptionId'],jid)
                    self.assertEqual((await http.post(review_url,headers=auth('u'),json={**review,'revision':5})).status_code,409)
                    self.assertEqual((await http.get(transcriptions+'/'+jid,headers=auth('u'))).json()['text'],'El cliente necesita tres dormitorios.')
                    self.assertEqual((await http.get(audio_url+'/content',headers=auth('u'))).content,audio)
                    # Another audio with a lost worker lease must become terminal, never replayed.
                    visit_b='/api/v2/crm/visits/visit-b'
                    self.assertEqual((await http.post(visit_b+'/recording-consent',headers=auth('u'),json={'revision':1,'consent':True})).status_code,200)
                    reserve_b=await http.post(root+'/records/visit-b/uploads',headers={**auth('u'),'Idempotency-Key':'qa-audio-visit-b-001'},json=metadata)
                    self.assertEqual(reserve_b.status_code,201,reserve_b.text)
                    aid_b=reserve_b.json()['id']
                    self.assertEqual((await put(root+'/uploads/'+aid_b,payload=audio,mime='audio/mp4')).status_code,200)
                    self.assertEqual((await http.post(visit_b+'/audio',headers=auth('u'),json={'revision':2,'uploadId':aid_b})).status_code,200)
                    job_b=await http.post(visit_b+'/transcription-jobs',headers=auth('u'),json={'revision':3})
                    self.assertEqual(job_b.status_code,202,job_b.text)
                    jid_b=job_b.json()['id']
                    with psycopg.connect(provider_dsn,autocommit=True) as conn:
                        self.assertEqual(claim(conn)['id'],jid_b)
                    with psycopg.connect(DSN) as owner:
                        owner.execute("UPDATE nexo.transcription_jobs SET deadline=clock_timestamp()-interval '1 second' WHERE id=%s",(jid_b,))
                    self.assertEqual((await http.get(visit_b+'/transcription-jobs/'+jid_b,headers=auth('u'))).json()['status'],'unknown')
                    self.assertEqual(await asyncio.to_thread(cycle),'idle')
                    self.assertEqual(await asyncio.to_thread(cycle),'idle')
                    self.assertEqual(sent,[audio])
                    self.assertEqual((await http.post(visit_b+'/transcription-jobs',headers=auth('u'),json={'revision':3})).json()['status'],'unknown')
                    with psycopg.connect(DSN) as owner:
                        self.assertEqual(owner.execute("SELECT calls,bytes FROM nexo.transcription_usage WHERE workspace_id='a'").fetchone(),(2,2*len(audio)))
                    transfer=await http.post('/api/v2/crm/clients/c/assignment',headers=auth('m'),json={'revision':2,'advisorId':'v'})
                    self.assertEqual(transfer.status_code,200,transfer.text)
                    self.assertEqual((await http.get(url,headers=auth('u'))).status_code,404)
                    self.assertEqual((await http.get(listing,headers=auth('u'))).status_code,404)
                    self.assertEqual([x['id'] for x in (await http.get(listing,headers=auth('v'))).json()['items']],[fid])
                    self.assertEqual((await http.get(url,headers=auth('v'))).json()['status'],'verified')
                    self.assertEqual((await put(url,'v')).status_code,404)
                    self.assertEqual((await http.get(url+'/content',headers=auth('u'))).status_code,404)
                    self.assertEqual((await http.get(url+'/content',headers=auth('v'))).content,data)
                    self.assertEqual((await http.get(url2+'/content',headers=auth('v'))).status_code,404)
                    self.assertEqual((await http.get(url3+'/content',headers=auth('v'))).status_code,404)
                    with psycopg.connect(DSN) as owner:
                        object_key=owner.execute('SELECT object_key FROM nexo.media_uploads WHERE id=%s',(fid,)).fetchone()[0]
                    object_path=Path(folder)/object_key
                    object_path.write_bytes(b'x'*len(data))
                    corrupt=await http.get(url+'/content',headers=auth('v'))
                    self.assertEqual(corrupt.status_code,503)
                    self.assertNotEqual(corrupt.content,b'x'*len(data))
                    object_path.write_bytes(data)
                    self.assertEqual((await http.get(url+'/content',headers=auth('v'))).content,data)
                with psycopg.connect(DSN) as owner:
                    rows=owner.execute('SELECT id,object_key,status FROM nexo.media_uploads').fetchall()
                    entries={row[0]:row[1:] for row in rows}
                    self.assertEqual(entries[fid][1],'verified')
                    self.assertEqual(entries[fid2][1],'pending')
                    self.assertEqual(entries[fid3][1],'cancelled')
                    self.assertEqual((Path(folder)/entries[fid][0]).read_bytes(),data)
                    self.assertEqual((Path(folder)/entries[fid2][0]).read_bytes(),data)
                    self.assertFalse((Path(folder)/entries[fid3][0]).exists())
                    self.assertEqual(owner.execute('SELECT count(*) FROM nexo.files').fetchone()[0],0)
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
