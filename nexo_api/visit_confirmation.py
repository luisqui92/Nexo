"""Confirm a manually reviewed visit sheet; PostgreSQL owns the transaction."""
import accounts
from .postgres import DatabaseUnavailable
from .visit_write import ID


def confirm_visit(pool,headers,rid,payload):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if not ID.fullmatch(rid):
        raise accounts.AccessError('Registro no encontrado',404)
    if not isinstance(payload,dict) or not {'revision','sheet'}<=set(payload) or set(payload)-{'revision','sheet','updateClient','createFollowUp'}:
        raise ValueError('Datos inválidos')
    rev=payload['revision']
    sheet=payload['sheet']
    update=payload.get('updateClient',False)
    follow=payload.get('createFollowUp',False)
    if type(rev) is not int or not 1<=rev<2**63-1 or not isinstance(sheet,dict) or type(update) is not bool or type(follow) is not bool:
        raise ValueError('Datos inválidos')
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            row=conn.execute('SELECT item,revision,client_updated,event_id FROM nexo.confirm_visit(%s,%s,%s,%s,%s,%s)',
                (accounts.token_hash(token),rid,rev,Jsonb(sheet),update,follow)).fetchone()
            return dict(zip(('item','revision','clientUpdated','eventId'),row))
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX404':(404,'Registro no encontrado'),
                'NX400':(400,'Revisá la hoja, moneda y fecha de seguimiento.'),
                'NX409':(409,'La visita cambió, ya fue confirmada o requiere revisar sus vínculos o evidencia.'),
                '22P02':(400,'Datos inválidos'),'22P05':(400,'Datos inválidos')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
