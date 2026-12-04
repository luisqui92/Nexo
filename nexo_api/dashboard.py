"""Live operational reports and inbox. No push, delivery or historical revenue claims."""
import re
import accounts
from .postgres import DatabaseUnavailable

def read_dashboard(pool,headers,*,report=False,subscription=False,advisor=None,limit=25,after=''):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if advisor is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',advisor): raise ValueError('Asesor inválido')
    if type(limit) is not int or not 1<=limit<=100 or (after and not re.fullmatch(r'[012]-[A-Za-z0-9_-]{1,128}',after)): raise ValueError('Página inválida')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_crm_reader')
            digest=accounts.token_hash(token)
            if subscription: return conn.execute('SELECT nexo.subscription_summary(%s)',(digest,)).fetchone()[0]
            if report: return conn.execute('SELECT nexo.commercial_report(%s,%s)',(digest,advisor)).fetchone()[0]
            return conn.execute('SELECT nexo.actionable_inbox(%s,%s,%s)',(digest,after,limit)).fetchone()[0]
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso de gerencia requerido'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos inválidos')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate];raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
