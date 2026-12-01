"""Revision-safe commercial opportunities in the PostgreSQL laboratory."""
import math
import re
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID

STAGES=('Contacto','Visita','Oferta','Negociación','Cierre','Descartada')


def validate_fields(data,*,creating=False):
    required={'clientId','propertyId','stage','currency'} if creating else set()
    allowed={'stage','currency','value','notes'}|required
    if not isinstance(data,dict) or not data or set(data)-allowed or not required<=set(data):
        raise ValueError('Campos inválidos')
    for k,v in data.items():
        if k in ('clientId','propertyId') and (not isinstance(v,str) or not ID.fullmatch(v)):
            raise ValueError('Vínculo inválido')
        if k=='stage' and v not in STAGES:
            raise ValueError('Etapa inválida')
        if k=='currency' and v not in ('USD','BOB'):
            raise ValueError('Moneda inválida')
        if k=='notes' and (not isinstance(v,str) or len(v)>4000 or '\x00' in v):
            raise ValueError('Notas inválidas')
        if k=='value' and v is not None and (type(v) not in (int,float) or not 0<=v<=1e12 or not math.isfinite(v)):
            raise ValueError('Valor inválido')
    return data


def operation_request(pool,headers,*,rid=None,key=None,payload=None):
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
                row=conn.execute('SELECT item,revision,created FROM nexo.create_operation(%s,%s,%s)',(accounts.token_hash(token),key,patch)).fetchone()
                return {'item':row[0],'revision':row[1]},row[2]
            row=conn.execute('SELECT item,revision FROM nexo.edit_operation(%s,%s,%s,%s)',(accounts.token_hash(token),rid,rev,patch)).fetchone()
            return {'item':row[0],'revision':row[1]},False
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX404':(404,'Registro no encontrado'),
                'NX400':(400,'Datos inválidos'),'NX409':(409,'La operación cambió o requiere revisar sus vínculos.'),
                '22P02':(400,'Datos inválidos'),'22P05':(400,'Datos inválidos')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
