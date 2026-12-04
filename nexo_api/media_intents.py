"""Private media metadata reservations; no upload URL or byte transfer yet."""
import re
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID


def media_request(pool,headers,*,rid=None,key=None,payload=None,upload_id=None,cancel=False,list_page=None):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if list_page is not None:
        after,limit=list_page
        if not isinstance(rid,str) or not ID.fullmatch(rid) or not isinstance(after,str) or (after and not ID.fullmatch(after)) or type(limit) is not int or not 1<=limit<=100:
            raise ValueError('Página inválida')
    elif upload_id is not None:
        if not ID.fullmatch(upload_id):
            raise accounts.AccessError('Archivo no encontrado',404)
    else:
        if not isinstance(rid,str) or not ID.fullmatch(rid):
            raise ValueError('Registro inválido')
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',key):
            raise ValueError('Idempotency-Key inválida')
        if not isinstance(payload,dict) or set(payload)!={'filename','mime','sizeBytes','sha256'}:
            raise ValueError('Datos inválidos')
        filename=payload['filename']
        if (not isinstance(filename,str) or not 1<=len(filename.strip())<=180
            or any(ord(c)<32 or ord(c)==127 or c in '/\\' for c in filename)
            or filename.strip() in ('.','..')):
            raise ValueError('Nombre inválido')
        if not isinstance(payload['mime'],str) or len(payload['mime'])>100:
            raise ValueError('Formato inválido')
        if type(payload['sizeBytes']) is not int or not 1<=payload['sizeBytes']<=83886080:
            raise ValueError('Tamaño inválido')
        if not isinstance(payload['sha256'],str) or not re.fullmatch(r'[0-9a-f]{64}',payload['sha256']):
            raise ValueError('Checksum inválido')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            if list_page is not None:
                row=conn.execute('SELECT nexo.list_verified_media(%s,%s,%s,%s)',(accounts.token_hash(token),rid,after,limit)).fetchone()
                return row[0],200
            if upload_id is not None:
                row=conn.execute('SELECT nexo.read_media(%s,%s,%s)',(accounts.token_hash(token),upload_id,cancel)).fetchone()
                return row[0],200
            row=conn.execute('SELECT item,created FROM nexo.reserve_media(%s,%s,%s,%s,%s,%s,%s)',
                (accounts.token_hash(token),rid,key,filename.strip(),payload['mime'],payload['sizeBytes'],payload['sha256'])).fetchone()
            return row[0],201 if row[1] else 200
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX403':(403,'Acceso no autorizado'),
                'NX404':(404,'Archivo o registro no encontrado'),'NX400':(400,'Datos inválidos'),
                'NX409':(409,'Conflicto de carga o estado del registro.'),'NX429':(429,'Demasiadas cargas pendientes.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
