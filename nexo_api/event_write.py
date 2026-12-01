"""Laboratory agenda with optional linked client/property and explicit revisions."""
import re
from datetime import datetime
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID, DATE

TYPES=('Visita','Seguimiento','Llamada','Documentación','Otro')
STATUSES=('Pendiente','Completada','Cancelada')


def validate_fields(data,*,creating=False):
    required={'title','date','type','status'} if creating else set()
    allowed={'title','date','type','status','notes'}
    if creating:
        allowed|={'clientId','propertyId','advisorId'}
    if not isinstance(data,dict) or not data or set(data)-allowed or not required<=set(data):
        raise ValueError('Campos inválidos')
    for k,v in data.items():
        if k in ('clientId','propertyId','advisorId'):
            if v is not None and (not isinstance(v,str) or not ID.fullmatch(v)):
                raise ValueError('Vínculo inválido')
        elif k=='date':
            if not isinstance(v,str) or not DATE.fullmatch(v):
                raise ValueError('Fecha inválida')
            datetime.fromisoformat(v)
        elif k=='type' and v not in TYPES:
            raise ValueError('Tipo inválido')
        elif k=='status' and v not in STATUSES:
            raise ValueError('Estado inválido')
        elif k in ('title','notes'):
            if not isinstance(v,str) or '\x00' in v or len(v)>(2000 if k=='title' else 4000):
                raise ValueError('Texto inválido')
            if k=='title' and not v.strip():
                raise ValueError('Título obligatorio')
    return data

def event_request(pool,headers,*,rid=None,key=None,payload=None):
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
                row=conn.execute('SELECT item,revision,created FROM nexo.create_event(%s,%s,%s)',(accounts.token_hash(token),key,patch)).fetchone()
                return {'item':row[0],'revision':row[1]},row[2]
            row=conn.execute('SELECT item,revision FROM nexo.edit_event(%s,%s,%s,%s)',(accounts.token_hash(token),rid,rev,patch)).fetchone()
            return {'item':row[0],'revision':row[1]},False
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX404':(404,'Registro no encontrado'),'NX403':(403,'Acceso no autorizado'),
                'NX400':(400,'Datos inválidos'),'NX409':(409,'La actividad cambió o requiere revisar sus vínculos.'),
                '22P02':(400,'Datos inválidos'),'22P05':(400,'Datos inválidos')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
