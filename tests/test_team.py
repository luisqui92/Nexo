import json
import unittest
from unittest.mock import patch

import accounts
import server
import test_flows as flows
from test_flows import request

class TeamAccess(unittest.TestCase):
    def setUp(self):
        with server.db() as conn:
            for table in ('files','records','audit','sessions','users','login_attempts'):
                conn.execute('DELETE FROM '+table)
        flows.AUTH_COOKIE=''
        self.admin=self.setup_admin()
        self.a=self.create_advisor('ana','Ana Asesora')
        self.b=self.create_advisor('bruno','Bruno Asesor')
        self.ca=self.login('ana')
        self.cb=self.login('bruno')
        self.client=self.create('clients',{'name':'Cliente de Ana','role':'Comprador','currency':'USD','advisorId':self.a['id'],'needs':[],'zones':[]})
        self.property=self.create('properties',{'title':'Inmueble compartido','zone':'Centro','operation':'Venta','status':'Disponible','currency':'USD','price':80000,'advisorIds':[self.a['id'],self.b['id']]})
        self.private=self.create('properties',{'title':'Privado de Bruno','zone':'Norte','operation':'Venta','status':'Disponible','currency':'USD','price':90000,'advisorIds':[self.b['id']]})

    def setup_admin(self):
        r=request('POST','/api/auth/setup',{'username':'admin','name':'Administración','password':'unit-test-password'},cookie='')
        self.assertEqual(r['status'],201,r)
        flows.AUTH_COOKIE=self.cookie(r)
        return r['data']['user']
    def cookie(self,r): return next(v.split(';')[0] for k,v in r['headers'] if k=='Set-Cookie')
    def create_advisor(self,username,name):
        r=request('POST','/api/users',{'username':username,'name':name,'password':'unit-test-password','role':'admin'})
        self.assertEqual(r['status'],201,r)
        self.assertEqual(r['data']['role'],'advisor')
        return r['data']
    def login(self,username):
        r=request('POST','/api/auth/login',{'username':username,'password':'unit-test-password'},cookie='')
        self.assertEqual(r['status'],200,r)
        return self.cookie(r)
    def create(self,kind,data,cookie=None):
        r=request('POST','/api/'+kind,data,cookie=cookie)
        self.assertEqual(r['status'],201,r)
        return r['data']
    def visit(self):
        return self.create('visits',{'clientId':self.client['id'],'propertyId':self.property['id'],'date':'2026-10-13T10:00','advisor':'Forged name'},self.ca)

    def test_first_setup_session_cookie_password_storage_and_legacy_data(self):
        self.assertEqual(request('GET','/api/state',cookie='')['status'],401)
        me=request('GET','/api/auth/me',cookie='')['data']
        self.assertTrue(me['initialized']);self.assertIsNone(me['user'])
        self.assertEqual(request('POST','/api/auth/setup',{'username':'other','password':'unit-test-password','name':'Other'},cookie='')['status'],409)
        user=request('GET','/api/auth/me',cookie=self.ca)['data']['user']
        self.assertEqual(user['role'],'advisor')
        self.assertNotIn('password_hash',json.dumps(user))
        self.assertNotIn('salt',json.dumps(request('GET','/api/users')['data']))
        with server.db() as conn:
            row=conn.execute('SELECT * FROM users WHERE id=?',(self.a['id'],)).fetchone()
            self.assertNotEqual(row['password_hash'],'unit-test-password')
            # Legacy records remain central-only until assigned; there is no destructive migration.
            server.put(conn,'clients',{'id':'legacy','name':'Cliente anterior','role':'Comprador','currency':'USD'})
        self.assertEqual(request('GET','/api/clients/legacy')['status'],200)
        self.assertEqual(request('GET','/api/clients/legacy',cookie=self.ca)['status'],404)
        request('POST','/api/assign',{'kind':'clients','id':'legacy','advisorId':self.a['id']})
        self.assertEqual(request('GET','/api/clients/legacy',cookie=self.ca)['status'],200)
        login=request('POST','/api/auth/login',{'username':'ana','password':'unit-test-password'},cookie='')
        cookie_header=next(v for k,v in login['headers'] if k=='Set-Cookie')
        self.assertIn('HttpOnly',cookie_header);self.assertIn('SameSite=Strict',cookie_header)
        request('POST','/api/auth/logout',cookie=self.ca)
        self.assertEqual(request('GET','/api/state',cookie=self.ca)['status'],401)

    def test_scoped_lists_direct_reads_and_protected_files(self):
        v=self.visit()
        f=request('POST',f"/api/files?recordId={v['id']}&name=visit.webm",raw=b'unit-test-audio',mime='audio/webm',cookie=self.ca)['data']
        state=request('GET','/api/state',cookie=self.ca)['data']
        self.assertEqual([c['id'] for c in state['clients']],[self.client['id']])
        self.assertEqual([p['id'] for p in state['properties']],[self.property['id']])
        self.assertEqual(len(state['files']),1)
        other=request('GET','/api/state',cookie=self.cb)['data']
        self.assertEqual(other['clients'],[]);self.assertEqual(other['visits'],[]);self.assertEqual(other['files'],[])
        for path in ('/api/clients/'+self.client['id'],'/api/visits/'+v['id'],'/api/files/'+f['id'],'/api/matches/'+self.client['id']):
            self.assertEqual(request('GET',path,cookie=self.cb)['status'],404,path)
        self.assertEqual(request('POST','/api/ask',{'clientId':self.client['id'],'question':'Resumen'},cookie=self.cb)['status'],404)
        self.assertEqual(request('PATCH','/api/clients/'+self.client['id'],{'notes':'Forbidden'},cookie=self.cb)['status'],404)
        self.assertEqual(request('POST','/api/files?recordId='+self.client['id'],raw=b'test',mime='text/plain',cookie=self.cb)['status'],404)
        with server.db() as conn: server.put(conn,'transcription_jobs',{'id':'job-private','fileId':f['id']})
        self.assertEqual(request('GET','/api/transcribe/job-private',cookie=self.cb)['status'],404)
        self.assertEqual(request('POST','/api/transcribe',{'fileId':f['id']},cookie=self.cb)['status'],404)
        matches=request('GET','/api/matches/'+self.client['id'],cookie=self.ca)['data']['matches']
        self.assertEqual([m['property']['id'] for m in matches],[self.property['id']])

    def test_advisor_cannot_escalate_reassign_or_change_settings(self):
        actions=[('GET','/api/users',{}),('POST','/api/users',{'username':'evil','password':'unit-test-password','name':'Evil'}),('POST','/api/assign',{'kind':'clients','id':self.client['id'],'advisorId':self.b['id']}),('POST','/api/transcription-settings',{'key':'test-provider-key-never-used'}),('GET','/api/export',{}),('POST','/api/demo',{}),('PATCH','/api/properties/'+self.property['id'],{'price':1}),('DELETE','/api/clients/'+self.client['id'],{})]
        for method,path,body in actions:
            self.assertEqual(request(method,path,body,cookie=self.ca)['status'],403,path)
        self.assertEqual(request('PATCH','/api/clients/'+self.client['id'],{'advisorId':self.b['id']},cookie=self.ca)['status'],403)
        self.assertEqual(request('POST','/api/visits',{'clientId':self.client['id'],'propertyId':self.private['id'],'date':'2026-10-13T10:00'},cookie=self.ca)['status'],404)
        own=self.create('clients',{'name':'Nuevo cliente','role':'Comprador','currency':'USD','createdById':self.b['id']},self.ca)
        self.assertEqual(own['advisorId'],self.a['id']);self.assertEqual(own['createdById'],self.a['id'])
        cfg=request('GET','/api/config',cookie=self.ca)['data']
        self.assertEqual(cfg['role'],'advisor');self.assertIsNone(cfg['transcriptionSetup'])
        self.assertEqual(request('POST','/api/files?recordId='+self.property['id'],raw=b'doc',mime='text/plain',cookie=self.ca)['status'],403)

    def test_native_agent_login_and_server_permissions(self):
        path='/api/auth/agent-login'
        denied=request('POST',path,{'username':'admin','password':'unit-test-password'},cookie='')
        self.assertEqual(denied['status'],403)
        self.assertFalse(any(k=='Set-Cookie' for k,v in denied['headers']))
        with server.db() as conn:
            conn.execute("INSERT INTO workspaces VALUES('solo-native','Solo','independent',1,0,'2026-10-01')")
            accounts.create_user(conn,{'username':'solo-native','name':'Solo','password':'unit-test-password'},'advisor','2026-10-01','solo-native','independent')
        try:
            solo=request('POST',path,{'username':'solo-native','password':'unit-test-password'},cookie='')
            self.assertEqual(solo['status'],403)
            self.assertFalse(any(k=='Set-Cookie' for k,v in solo['headers']))
            allowed=request('POST',path,{'username':'ana','password':'unit-test-password'},cookie='')
            self.assertEqual(allowed['status'],200,allowed)
            token=self.cookie(allowed)
            for method,endpoint,body in [
                ('GET','/api/users',{}),('GET','/api/export',{}),
                ('POST','/api/assign',{'kind':'clients','id':self.client['id'],'advisorId':self.b['id']}),
                ('PATCH','/api/properties/'+self.property['id'],{'price':1}),
                ('POST','/api/ai-settings',{'provider':'openai','key':'unused-test-key'}),
            ]:
                self.assertEqual(request(method,endpoint,body,cookie=token)['status'],403,endpoint)
            own=self.create('clients',{'name':'Cliente nativo','role':'Comprador','currency':'BOB','needs':[],'zones':[]},token)
            self.assertEqual(own['advisorId'],self.a['id'])
            self.assertEqual(request('GET','/api/clients/'+own['id'],cookie=self.cb)['status'],404)
            request('PATCH','/api/users/'+self.a['id'],{'active':False})
            self.assertEqual(request('GET','/api/state',cookie=token)['status'],401)
        finally:
            with server.db() as conn:
                conn.execute("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE workspace_id='solo-native')")
                conn.execute("DELETE FROM users WHERE workspace_id='solo-native'")
                conn.execute("DELETE FROM workspaces WHERE id='solo-native'")

    def test_native_audio_is_idempotent_and_scoped(self):
        import uuid
        v=self.visit();path='/api/visits/'+v['id']+'/agent-audio'
        raw=b'\x00\x00\x00\x18ftypM4A '+b'fixture'
        key=str(uuid.uuid4())
        def upload(cookie=self.ca,payload=raw,request_key=key):
            return request('POST',path,raw=payload,mime='audio/mp4',cookie=cookie,
                           extra_headers={'Idempotency-Key':request_key})
        self.assertEqual(upload()['status'],409)
        self.assertEqual(request('PATCH','/api/visits/'+v['id'],{'recordingConsentAt':'2026-10-13T10:00:00'},cookie=self.ca)['status'],200)
        self.assertEqual(upload(self.cb)['status'],404)
        self.assertEqual(upload(flows.AUTH_COOKIE)['status'],403)
        first=upload();self.assertEqual(first['status'],201,first)
        replay=upload();self.assertEqual(replay['status'],200,replay)
        self.assertEqual(first['data']['audioId'],replay['data']['audioId'])
        self.assertEqual(upload(payload=raw+b'other')['status'],409)
        self.assertEqual(upload(request_key=str(uuid.uuid4()))['status'],409)
        with server.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM files WHERE record_id=?',(v['id'],)).fetchone()[0],1)
        self.assertEqual(request('GET','/api/files/'+first['data']['audioId'],cookie=self.cb)['status'],404)
        self.assertEqual(request('GET','/api/files/'+first['data']['audioId'])['status'],200)

    def test_agent_attachments_scope_format_and_replay(self):
        import uuid
        rid=self.client['id']
        path='/api/clients/'+rid+'/agent-attachments?name=evidence.pdf'
        payload=b'%PDF-1.7 fixture'
        key=str(uuid.uuid4())
        def upload(path=path,cookie=self.ca,raw=payload,mime='application/pdf',request_key=key):
            return request('POST',path,raw=raw,mime=mime,cookie=cookie,
                           extra_headers={'Idempotency-Key':request_key})
        self.assertEqual(upload(cookie=self.cb)['status'],404)
        self.assertEqual(upload(cookie=flows.AUTH_COOKIE)['status'],403)
        self.assertEqual(upload(raw=b'not a pdf document')['status'],400)
        self.assertEqual(upload(mime='text/html')['status'],400)
        first=upload();self.assertEqual(first['status'],201,first)
        replay=upload();self.assertEqual(replay['status'],200,replay)
        self.assertEqual(first['data']['id'],replay['data']['id'])
        self.assertEqual(upload(raw=payload+b'other')['status'],409)
        fid=first['data']['id']
        self.assertEqual(request('GET','/api/files/'+fid,cookie=self.cb)['status'],404)
        self.assertEqual(request('GET','/api/files/'+fid)['status'],200)
        self.assertEqual(request('GET','/api/files/'+fid,cookie=self.ca)['status'],200)
        self.assertEqual(upload('/api/properties/'+self.property['id']+'/agent-attachments')['status'],404)
        with server.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM files WHERE record_id=?',(rid,)).fetchone()[0],1)
        v=self.visit()
        visit_path='/api/visits/'+v['id']+'/agent-attachments?name=visit.pdf'
        self.assertEqual(upload(visit_path,request_key=str(uuid.uuid4()))['status'],201)
        with server.db() as conn:
            row=server.record(conn,v['id'],'visits')
            row['status']='Confirmada'
            server.put(conn,'visits',row)
        self.assertEqual(upload(visit_path,request_key=str(uuid.uuid4()))['status'],409)

    def test_agent_private_preview_scope_and_integrity(self):
        import uuid
        path='/api/clients/'+self.client['id']+'/agent-attachments?name=fixture.pdf'
        payload=b'%PDF-1.7 fixture'
        saved=request('POST',path,raw=payload,mime='application/pdf',cookie=self.ca,
                      extra_headers={'Idempotency-Key':str(uuid.uuid4())})
        self.assertEqual(saved['status'],201,saved)
        fid=saved['data']['id'];preview='/api/files/'+fid+'/agent-preview'
        self.assertEqual(request('GET',preview,cookie=self.cb)['status'],404)
        self.assertEqual(request('GET',preview,cookie='')['status'],401)
        self.assertEqual(request('GET',preview,cookie=flows.AUTH_COOKIE)['status'],403)
        response=request('GET',preview,cookie=self.ca)
        self.assertEqual(response['status'],200,response)
        self.assertEqual(response['data'],payload)
        self.assertEqual(response['mime'],'application/pdf')
        with server.db() as conn:
            conn.execute('UPDATE files SET size=size+1 WHERE id=?',(fid,))
        self.assertEqual(request('GET',preview,cookie=self.ca)['status'],409)
        with server.db() as conn:
            conn.execute('UPDATE files SET size=?,mime=? WHERE id=?',(len(payload),'audio/mp4',fid))
        self.assertEqual(request('GET',preview,cookie=self.ca)['status'],415)

    def test_agent_client_edit_and_calendar_scope(self):
        cid=self.client['id']
        patch={'name':'Cliente actualizado','email':'fixture@example.test','currency':'BOB',
               'budget':250000,'bedrooms':2,'zones':['Centro'],'needs':['Ascensor']}
        saved=request('PATCH','/api/clients/'+cid,patch,cookie=self.ca)
        self.assertEqual(saved['status'],200,saved)
        self.assertEqual(saved['data']['advisorId'],self.a['id'])
        self.assertEqual(saved['data']['budget'],250000)
        self.assertEqual(request('PATCH','/api/clients/'+cid,patch,cookie=self.cb)['status'],404)
        self.assertEqual(request('GET','/api/clients/'+cid)['data']['needs'],['Ascensor'])
        event={'title':'Llamar al cliente','date':'2026-12-04T10:30','type':'Seguimiento',
               'status':'Pendiente','clientId':cid,'propertyId':self.property['id'],'notes':'Confirmar horario'}
        e=self.create('events',event,self.ca)
        self.assertEqual(e['advisorId'],self.a['id'])
        self.assertEqual(request('POST','/api/events',event,cookie=self.cb)['status'],404)
        self.assertEqual(request('POST','/api/events',{**event,'propertyId':self.private['id']},cookie=self.ca)['status'],404)
        endpoint='/api/events/'+e['id']
        self.assertEqual(request('PATCH',endpoint,{'status':'Completada'},cookie=self.cb)['status'],404)
        self.assertEqual(request('PATCH',endpoint,{'advisorId':self.b['id']},cookie=self.ca)['status'],403)
        self.assertEqual(request('PATCH',endpoint,{'status':'Completada'},cookie=self.ca)['status'],200)
        self.assertEqual(request('GET',endpoint)['data']['status'],'Completada')

    def test_agent_opportunity_scope(self):
        body={'clientId':self.client['id'],'propertyId':self.property['id'],'stage':'Contacto','currency':'BOB','value':250000,'notes':'Coordinar visita'}
        operation=self.create('operations',body,self.ca)
        self.assertEqual(operation['advisorId'],self.a['id'])
        endpoint='/api/operations/'+operation['id']
        self.assertEqual(request('GET',endpoint,cookie=self.cb)['status'],404)
        self.assertEqual(request('PATCH',endpoint,{'stage':'Oferta'},cookie=self.cb)['status'],404)
        self.assertEqual(request('POST','/api/operations',{**body,'propertyId':self.private['id']},cookie=self.ca)['status'],404)
        self.assertEqual(request('PATCH',endpoint,{'advisorId':self.b['id']},cookie=self.ca)['status'],403)
        self.assertEqual(request('PATCH',endpoint,{'stage':'Oferta','value':240000},cookie=self.ca)['status'],200)
        self.assertEqual(request('GET',endpoint)['data']['stage'],'Oferta')
        self.assertEqual(request('PATCH',endpoint,{'stage':'Cierre'},cookie=self.ca)['status'],200)
        self.assertEqual(request('GET','/api/properties/'+self.property['id'])['data']['status'],'Disponible')

    def test_agent_sheet_draft_validation_and_atomic_confirmation(self):
        v=self.visit();path='/api/visits/'+v['id']
        sheet={'summary':'Visita revisada','budget':120000,'offer':110000,'currency':'BOB',
               'interest':'Medio','needs':['Ascensor'],'nextStep':'Llamar','followUp':'2026-12-05'}
        self.assertEqual(request('PATCH',path,{'sheet':sheet},cookie=self.cb)['status'],404)
        for invalid in ({**sheet,'offer':True},{**sheet,'needs':[{'bad':'value'}]},
                        {**sheet,'followUp':'2026-02-30'},{**sheet,'interest':'Inventado'}):
            self.assertEqual(request('PATCH',path,{'sheet':invalid},cookie=self.ca)['status'],400)
        saved=request('PATCH',path,{'sheet':sheet},cookie=self.ca)
        self.assertEqual(saved['status'],200,saved)
        self.assertEqual(saved['data']['status'],'Borrador')
        self.assertEqual(request('GET',path)['data']['sheet']['offer'],110000)
        self.assertEqual(request('POST',path+'/confirm',{'sheet':{**sheet,'currency':None},'updateClient':True},cookie=self.ca)['status'],400)
        self.assertEqual(request('POST',path+'/confirm',{'sheet':{**sheet,'nextStep':None},'createFollowUp':True},cookie=self.ca)['status'],400)
        self.assertEqual(request('GET',path)['data']['status'],'Borrador')
        confirmed=request('POST',path+'/confirm',{'sheet':sheet,'updateClient':True,'createFollowUp':True},cookie=self.ca)
        self.assertEqual(confirmed['status'],200,confirmed)
        self.assertEqual(confirmed['data']['sheet']['offer'],110000)
        self.assertEqual(request('GET','/api/clients/'+self.client['id'])['data']['budget'],120000)
        self.assertEqual(request('PATCH',path,{'sheet':sheet},cookie=self.ca)['status'],409)
        self.assertEqual(request('POST',path+'/confirm',{'sheet':sheet},cookie=self.ca)['status'],409)

    def test_visit_confirmation_and_transfer_preserve_authorship(self):
        v=self.visit()
        self.assertEqual(v['advisor'],'Ana Asesora');self.assertEqual(v['recordedById'],self.a['id'])
        sheet={'summary':'Busca dos dormitorios','needs':['Dos dormitorios'],'zones':[],'likes':[],'objections':[],'questions':[],'agreements':[],'nextStep':'Llamar al cliente','followUp':'2026-10-14','budget':85000,'currency':'USD'}
        confirmed=request('POST',f"/api/visits/{v['id']}/confirm",{'sheet':sheet,'updateClient':True,'createFollowUp':True},cookie=self.ca)
        self.assertEqual(confirmed['status'],200,confirmed)
        self.assertEqual(confirmed['data']['confirmedById'],self.a['id'])
        event=request('GET','/api/state',cookie=self.ca)['data']['events'][0]
        self.assertEqual(event['advisorId'],self.a['id'])
        self.assertEqual(request('GET','/api/state')['data']['visits'][0]['status'],'Confirmada')
        self.assertEqual(request('POST','/api/assign',{'kind':'properties','id':self.property['id'],'advisorIds':[self.b['id']]})['status'],400)
        transfer=request('POST','/api/assign',{'kind':'clients','id':self.client['id'],'advisorId':self.b['id']})
        self.assertEqual(transfer['status'],200,transfer)
        self.assertEqual(request('GET','/api/visits/'+v['id'],cookie=self.ca)['status'],404)
        moved=request('GET','/api/visits/'+v['id'],cookie=self.cb)['data']
        self.assertEqual(moved['advisorId'],self.b['id'])
        self.assertEqual(moved['advisor'],'Ana Asesora')
        self.assertEqual(moved['recordedById'],self.a['id'])
        self.assertEqual(moved['confirmedById'],self.a['id'])
        self.assertEqual(request('GET','/api/events/'+event['id'],cookie=self.cb)['data']['advisorId'],self.b['id'])

    def test_disable_reset_expiration_and_csrf(self):
        self.assertEqual(request('POST','/api/users',{},origin='https://evil.test')['status'],403)
        self.assertEqual(request('POST','/api/auth/login',{},cookie='',origin='https://evil.test')['status'],403)
        r=request('PATCH','/api/users/'+self.a['id'],{'active':False})
        self.assertEqual(r['status'],200,r)
        self.assertEqual(request('GET','/api/state',cookie=self.ca)['status'],401)
        self.assertEqual(request('POST','/api/auth/login',{'username':'ana','password':'unit-test-password'},cookie='')['status'],401)
        request('PATCH','/api/users/'+self.a['id'],{'active':True,'password':'changed-test-password'})
        self.assertEqual(request('POST','/api/auth/login',{'username':'ana','password':'unit-test-password'},cookie='')['status'],401)
        self.assertEqual(request('POST','/api/auth/login',{'username':'ana','password':'changed-test-password'},cookie='')['status'],200)
        with patch('accounts.time.time',return_value=9999999999):
            self.assertEqual(request('GET','/api/state',cookie=self.cb)['status'],401)
        for _ in range(8): request('POST','/api/auth/login',{'username':'unknown','password':'bad'},cookie='')
        self.assertEqual(request('POST','/api/auth/login',{'username':'unknown','password':'bad'},cookie='')['status'],429)

    def test_transfer_grants_required_property_and_blocks_forged_audio_links(self):
        request('POST','/api/assign',{'kind':'properties','id':self.property['id'],'advisorIds':[self.a['id']]})
        v=self.visit()
        request('POST','/api/assign',{'kind':'clients','id':self.client['id'],'advisorId':self.b['id']})
        p=request('GET','/api/properties/'+self.property['id'],cookie=self.cb)
        self.assertEqual(p['status'],200)
        self.assertIn(self.b['id'],p['data']['advisorIds'])
        other=self.create('visits',{'clientId':self.client['id'],'propertyId':self.property['id'],'date':'2026-10-14T10:00'},self.cb)
        f=request('POST',f"/api/files?recordId={other['id']}",raw=b'audio',mime='audio/webm',cookie=self.cb)['data']
        self.assertEqual(request('PATCH','/api/visits/'+v['id'],{'audioId':f['id']},cookie=self.cb)['status'],400)

if __name__=='__main__': unittest.main()
