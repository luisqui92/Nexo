"""Transactional assignment via the restricted database function."""
import re

import accounts
from .postgres import DatabaseUnavailable


def transfer_client(pool, headers, rid, payload):
    import psycopg
    from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests

    token = accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',rid):
        raise accounts.AccessError('Registro no encontrado',404)
    if not isinstance(payload,dict) or set(payload)!={'revision','advisorId'}:
        raise ValueError('Datos inválidos')
    revision, advisor = payload['revision'],payload['advisorId']
    if type(revision) is not int or not 1 <= revision < 2**63-1:
        raise ValueError('Versión inválida')
    if advisor is not None and (not isinstance(advisor,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',advisor)):
        raise ValueError('Asesor inválido')
    try:
        with pool.connection() as conn, conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            result=conn.execute('SELECT item,revision,transferred,properties_granted FROM nexo.transfer_client(%s,%s,%s,%s)',
                                (accounts.token_hash(token),rid,revision,advisor)).fetchone()
            return dict(zip(('item','revision','transferred','propertiesGranted'),result))
    except psycopg.Error as exc:
        errors = {'NX401':(401,'Iniciá sesión para abrir tu panel.'),
                  'NX403':(403,'Acceso no autorizado'),
                  'NX404':(404,'Registro no encontrado'),
                  'NX400':(400,'Datos inválidos'),
                  'NX409':(409,'El expediente cambió o tiene referencias inconsistentes.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
