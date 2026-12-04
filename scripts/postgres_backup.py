#!/usr/bin/env python3
"""Consistent PostgreSQL schema archive and isolated restore drill; never overwrite a database."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
import uuid

ARCHIVE='nexo.dump'
MANIFEST='manifest.json'

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            h.update(block)
    return h.hexdigest()

def owner_required(conn):
    row=conn.execute("""SELECT r.rolsuper OR r.rolbypassrls,
      n.nspowner=r.oid OR r.rolsuper
      FROM pg_roles r JOIN pg_namespace n ON n.nspname='nexo'
      WHERE r.rolname=current_user""").fetchone()
    if not row or not all(row):
        raise ValueError('Se requiere propietario de nexo con BYPASSRLS; no el usuario de API.')

def counts(conn):
    from psycopg import sql
    names=conn.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='nexo' AND c.relkind IN ('r','p') ORDER BY c.relname""").fetchall()
    if not names: raise ValueError('Esquema nexo vacío.')
    return {name:conn.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier('nexo'),sql.Identifier(name))).fetchone()[0] for (name,) in names}

def run_pg(args,dsn,**kwargs):
    # libpq's PGDATABASE is a database name, not an arbitrary conninfo string.
    # Resolve explicit connection parameters without exposing credentials in argv.
    from psycopg.conninfo import conninfo_to_dict
    keys={
        'host':'PGHOST','hostaddr':'PGHOSTADDR','port':'PGPORT','user':'PGUSER',
        'password':'PGPASSWORD','dbname':'PGDATABASE','sslmode':'PGSSLMODE',
        'connect_timeout':'PGCONNECT_TIMEOUT','sslrootcert':'PGSSLROOTCERT',
        'sslcert':'PGSSLCERT','sslkey':'PGSSLKEY','passfile':'PGPASSFILE',
        'service':'PGSERVICE','sslpassword':'PGSSLPASSWORD',
    }
    values=conninfo_to_dict(dsn)
    if set(values)-set(keys):
        raise ValueError('Parámetros de mantenimiento no compatibles.')
    env={**os.environ}
    env.pop('PGOPTIONS',None)
    env.update({keys[k]:str(v) for k,v in values.items()})
    return subprocess.run(args,env=env,check=True,timeout=900,stderr=subprocess.DEVNULL,**kwargs)

def create_backup(dsn,parent):
    import psycopg
    parent=Path(parent).resolve(strict=True)
    if not parent.is_dir() or stat.S_IMODE(parent.stat().st_mode)&0o077:
        raise ValueError('Directorio de respaldo privado requerido (0700).')
    folder=Path(tempfile.mkdtemp(prefix='nexo-',dir=parent))
    archive=folder/ARCHIVE
    part=folder/(ARCHIVE+'.part')
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            conn.execute('SET LOCAL row_security=off')
            owner_required(conn)
            snapshot=conn.execute('SELECT pg_export_snapshot()').fetchone()[0]
            expected=counts(conn)
            version=conn.execute("SELECT current_setting('server_version_num')").fetchone()[0]
            with part.open('xb') as out:
                os.chmod(part,0o600)
                run_pg(['pg_dump','--format=custom','--schema=nexo','--no-owner','--snapshot='+snapshot],dsn,stdout=out)
                out.flush();os.fsync(out.fileno())
            part.replace(archive)
        manifest={'format':1,'createdAt':datetime.now(timezone.utc).isoformat(),
                  'scope':'nexo_schema_only','serverVersion':version,'sha256':digest(archive),
                  'bytes':archive.stat().st_size,'tables':expected}
        with (folder/MANIFEST).open('x',encoding='utf-8') as stream:
            os.chmod(folder/MANIFEST,0o600)
            json.dump(manifest,stream,sort_keys=True,indent=2)
            stream.flush();os.fsync(stream.fileno())
        return folder
    except BaseException:
        for name in (part,archive,folder/MANIFEST): name.unlink(missing_ok=True)
        folder.rmdir()
        raise

def verify_archive(folder):
    folder=Path(folder).resolve(strict=True)
    manifest=json.loads((folder/MANIFEST).read_text(encoding='utf-8'))
    archive=folder/ARCHIVE
    if manifest.get('format')!=1 or manifest.get('scope')!='nexo_schema_only' or manifest.get('bytes')!=archive.stat().st_size or manifest.get('sha256')!=digest(archive):
        raise ValueError('Respaldo incompleto o huella incorrecta.')
    if not isinstance(manifest.get('tables'),dict) or not manifest['tables']:
        raise ValueError('Manifiesto inválido.')
    return archive,manifest

def restore_drill(dsn,folder):
    """Same-cluster disposable DB, restricted CONNECT, owner-only, always dropped.
    Existing role definitions must be present. Do not run restored workers.
    """
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    archive,manifest=verify_archive(folder)
    name='nexo_restore_'+uuid.uuid4().hex
    with psycopg.connect(dsn,autocommit=True) as admin:
        owner_required(admin)
        ident=sql.Identifier(name)
        admin.execute(sql.SQL('CREATE DATABASE {} WITH TEMPLATE template0 ALLOW_CONNECTIONS false').format(ident))
        try:
            admin.execute(sql.SQL('REVOKE CONNECT ON DATABASE {} FROM PUBLIC').format(ident))
            admin.execute(sql.SQL('ALTER DATABASE {} ALLOW_CONNECTIONS true').format(ident))
            target=make_conninfo(dsn,dbname=name)
            # pg_restore generates SQL; psql applies it atomically to the NEW database.
            # The temporary SQL copy stays in the private backup directory, never logged.
            with archive.open('rb') as source, tempfile.TemporaryFile(dir=archive.parent) as stream:
                run_pg(['pg_restore','--exit-on-error','--no-owner','--file=-'],target,stdin=source,stdout=stream)
                stream.seek(0)
                run_pg(['psql','--no-psqlrc','--single-transaction','--set=ON_ERROR_STOP=1','--quiet','--file=-'],target,stdin=stream,stdout=subprocess.DEVNULL)
            with psycopg.connect(target) as restored:
                if restored.execute('SELECT current_database()').fetchone()[0]!=name:
                    raise ValueError('Destino de restauración inesperado.')
                owner_required(restored)
                restored.execute('SET LOCAL row_security=off')
                actual=counts(restored)
                if actual!=manifest['tables']: raise ValueError('Recuento de restauración distinto.')
                # A recovered session must never become a valid login again.
                restored.execute('DELETE FROM nexo.sessions')
                restored.execute('DELETE FROM nexo.login_attempts')
                restored.execute('DELETE FROM nexo.api_rate_limits')
                if restored.execute('SELECT count(*) FROM nexo.sessions').fetchone()[0]!=0:
                    raise ValueError('No se pudieron invalidar sesiones.')
            return {'tables':len(actual),'rows':sum(actual.values()),'sessionsRevoked':True,'isolated':True}
        finally:
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(ident))

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('backup','drill'))
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    dsn=os.environ.get('NEXO_MAINTENANCE_DSN')
    if not dsn: raise SystemExit('Falta NEXO_MAINTENANCE_DSN (credencial privada de mantenimiento).')
    try:
        if args.action=='backup':
            print('Respaldo:',create_backup(dsn,args.folder))
            print('Datos sensibles: conservar cifrado y fuera del servidor.')
        else:
            print(json.dumps(restore_drill(dsn,args.folder),ensure_ascii=False))
    except Exception:
        raise SystemExit('Operación no completada. Revisá permisos, espacio, herramientas PostgreSQL y respaldo; no se imprimen secretos.') from None

if __name__=='__main__': main()
