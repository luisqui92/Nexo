"""Run on loopback only. No public proxy, no production credentials."""
import os
from pathlib import Path

import uvicorn
from .app import create_app


def main():
    path = os.environ.get('NEXO_LAB_DB')
    dsn = os.environ.get('NEXO_LAB_POSTGRES_DSN')
    if bool(path) == bool(dsn) or (path and not Path(path).is_file()):
        raise SystemExit('Configurá exactamente una base de laboratorio: NEXO_LAB_DB o NEXO_LAB_POSTGRES_DSN.')
    if dsn:
        try:
            import psycopg
            import psycopg_pool
        except ImportError:
            raise SystemExit('Instalá requirements-postgres-migration.txt.') from None
    if os.environ.get('NEXO_DEPLOYMENT') == '1':
        raise SystemExit('El servicio experimental no admite despliegue público.')
    media_store=None
    if os.environ.get('NEXO_LAB_S3_ENABLE') == '1':
        if not dsn or os.environ.get('NEXO_LAB_CLIENT_WRITES') != '1':
            raise SystemExit('S3 requiere PostgreSQL de laboratorio y escrituras habilitadas.')
        try:
            from .s3_store import build_s3_store
            media_store=build_s3_store(os.environ.get('NEXO_LAB_S3_BUCKET'),
                                       os.environ.get('NEXO_LAB_S3_OWNER'),
                                       os.environ.get('NEXO_LAB_S3_REGION'))
        except Exception:
            raise SystemExit('Configuración S3 de laboratorio inválida; revisar SDK, rol y bucket.') from None
    uvicorn.run(create_app(path, postgres_dsn=dsn, basic_password=os.environ.get('APP_PASSWORD'),
                           enable_client_writes=os.environ.get('NEXO_LAB_CLIENT_WRITES') == '1',media_store=media_store,
                           enable_agent_auth=os.environ.get('NEXO_LAB_AGENT_AUTH') == '1',
                           enable_manager_auth=os.environ.get('NEXO_LAB_MANAGER_AUTH') == '1',
                           enable_marketplace=os.environ.get('NEXO_LAB_MARKETPLACE') == '1'),
                host='127.0.0.1', port=8081, proxy_headers=False, access_log=False)


if __name__ == '__main__':
    main()
