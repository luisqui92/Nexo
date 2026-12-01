"""Read the current UTC-month processing allowance, never billing estimates."""
import accounts
from .postgres import DatabaseUnavailable


def read_usage(pool, headers):
    import psycopg
    from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests
    token = accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            row=conn.execute('SELECT * FROM nexo.read_ai_usage(%s)',(accounts.token_hash(token),)).fetchone()
            return {'period':row[0].isoformat(),'attempts':row[1],'characters':row[2],
                    'attemptLimit':row[3],'characterLimit':row[4],'processor':'local_test'}
    except psycopg.Error as exc:
        if exc.sqlstate=='NX401':
            raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401) from None
        if exc.sqlstate=='NX403':
            raise accounts.AccessError('Acceso no autorizado',403) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
