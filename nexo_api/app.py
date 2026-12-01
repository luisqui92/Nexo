"""Local laboratory FastAPI entry point. The legacy HTTP server remains active."""
import base64
import hmac
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

import accounts
import crm_repository
from .persistence import read_snapshot
from .postgres import authenticated_page, DatabaseUnavailable


def create_app(db_path=None, *, postgres_dsn=None, basic_password=None):
    if (db_path is None) == (postgres_dsn is None):
        raise ValueError('Configure exactly one laboratory database')
    path = Path(db_path) if db_path is not None else None
    app = FastAPI(title='Nexo Core v2 (laboratorio)', docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1'])

    @app.middleware('http')
    async def secure_response(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    def error(status, message, headers=None):
        return JSONResponse({'error': message}, status_code=status, headers=headers)

    @app.get('/healthz')
    def health():
        return {'ok': True}

    @app.get('/api/v2/crm/{kind}')
    def list_crm(kind: str, request: Request):
        if basic_password:
            try:
                scheme, encoded = request.headers.get('Authorization', '').split(' ', 1)
                supplied = base64.b64decode(encoded, validate=True).split(b':', 1)[1]
                valid = scheme.lower() == 'basic' and hmac.compare_digest(supplied, basic_password.encode())
            except (ValueError, IndexError):
                valid = False
            if not valid:
                return error(401, 'Acceso no autorizado', {'WWW-Authenticate': 'Basic realm="Nexo"'})
        try:
            params = {}
            for key, value in request.query_params.multi_items():
                params.setdefault(key, []).append(value)
            if postgres_dsn is not None:
                return authenticated_page(postgres_dsn, request.headers, kind, params)
            with read_snapshot(path) as conn:
                user = accounts.current_user(conn, request.headers)
                if not user:
                    return error(401, 'Iniciá sesión para abrir tu panel.')
                if kind not in crm_repository.KINDS:
                    return error(404, 'Ruta no encontrada')
                limit, after = crm_repository.page_parameters(params)
                return crm_repository.page(conn, user, kind, limit, after)
        except accounts.AccessError as exc:
            return error(exc.status, str(exc))
        except ValueError:
            return error(400, 'Consulta inválida')
        except (sqlite3.Error, OSError, DatabaseUnavailable):
            # Never expose DB paths, queries, or private row contents.
            return error(503, 'Datos temporalmente no disponibles')

    return app
