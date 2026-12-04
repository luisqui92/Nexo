"""Explicit recording consent and linking of verified private visit audio."""
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID

def recording_request(pool,headers,rid,body,*,link=False):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not ID.fullmatch(rid): raise accounts.AccessError('Visita no encontrada',404)
    if not isinstance(body,dict) or set(body)!=({'revision','uploadId'} if link else {'revision','consent'}):
        raise ValueError('Datos inválidos')
    rev=body['revision']
    if type(rev) is not int or not 1<=rev<2**63-1: raise ValueError('Revisión inválida')
    if link:
        if not isinstance(body['uploadId'],str) or not ID.fullmatch(body['uploadId']): raise ValueError('Archivo inválido')
    elif body['consent'] is not True:
        raise ValueError('Consentimiento explícito requerido')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            args=(accounts.token_hash(token),rid,rev)
            if link:
                return conn.execute('SELECT nexo.link_visit_audio(%s,%s,%s,%s)',(*args,body['uploadId'])).fetchone()[0]
            return conn.execute('SELECT nexo.visit_recording_consent(%s,%s,%s)',args).fetchone()[0]
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX404':(404,'Visita o archivo no encontrado'),
                'NX400':(400,'Datos inválidos'),'NX409':(409,'La visita cambió o el audio no está verificado.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
