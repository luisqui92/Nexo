"""Session-authorized transcription admission and polling."""
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID


def transcription_request(pool,headers,rid,*,job_id=None,payload=None,review=False):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not ID.fullmatch(rid) or (job_id is not None and not ID.fullmatch(job_id)):
        raise accounts.AccessError('Registro no encontrado',404)
    if review and (job_id is None or not isinstance(payload,dict) or set(payload)!={'revision','text','reviewed'}
        or payload['reviewed'] is not True or type(payload['revision']) is not int or not 1<=payload['revision']<2**63-1
        or not isinstance(payload['text'],str) or not 15<=len(payload['text'].strip())<=10000
        or len(payload['text'])>10000 or '\x00' in payload['text']):
        raise ValueError('Revisión inválida')
    if job_id is None and (not isinstance(payload,dict) or set(payload)!={'revision'} or
        type(payload['revision']) is not int or not 1<=payload['revision']<2**63-1):
        raise ValueError('Versión inválida')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            if review:
                row=conn.execute('SELECT nexo.review_transcription(%s,%s,%s,%s,%s)',
                    (accounts.token_hash(token),rid,payload['revision'],job_id,payload['text'])).fetchone()
                return row[0],200
            if job_id is None:
                row=conn.execute('SELECT * FROM nexo.enqueue_transcription(%s,%s,%s)',
                    (accounts.token_hash(token),rid,payload['revision'])).fetchone()
                return row[0],202 if row[1] else 200
            row=conn.execute('SELECT nexo.read_transcription(%s,%s,%s)',
                (accounts.token_hash(token),rid,job_id)).fetchone()
            return row[0],200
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
