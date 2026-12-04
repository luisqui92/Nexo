"""Trusted server operations around byte transfer, using short transactions."""
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID


def storage_request(pool,headers,upload_id,*,measured=None,download=False):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not isinstance(upload_id,str) or not ID.fullmatch(upload_id):
        raise accounts.AccessError('Archivo no encontrado',404)
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            if download:
                row=conn.execute('SELECT * FROM nexo.media_read_target(%s,%s)',(accounts.token_hash(token),upload_id)).fetchone()
                return dict(zip(('key','size','sha256','mime','filename'),row))
            if measured is None:
                row=conn.execute('SELECT * FROM nexo.media_write_target(%s,%s)',
                    (accounts.token_hash(token),upload_id)).fetchone()
                return dict(zip(('key','size','sha256','mime'),row))
            return conn.execute('SELECT nexo.finalize_media(%s,%s,%s,%s)',
                (accounts.token_hash(token),upload_id,*measured)).fetchone()[0]
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Archivo no encontrado'),'NX400':(400,'Integridad inválida'),
                'NX409':(409,'La reserva venció o el expediente cambió.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
