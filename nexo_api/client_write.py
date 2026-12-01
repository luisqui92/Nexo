"""First narrow PostgreSQL write contract: existing client contact fields only."""
from datetime import datetime, timezone
import re

import accounts
from .postgres import DatabaseUnavailable

FIELDS = {'name': 120, 'phone': 60, 'email': 254, 'notes': 4000}


def validate_patch(body):
    if not isinstance(body, dict) or not body or set(body) - set(FIELDS):
        raise ValueError('Campos de cliente inválidos')
    result = {}
    for key, value in body.items():
        if not isinstance(value, str) or len(value) > FIELDS[key] or '\x00' in value:
            raise ValueError('Valor de cliente inválido')
        result[key] = value.strip()
    if 'name' in result and not result['name']:
        raise ValueError('El cliente necesita un nombre')
    return result


def writer_context(conn, headers):
    token = accounts.token_from(headers)
    if not token or len(token) > 256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
    conn.execute("SET LOCAL statement_timeout = '5s'")
    conn.execute('SET LOCAL ROLE nexo_client_writer')
    identity = conn.execute(
        'SELECT user_id,workspace_id,user_role FROM nexo.resolve_crm_session(%s)',
        (accounts.token_hash(token),)).fetchone()
    if identity is None:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    uid, wid, role = identity
    conn.execute("SELECT set_config('nexo.user_id',%s,true),set_config('nexo.workspace_id',%s,true),set_config('nexo.user_role',%s,true)",identity)
    return uid, wid, role


def client_record(pool, headers, rid, patch=None, revision=None):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', rid):
        raise accounts.AccessError('Registro no encontrado',404)
    token = accounts.token_from(headers)
    if not token or len(token) > 256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if patch is not None:
        patch = validate_patch(patch)
        if type(revision) is not int or not 1 <= revision < 2**63-1:
            raise ValueError('Versión inválida')
    try:
        with pool.connection() as conn, conn.transaction():
            uid, wid, role = writer_context(conn, headers)
            row = conn.execute("SELECT body,revision FROM nexo.records WHERE id=%s AND workspace_id=%s AND kind='clients'",(rid,wid)).fetchone()
            if row is None:
                raise accounts.AccessError('Registro no encontrado',404)
            body, current_revision = row
            if not accounts.can_access(conn, {'id':uid,'workspaceId':wid,'role':role}, 'clients', {**body,'workspaceId':wid}):
                raise accounts.AccessError('Registro no encontrado',404)
            if patch is not None:
                if current_revision != revision:
                    raise accounts.AccessError('El expediente cambió. Volvé a cargarlo.',409)
                stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds')
                updated = conn.execute(
                    "UPDATE nexo.records SET body=body || %s,updated=%s,revision=revision+1 "
                    "WHERE id=%s AND workspace_id=%s AND kind='clients' AND revision=%s RETURNING body,revision",
                    (Jsonb({**patch,'updatedAt':stamp}),stamp,rid,wid,revision)).fetchone()
                if updated is None:
                    raise accounts.AccessError('El expediente cambió. Volvé a cargarlo.',409)
                body,current_revision = updated
            return {'item':{**body,'workspaceId':wid},'revision':current_revision}
    except (psycopg.Error, PoolTimeout, PoolClosed, TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
