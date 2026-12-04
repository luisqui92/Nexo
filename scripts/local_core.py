#!/usr/bin/env python3
"""Local development only: PostgreSQL in Docker, Core v2 on host loopback."""
import argparse
import getpass
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.bootstrap_core import bootstrap,provision_first_agency

ROOT=Path(__file__).resolve().parents[1]
ENVFILE=ROOT/'.env.nexo-local'
COMPOSE=ROOT/'deploy/core-local.compose.yaml'
DB='nexo_local'
FIELDS=('NEXO_LOCAL_OWNER_PASSWORD','NEXO_LOCAL_RUNTIME_PASSWORD','NEXO_LOCAL_GATE')

def load_secrets(path=ENVFILE,*,create=False):
    path=Path(path)
    if not path.exists():
        if not create: raise ValueError('Primero ejecutá setup.')
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',encoding='ascii') as out:
            for key in FIELDS:
                out.write(key+'='+secrets.token_hex(32)+'\n')
    raw=path.read_text(encoding='ascii').splitlines()
    values={}
    for line in raw:
        key,sep,value=line.partition('=')
        if not sep or key not in FIELDS or key in values or not re.fullmatch(r'[0-9a-f]{64}',value):
            raise ValueError('Archivo local de credenciales inválido; no se reemplaza.')
        values[key]=value
    if set(values)!=set(FIELDS): raise ValueError('Credenciales locales incompletas.')
    if os.name!='nt' and path.stat().st_mode&0o077:
        raise ValueError('Protegé el archivo local con chmod 600.')
    return values

def dsn(values,owner=False):
    user='nexo_local_owner' if owner else 'nexo_api_runtime'
    password=values['NEXO_LOCAL_OWNER_PASSWORD' if owner else 'NEXO_LOCAL_RUNTIME_PASSWORD']
    return f'host=127.0.0.1 port=55432 dbname={DB} user={user} password={password} connect_timeout=5'

def docker(*args,values):
    # Explicit environment wins over any .env/project from another checkout.
    env={**os.environ,**values}
    return subprocess.run(['docker','compose','--project-name','nexo-core-local','--env-file',str(ENVFILE),
        '-f',str(COMPOSE),*args],cwd=ROOT,env=env,check=True,timeout=300)

def setup(values):
    import psycopg
    from psycopg import sql
    from nexo_api.private_service import preflight
    docker('up','-d','--wait',values=values)
    owner=dsn(values,True)
    print(bootstrap(owner,DB))
    with psycopg.connect(owner) as conn:
        role=conn.execute("SELECT 1 FROM pg_roles WHERE rolname='nexo_api_runtime'").fetchone()
        if role is None:
            conn.execute(sql.SQL("CREATE ROLE nexo_api_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(sql.Literal(values['NEXO_LOCAL_RUNTIME_PASSWORD'])))
            conn.execute('GRANT nexo_client_writer,nexo_authenticator TO nexo_api_runtime')
        existing=conn.execute('SELECT 1 FROM nexo.workspaces LIMIT 1').fetchone()
    preflight(dsn(values),DB)
    if existing is None:
        if not sys.stdin.isatty(): raise ValueError('Creación de agencia requiere terminal interactiva.')
        company=input('Nombre de inmobiliaria de prueba: ')
        username=input('Usuario de gerencia: ')
        name=input('Nombre de gerente: ')
        password=getpass.getpass('Contraseña de gerencia: ')
        if password!=getpass.getpass('Repetir contraseña: '): raise ValueError('Contraseñas distintas.')
        agency=provision_first_agency(owner,DB,company=company,username=username,name=name,password=password)
        # Local test allowances only, with all AI/provider/transcription caps at zero.
        with psycopg.connect(owner) as conn:
            conn.execute("""UPDATE nexo.workspace_subscriptions SET plan_code='local-test',status='active',
                advisor_limit=20,client_limit=10000,property_limit=10000 WHERE workspace_id=%s AND plan_code='pilot-unconfigured'""",(agency['workspaceId'],))
        print('Agencia local creada; IA de pago desactivada.')
    else:
        print('Datos existentes conservados; no se modifican cuentas ni cupos.')
    print('Local listo. Ejecutá python scripts/local_core.py start.')

def start(values):
    from nexo_api.private_service import config,preflight
    from nexo_api.app import create_app
    import uvicorn
    # Never inherit maintenance DSN or paid-provider configuration.
    env={'NEXO_CORE_DSN':dsn(values),'NEXO_CORE_DATABASE':DB,
         'NEXO_CORE_GATE':values['NEXO_LOCAL_GATE'],'NEXO_CORE_POOL_SIZE':'4'}
    connection,db,gate,size=config(env)
    preflight(connection,db)
    uvicorn.run(create_app(postgres_dsn=connection,basic_password=gate,pool_max_size=size,
        enable_client_writes=True,enable_agent_auth=True,enable_manager_auth=True),
        host='127.0.0.1',port=8081,proxy_headers=False,access_log=False,
        limit_concurrency=24,timeout_keep_alive=5)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('setup','start','stop-db','status'))
    action=parser.parse_args().action
    try:
        values=load_secrets(create=action=='setup')
        if action=='setup': setup(values)
        elif action=='start': start(values)
        elif action=='stop-db': docker('stop','postgres',values=values)
        else: docker('ps',values=values)
    except (Exception,KeyboardInterrupt) as exc:
        raise SystemExit('Operación local no completada ('+type(exc).__name__+'). Revisá Docker, dependencias y configuración; no se muestran secretos.') from None

if __name__=='__main__': main()
