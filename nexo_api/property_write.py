"""Laboratory property details and narrow, revision-checked edits."""
import math
import re

import accounts
from .postgres import DatabaseUnavailable

TEXT = {'title':180,'zone':180,'code':120,'address':500,'description':6000,'notes':4000}
NUMBERS = {'price','area','bedrooms','bathrooms','parking'}
CHOICES = {
    'operation':('Venta','Alquiler'),
    'currency':('USD','BOB'),
    'type':('Departamento','Casa','Terreno','Oficina','Local comercial'),
    'status':('Disponible','Reservado','Vendido','Alquilado','Pausado'),
}


def validate_patch(payload):
    if not isinstance(payload,dict) or not payload or set(payload)-set(TEXT)-NUMBERS-set(CHOICES):
        raise ValueError('Campos inválidos')
    result = {}
    for key,value in payload.items():
        if key in TEXT:
            if not isinstance(value,str) or len(value)>TEXT[key] or '\x00' in value:
                raise ValueError('Texto inválido')
            value=value.strip()
            if key in ('title','zone') and not value:
                raise ValueError('Completá título y zona')
        elif key in NUMBERS:
            if type(value) not in (int,float) or not 0<=value<=1e12 or not math.isfinite(value):
                raise ValueError('Número inválido')
            if key in ('bedrooms','bathrooms','parking') and (value>30 or int(value)!=value):
                raise ValueError('Número inválido')
        elif value not in CHOICES[key]:
            raise ValueError('Opción inválida')
        result[key]=value
    return result


def property_record(pool,headers,rid,payload=None):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',rid):
        raise accounts.AccessError('Registro no encontrado',404)
    revision=patch=None
    if payload is not None:
        if not isinstance(payload,dict) or set(payload)!={'revision','patch'}:
            raise ValueError('Datos inválidos')
        revision=payload['revision']
        if type(revision) is not int or not 1<=revision<2**63-1:
            raise ValueError('Versión inválida')
        patch=Jsonb(validate_patch(payload['patch']))
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            row=conn.execute('SELECT item,revision FROM nexo.edit_property(%s,%s,%s,%s)',(accounts.token_hash(token),rid,revision,patch)).fetchone()
            return {'item':row[0],'revision':row[1]}
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos inválidos'),
                'NX409':(409,'El inmueble cambió o tiene una publicación vinculada.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
