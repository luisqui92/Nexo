"""Private Core v2 service. No public listener or paid provider configuration."""
import os
import re
from scripts.bootstrap_core import files

def config(env):
    if env.get('NEXO_DEPLOYMENT')=='1':
        raise ValueError('El piloto privado no admite despliegue público.')
    for key in ('NEXO_LAB_DB','NEXO_MAINTENANCE_DSN','NEXO_MIGRATION_DSN','OPENAI_API_KEY','OPENAI_KEY','AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY'):
        if env.get(key): raise ValueError('No incluir credenciales de mantenimiento ni proveedores.')
    dsn=env.get('NEXO_CORE_DSN','')
    db=env.get('NEXO_CORE_DATABASE','')
    password=env.get('NEXO_CORE_GATE','')
    if not dsn or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}',db) or db in ('postgres','template0','template1'):
        raise ValueError('Base PostgreSQL dedicada requerida.')
    if not 32<=len(password)<=256 or any(ord(c)<33 or ord(c)>126 for c in password):
        raise ValueError('Generá una clave de acceso privado de al menos 32 caracteres.')
    size=int(env.get('NEXO_CORE_POOL_SIZE','4'))
    if not 1<=size<=8: raise ValueError('Pool privado fuera de límite.')
    return dsn,db,password,size

def preflight(dsn,db):
    import psycopg
    expected=[(name,sha) for name,sha,_ in files()]
    with psycopg.connect(dsn,connect_timeout=5) as conn:
        conn.execute("SET LOCAL statement_timeout='5s'")
        current=conn.execute('SELECT current_database(),current_user').fetchone()
        if current!=(db,'nexo_api_runtime'):
            raise ValueError('Base o login de API incorrecto.')
        # Check inherited as well as direct role memberships. No privileged role
        # is needed by this private HTTP service.
        elevated=conn.execute("""SELECT EXISTS(SELECT 1 FROM pg_roles r
           WHERE pg_has_role(current_user,r.oid,'MEMBER') AND
           (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
            OR r.rolname IN ('nexo_ai_worker','nexo_provider_worker','nexo_market_public',
              'pg_read_all_data','pg_write_all_data','pg_read_server_files','pg_write_server_files','pg_execute_server_program')))""").fetchone()[0]
        if elevated: raise ValueError('El login de API tiene privilegios excesivos.')
        owner=conn.execute("""SELECT pg_has_role(current_user,n.nspowner,'MEMBER')
           FROM pg_namespace n WHERE n.nspname='nexo'""").fetchone()
        if not owner or owner[0]: raise ValueError('El login no debe ser propietario del esquema.')
        conn.execute('SET LOCAL ROLE nexo_crm_reader')
        actual=conn.execute('SELECT name,sha256 FROM nexo.schema_migrations ORDER BY name').fetchall()
        if actual!=expected: raise ValueError('Migraciones pendientes o divergentes.')
        conn.execute('SELECT id FROM nexo.records LIMIT 0')
        conn.execute('SET LOCAL ROLE nexo_client_writer')
        conn.execute('SELECT nexo.resolve_crm_session(NULL)')
        conn.execute('SET LOCAL ROLE nexo_authenticator')
        conn.execute('SELECT nexo.manager_session_profile(NULL)')
    return len(expected)

def main():
    import uvicorn
    from .app import create_app
    try:
        dsn,db,password,size=config(os.environ)
        preflight(dsn,db)
    except Exception:
        raise SystemExit('Core privado no iniciado: revisá configuración, roles y migraciones.') from None
    uvicorn.run(create_app(postgres_dsn=dsn,basic_password=password,pool_max_size=size,
                 enable_client_writes=True,enable_agent_auth=True,enable_manager_auth=True),
                 host='127.0.0.1',port=8081,proxy_headers=False,access_log=False,
                 limit_concurrency=24,timeout_keep_alive=5,timeout_graceful_shutdown=30)

if __name__=='__main__': main()
