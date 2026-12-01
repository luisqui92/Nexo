"""Laboratory visit drafts. All authorization and reference locks live in SQL."""
import re
from datetime import datetime

import accounts
from .postgres import DatabaseUnavailable

ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?')


def validate_fields(data, *, creating=False):
    allowed={'date','transcript'}
    required=set()
    if creating:
        required={'clientId','propertyId','date'}
        allowed |= required
    if not isinstance(data,dict) or not data or set(data)-allowed or not required<=set(data):
        raise ValueError('Campos inválidos')
    for key,value in data.items():
        if not isinstance(value,str) or '\x00' in value:
            raise ValueError('Datos inválidos')
        if key in ('clientId','propertyId') and not ID.fullmatch(value):
            raise ValueError('Vínculo inválido')
        if key=='date':
            if not DATE.fullmatch(value):
                raise ValueError('Fecha inválida')
            datetime.fromisoformat(value)
        if key=='transcript' and len(value)>10000:
            raise ValueError('Transcripción demasiado larga')
    return data


def visit_request(pool,headers,*,rid=None,key=None,payload=None):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    creating=rid is None
    rev=patch=None
    if creating:
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',key):
            raise ValueError('Idempotency-Key inválida')
        patch=Jsonb(validate_fields(payload,creating=True))
    else:
        if not ID.fullmatch(rid):
            raise accounts.AccessError('Registro no encontrado',404)
        if payload is not None:
            if not isinstance(payload,dict) or set(payload)!={'revision','patch'}:
                raise ValueError('Datos inválidos')
            rev=payload['revision']
            if type(rev) is not int or not 1<=rev<2**63-1:
                raise ValueError('Versión inválida')
            patch=Jsonb(validate_fields(payload['patch']))
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            if creating:
                row=conn.execute('SELECT item,revision,created FROM nexo.create_visit(%s,%s,%s)',(accounts.token_hash(token),key,patch)).fetchone()
                return {'item':row[0],'revision':row[1]},row[2]
            row=conn.execute('SELECT item,revision FROM nexo.edit_visit(%s,%s,%s,%s)',(accounts.token_hash(token),rid,rev,patch)).fetchone()
            return {'item':row[0],'revision':row[1]},False
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos inválidos'),
                'NX409':(409,'La visita cambió, tiene evidencia protegida o requiere revisar sus vínculos.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
