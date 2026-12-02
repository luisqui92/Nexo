"""Session-authorized queue admission and polling. No AI provider calls."""
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID


def analysis_request(pool,headers,rid,*,job_id=None,payload=None):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not ID.fullmatch(rid) or (job_id is not None and not ID.fullmatch(job_id)):
        raise accounts.AccessError('Registro no encontrado',404)
    if job_id is None and (not isinstance(payload,dict) or 'revision' not in payload or set(payload)-{'revision','mode'} or payload.get('mode','local_test') not in ('local_test','provider')
        or type(payload['revision']) is not int or not 1<=payload['revision']<2**63-1):
        raise ValueError('Versión inválida')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            if job_id is None:
                sql=('SELECT job_id,job_status,created FROM nexo.enqueue_provider_analysis(%s,%s,%s)' if payload.get('mode')=='provider' else 'SELECT job_id,job_status,created FROM nexo.enqueue_analysis(%s,%s,%s)')
                row=conn.execute(sql,
                    (accounts.token_hash(token),rid,payload['revision'])).fetchone()
                return {'id':row[0],'status':row[1]},202 if row[2] else 200
            row=conn.execute('SELECT * FROM nexo.read_analysis(%s,%s,%s)',
                (accounts.token_hash(token),rid,job_id)).fetchone()
            return dict(zip(('id','status','attempts','sourceRevision','stale','result','errorCode','mode','provider','model'),row)),200
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'IA no habilitada'),
                'NX404':(404,'Registro no encontrado'),'NX400':(400,'Datos inválidos'),
                'NX409':(409,'Revisá la versión y evidencia de la visita.'),
                'NX429':(429,'Demasiados trabajos pendientes.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
