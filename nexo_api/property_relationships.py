"""Restricted ownership and advisor assignment changes for properties."""
import re
import accounts
from .postgres import DatabaseUnavailable


def update_relationships(pool,headers,rid,payload):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',rid):
        raise accounts.AccessError('Registro no encontrado',404)
    if not isinstance(payload,dict) or 'revision' not in payload or set(payload)-{'revision','ownerId','advisorIds'}:
        raise ValueError('Datos inválidos')
    rev=payload['revision']
    changes={k:v for k,v in payload.items() if k!='revision'}
    if type(rev) is not int or not 1<=rev<2**63-1 or not changes:
        raise ValueError('Datos inválidos')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            row=conn.execute('SELECT item,revision FROM nexo.update_property_relationships(%s,%s,%s,%s)',
                             (accounts.token_hash(token),rid,rev,Jsonb(changes))).fetchone()
            return {'item':row[0],'revision':row[1]}
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos o vínculos inválidos'),
                'NX409':(409,'El inmueble cambió o tiene historial o publicaciones vinculadas.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
