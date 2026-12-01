"""Experimental PostgreSQL snapshot reads using the same DB for auth and CRM."""
import accounts
import crm_postgres


class DatabaseUnavailable(Exception):
    """Sanitized connection or query failure."""


def authenticated_page(pool, headers, kind, params):
    import psycopg
    from psycopg_pool import PoolTimeout, PoolClosed, TooManyRequests
    import crm_repository

    token = accounts.token_from(headers)
    if not token or len(token) > 256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.', 401)
    try:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                conn.execute("SET LOCAL statement_timeout = '5s'")
                conn.execute('SET LOCAL ROLE nexo_crm_reader')
                row = conn.execute(
                    'SELECT user_id, workspace_id, user_role FROM nexo.resolve_crm_session(%s)',
                    (accounts.token_hash(token),)).fetchone()
                if row is None:
                    raise accounts.AccessError('Iniciá sesión para abrir tu panel.', 401)
                user = dict(zip(('id','workspaceId','role'), row))
                if kind not in crm_repository.KINDS:
                    raise accounts.AccessError('Ruta no encontrada', 404)
                limit, after = crm_repository.page_parameters(params)
                return crm_postgres.page_in_transaction(conn, user, kind, limit, after)
    except (psycopg.Error, PoolTimeout, PoolClosed, TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
