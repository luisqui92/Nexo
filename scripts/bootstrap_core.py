#!/usr/bin/env python3
"""Initialize a dedicated empty Core v2 database or apply tracked append-only migrations.

Use a trusted maintenance connection, with application and workers stopped.
Never adopt an untracked schema, never edit a previously applied migration.
"""
import argparse
import getpass
import hashlib
import os
from pathlib import Path
import re
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import accounts

ROOT=Path(__file__).resolve().parents[1]
MIGRATIONS=ROOT/'migrations/postgres'
ROLE_NAMES=('nexo_crm_reader','nexo_client_writer','nexo_ai_worker','nexo_provider_worker','nexo_authenticator','nexo_market_public')

def files(directory=MIGRATIONS):
    result=[]
    for n,p in enumerate(sorted(Path(directory).glob('*.sql')),1):
        if not re.fullmatch(fr'{n:04d}_[a-z0-9_]+\.sql',p.name):
            raise ValueError('Secuencia de migraciones inválida.')
        raw=p.read_bytes()
        result.append((p.name,hashlib.sha256(raw).hexdigest(),raw.decode('utf-8')))
    if not result: raise ValueError('No hay migraciones.')
    return result

def bootstrap(dsn,expected_db,*,directory=MIGRATIONS):
    import psycopg
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}',expected_db) or expected_db in ('postgres','template0','template1'):
        raise ValueError('Nombre de base dedicada requerido.')
    migrations=files(directory)
    with psycopg.connect(dsn) as conn:
        conn.execute("SET LOCAL lock_timeout='10s'")
        conn.execute("SET LOCAL statement_timeout='120s'")
        if conn.execute('SELECT current_database()').fetchone()[0]!=expected_db:
            raise ValueError('Destino de migración distinto al confirmado.')
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('nexo-core-migrations-v1',0))")
        trusted=conn.execute('SELECT rolsuper FROM pg_roles WHERE rolname=current_user').fetchone()
        if not trusted or not trusted[0]:
            raise ValueError('Instalación inicial requiere operador PostgreSQL de cluster dedicado.')
        schema,ledger=conn.execute("SELECT to_regnamespace('nexo'),to_regclass('nexo.schema_migrations')").fetchone()
        if schema is None:
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname=ANY(%s)",(list(ROLE_NAMES),)).fetchone():
                raise ValueError('Roles Nexo existentes; no reutilizar cluster sin revisión.')
            if conn.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
              WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_%'
              AND c.relkind IN ('r','p','v','m','f','S') LIMIT 1""").fetchone():
                raise ValueError('La base inicial no está vacía.')
            name,sha,sql=migrations[0]
            conn.execute(sql)
            conn.execute("""CREATE TABLE nexo.schema_migrations (
                name text PRIMARY KEY, sha256 text NOT NULL CHECK(length(sha256)=64),
                applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
            conn.execute('REVOKE ALL ON nexo.schema_migrations FROM PUBLIC')
            conn.execute('INSERT INTO nexo.schema_migrations(name,sha256) VALUES(%s,%s)',(name,sha))
            applied=[(name,sha)]
            new=1
        else:
            if ledger is None: raise ValueError('Esquema anterior sin historial; no se adopta automáticamente.')
            applied=conn.execute('SELECT name,sha256 FROM nexo.schema_migrations ORDER BY name').fetchall()
            if not applied: raise ValueError('Historial vacío.')
            new=0
        expected=[(name,sha) for name,sha,_ in migrations[:len(applied)]]
        if applied!=expected or len(applied)>len(migrations):
            raise ValueError('Historial de migración no coincide con el código.')
        for name,sha,sql in migrations[len(applied):]:
            conn.execute(sql)
            conn.execute('INSERT INTO nexo.schema_migrations(name,sha256) VALUES(%s,%s)',(name,sha))
            new+=1
        # Release metadata only; never grant mutation of the migration ledger.
        conn.execute('GRANT SELECT ON nexo.schema_migrations TO nexo_crm_reader')
        return {'applied':new,'version':migrations[-1][0],'total':len(migrations)}

def provision_first_agency(dsn,expected_db,*,company,username,name,password):
    import psycopg
    from scripts.postgres_backup import owner_required
    company=company.strip();username=username.strip().lower();name=name.strip()
    if not 1<=len(company)<=120 or not 1<=len(name)<=120 or not re.fullmatch(r'[a-z0-9_.@-]{1,60}',username):
        raise ValueError('Datos de empresa o usuario inválidos.')
    if any(ord(x)<32 or ord(x)==127 for x in company+name):
        raise ValueError('Texto inválido.')
    digest,salt=accounts.password_values(password)
    with psycopg.connect(dsn) as conn:
        if conn.execute('SELECT current_database()').fetchone()[0]!=expected_db:
            raise ValueError('Base distinta al destino confirmado.')
        owner_required(conn)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('nexo-core-migrations-v1',0))")
        if conn.execute('SELECT 1 FROM nexo.workspaces LIMIT 1').fetchone():
            raise ValueError('Ya existen inmobiliarias; no se reemplazan ni se crean por este comando.')
        wid,uid=str(uuid.uuid4()),str(uuid.uuid4())
        stamp=conn.execute("""SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"')""").fetchone()[0]
        conn.execute("INSERT INTO nexo.workspaces VALUES(%s,%s,'agency',1,0,%s)",(wid,company,stamp))
        conn.execute("""INSERT INTO nexo.users(id,username,name,role,password_hash,salt,active,created,email,phone,title,
            avatar_color,avatar_updated,workspace_id,workspace_kind,platform_admin)
            VALUES(%s,%s,%s,'admin',%s,%s,1,%s,'','','','#164d45','',%s,'agency','0')""",
            (uid,username,name,digest,salt,stamp,wid))
        # No paid processing or unlimited growth on an unconfigured pilot.
        conn.execute("""INSERT INTO nexo.workspace_subscriptions(workspace_id,plan_code,status,advisor_limit,
            client_limit,property_limit,analysis_attempts,analysis_characters,provider_budget,transcription_calls,transcription_bytes)
            VALUES(%s,'pilot-unconfigured','restricted',0,0,0,0,0,0,0,0)""",(wid,))
        conn.execute("""INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
            VALUES('operator_first_agency_v2',%s,%s,%s,NULL)""",(uid,stamp,wid))
        return {'workspaceId':wid,'managerId':uid,'status':'restricted'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('migrate','first-agency'))
    parser.add_argument('--database',required=True)
    parser.add_argument('--confirm-stopped',action='store_true',required=True)
    args=parser.parse_args()
    dsn=os.environ.get('NEXO_MAINTENANCE_DSN')
    if not dsn: parser.error('Falta NEXO_MAINTENANCE_DSN.')
    try:
        if args.action=='migrate':
            print(bootstrap(dsn,args.database))
        else:
            if not sys.stdin.isatty(): raise ValueError('Terminal interactiva requerida.')
            company=input('Inmobiliaria: ')
            username=input('Usuario de gerencia: ')
            name=input('Nombre: ')
            password=getpass.getpass('Contraseña: ')
            if password!=getpass.getpass('Repetir: '): raise ValueError('Contraseñas distintas.')
            print(provision_first_agency(dsn,args.database,company=company,username=username,name=name,password=password))
    except Exception as exc:
        raise SystemExit('Operación no completada; revisá destino, permisos, historial y datos ('+type(exc).__name__+').') from None

if __name__=='__main__': main()
