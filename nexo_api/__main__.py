"""Run on loopback only. No public proxy, no production credentials."""
import os
from pathlib import Path

import uvicorn
from .app import create_app


def main():
    path = os.environ.get('NEXO_LAB_DB')
    if not path or not Path(path).is_file():
        raise SystemExit('Definí NEXO_LAB_DB con una base SQLite de laboratorio existente.')
    if os.environ.get('NEXO_DEPLOYMENT') == '1':
        raise SystemExit('El servicio experimental no admite despliegue público.')
    uvicorn.run(create_app(path, basic_password=os.environ.get('APP_PASSWORD')),
                host='127.0.0.1', port=8081, proxy_headers=False, access_log=False)


if __name__ == '__main__':
    main()
