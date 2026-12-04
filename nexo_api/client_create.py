"""Idempotent client creation in the isolated PostgreSQL service."""
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid

import accounts
from .client_write import validate_patch, writer_context
from .postgres import DatabaseUnavailable


def create_client(pool, headers, request_key, payload):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests

    if not isinstance(request_key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',request_key):
        raise ValueError('Idempotency-Key inválida')
    if not isinstance(payload,dict) or not {'name','role','currency'} <= set(payload):
        raise ValueError('Completá nombre, tipo y moneda')
    role, currency = payload['role'], payload['currency']
    if role not in ('Comprador','Propietario','Inquilino','Inversor') or currency not in ('USD','BOB'):
        raise ValueError('Tipo de cliente o moneda inválidos')
    data = validate_patch({k:v for k,v in payload.items() if k not in ('role','currency')})
    data.update(role=role,currency=currency)
    digest = hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    try:
        with pool.connection() as conn, conn.transaction():
            uid,wid,user_role = writer_context(conn,headers)
            # Serialize retries of one request across application processes.
            # Hash collisions only serialize unrelated operations; the exact
            # tenant/actor/key primary key decides identity.
            lock_key = json.dumps([wid,uid,request_key],separators=(',',':'))
            conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(lock_key,))
            previous = conn.execute(
                'SELECT payload_hash,record_id FROM nexo.client_creation_requests '
                'WHERE workspace_id=%s AND actor_id=%s AND request_key=%s',
                (wid,uid,request_key)).fetchone()
            if previous:
                if previous[0] != digest:
                    raise accounts.AccessError('La clave ya corresponde a otra solicitud.',409)
                row = conn.execute("SELECT body,revision FROM nexo.records WHERE workspace_id=%s AND id=%s AND kind='clients'",(wid,previous[1])).fetchone()
                if row is None:
                    raise accounts.AccessError('Registro no encontrado',404)
                return {'item':{**row[0],'workspaceId':wid},'revision':row[1]}, False

            rid = str(uuid.uuid4())
            stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds')
            body = {**data,'id':rid,'workspaceId':wid,'createdById':uid,
                    'advisorId':uid if user_role=='advisor' else None,
                    'createdAt':stamp,'updatedAt':stamp,'needs':[],'zones':[]}
            conn.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id,revision) VALUES (%s,'clients',%s,%s,%s,1)",
                         (rid,Jsonb(body),stamp,wid))
            conn.execute('INSERT INTO nexo.client_creation_requests(workspace_id,actor_id,request_key,payload_hash,record_id) VALUES (%s,%s,%s,%s,%s)',
                         (wid,uid,request_key,digest,rid))
            return {'item':body,'revision':1}, True
    except psycopg.Error as exc:
        if exc.sqlstate=='NX402':
            raise accounts.AccessError('Cupo de suscripción alcanzado o plan restringido.',402) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout, PoolClosed, TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
