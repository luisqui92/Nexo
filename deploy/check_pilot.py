#!/usr/bin/env python3
"""Read-only CRM acceptance check (except login/logout sessions). No provider calls."""
import getpass
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request

BASE='https://app.chatgo.ia.bo'
TIMEOUT=20

class CheckFailed(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

class Session:
    def __init__(self):
        self.jar=http.cookiejar.CookieJar()
        self.http=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPCookieProcessor(self.jar))

    def request(self,path,body=None,expected=200):
        data=None if body is None else json.dumps(body).encode()
        req=urllib.request.Request(BASE+path,data=data,headers={'Accept':'application/json',
            'Content-Type':'application/json','Origin':BASE})
        try:
            with self.http.open(req,timeout=TIMEOUT) as response:
                status=response.status
                raw=response.read(8*1024*1024+1)
        except urllib.error.HTTPError as exc:
            status=exc.code
            raw=exc.read(4096)
            exc.close()
        if status!=expected:
            raise CheckFailed(f'{path}: HTTP {status}; esperado {expected}')
        if len(raw)>8*1024*1024:
            raise CheckFailed('Respuesta superior al límite de prueba.')
        return json.loads(raw)

    def login(self,label,role):
        user=input(f'Usuario {label}: ').strip()
        password=getpass.getpass(f'Contraseña {label}: ')
        result=self.request('/api/auth/login',{'username':user,'password':password})
        profile=result.get('user',{})
        if profile.get('role')!=role:
            raise CheckFailed(f'{label}: rol incorrecto')
        cookies=[c for c in self.jar if c.name=='nexo_session']
        if len(cookies)!=1 or not cookies[0].secure:
            raise CheckFailed('Cookie de sesión segura ausente')
        identity=self.request('/api/auth/me')['user']
        if identity['id']!=profile['id']:
            raise CheckFailed('Sesión no coincide')
        return identity

    def close(self):
        try:
            self.request('/api/auth/logout',{})
        except Exception:
            print('Aviso: no se pudo cerrar una sesión de prueba.',file=sys.stderr)
        finally:
            self.jar.clear()

def require(condition,message):
    if not condition:
        raise CheckFailed(message)

def check_portfolio(profile,state):
    uid=profile['id'];wid=profile['workspaceId']
    seen=set()
    for kind in ('clients','properties','visits','operations','events'):
        for record in state.get(kind,[]):
            require(record.get('workspaceId',wid)==wid,'Registro de otro espacio')
            if kind=='properties':
                require(uid in record.get('advisorIds',[]),'Inmueble no asignado')
            else:
                require(record.get('advisorId')==uid,'Expediente no asignado')
            seen.add(record['id'])
    for f in state.get('files',[]):
        require(f['record_id'] in seen,'Archivo sin expediente visible')
    return seen

def main():
    if not sys.stdin.isatty():
        raise CheckFailed('Ejecutá desde terminal interactiva.')
    guest=Session()
    require(guest.request('/healthz').get('ok') is True,'Health no disponible')
    guest.request('/api/state',expected=401)
    # Use deliberately invalid registration data, never create an account.
    guest.request('/api/public/register',{},expected=403)
    print('OK HTTPS, health, autenticación requerida y registro cerrado.')
    sessions=[]
    try:
        profiles=[];states=[]
        for label,role in [('gerencia','admin'),('agente 1','advisor'),('agente 2','advisor')]:
            session=Session();sessions.append(session)
            profiles.append(session.login(label,role))
            states.append(session.request('/api/state'))
        require(len({p['id'] for p in profiles})==3,'Usá tres cuentas distintas.')
        require(len({p['workspaceId'] for p in profiles})==1,'Las cuentas deben ser de la misma inmobiliaria.')
        for p,s in zip(profiles[1:],states[1:]):
            check_portfolio(p,s)
        for i,j in [(1,2),(2,1)]:
            other={r['id'] for r in states[j].get('clients',[])}
            own={r['id'] for r in states[i].get('clients',[])}
            require(not own & other,'Clientes visibles para dos agentes.')
            for rid in other:
                # One representative negative access check, no record data logged.
                sessions[i].request('/api/clients/'+urllib.parse.quote(rid,safe=''),expected=404)
                break
        ready=sessions[0].request('/api/readiness')
        require(ready.get('storage') is True,'Almacenamiento no disponible')
        require(not ready.get('presentation'),'No usar modo demostración en servidor')
        require(ready.get('accounts',0)>=2,'Faltan agentes activos')
        print('OK roles, sesiones y permisos de expedientes.')
        print('IA configurada:',bool(ready.get('ai')),'; audio configurado:',bool(ready.get('transcription')))
        if not all(states[i].get('clients') for i in (1,2)):
            print('PENDIENTE: asignar un cliente a cada agente para validar acceso cruzado con datos.')
        print('No se envió audio ni se llamó a OpenAI. Falta prueba funcional desde Android.')
    finally:
        for session in sessions:
            session.close()

if __name__=='__main__':
    import urllib.parse
    try:
        main()
    except (CheckFailed,OSError,ValueError,KeyError,TypeError,KeyboardInterrupt) as exc:
        if isinstance(exc,CheckFailed):
            print('FALLO:',str(exc),file=sys.stderr)
        else:
            print('FALLO: conexión, respuesta o entrada inválida.',file=sys.stderr)
        sys.exit(1)
