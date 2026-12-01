"""Local laboratory FastAPI entry point. The legacy HTTP server remains active."""
from contextlib import asynccontextmanager

import base64
import hmac
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

import accounts
import crm_repository
from .persistence import read_snapshot
from .postgres import authenticated_page, DatabaseUnavailable
from .pool import build_pool


def create_app(db_path=None, *, postgres_dsn=None, basic_password=None,
               pool_max_size=4, pool_timeout=2.0):
    if (db_path is None) == (postgres_dsn is None):
        raise ValueError('Configure exactly one laboratory database')
    path = Path(db_path) if db_path is not None else None
    @asynccontextmanager
    async def lifespan(app):
        if postgres_dsn is None:
            yield
            return
        pool = build_pool(postgres_dsn, max_size=pool_max_size, timeout=pool_timeout)
        try:
            await run_in_threadpool(pool.open, wait=True, timeout=10)
            app.state.pg_pool = pool
            yield
        finally:
            app.state.pg_pool = None
            await run_in_threadpool(pool.close)

    app = FastAPI(title='Nexo Core v2 (laboratorio)', docs_url=None,
                  redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.pg_pool = None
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

    @app.get('/readyz')
    def ready():
        if postgres_dsn is not None:
            pool = app.state.pg_pool
            if pool is None:
                return error(503, 'Datos temporalmente no disponibles')
            try:
                with pool.connection() as conn:
                    conn.execute('SELECT 1')
            except Exception:
                return error(503, 'Datos temporalmente no disponibles')
        else:
            try:
                with read_snapshot(path) as conn:
                    conn.execute('SELECT 1 FROM workspaces LIMIT 1')
            except (sqlite3.Error, OSError):
                return error(503, 'Datos temporalmente no disponibles')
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
                pool = app.state.pg_pool
                if pool is None:
                    return error(503, 'Datos temporalmente no disponibles')
                return authenticated_page(pool, request.headers, kind, params)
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
