"""Idempotent property registration, with database-verified references."""
import re
import accounts
from .property_write import validate_patch
from .postgres import DatabaseUnavailable


def create_property(pool,headers,key,payload):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',key):
        raise ValueError('Idempotency-Key inválida')
    if not isinstance(payload,dict) or not {'title','zone','operation','currency','type','status','price'}<=set(payload):
        raise ValueError('Completá los datos obligatorios')
    data=validate_patch({k:v for k,v in payload.items() if k not in ('ownerId','advisorIds')})
    for field in ('ownerId','advisorIds'):
        if field in payload:
            data[field]=payload[field]
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            row=conn.execute('SELECT item,revision,created FROM nexo.create_property(%s,%s,%s)',(accounts.token_hash(token),key,Jsonb(data))).fetchone()
            return {'item':row[0],'revision':row[1]},row[2]
    except psycopg.Error as exc:
        errors={'NX402':(402,'Cupo de suscripción alcanzado o plan restringido.'),'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos o vínculos inválidos'),
                'NX409':(409,'La clave ya corresponde a otra solicitud.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
