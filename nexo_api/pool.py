"""Bounded, process-local PostgreSQL connection pool for the laboratory API."""


def build_pool(dsn, *, max_size=4, timeout=2.0):
    from psycopg_pool import ConnectionPool

    if not isinstance(max_size, int) or not 1 <= max_size <= 32:
        raise ValueError('Invalid PostgreSQL pool size')
    if not 0.1 <= timeout <= 10:
        raise ValueError('Invalid PostgreSQL pool timeout')

    def reset(conn):
        # autocommit and disabled auto-prepare allow DISCARD ALL safely.
        # Discard session-level settings, prepared statements and temp objects.
        conn.execute('DISCARD ALL')

    return ConnectionPool(
        conninfo=dsn, min_size=1, max_size=max_size, timeout=timeout,
        max_waiting=16, max_idle=120, max_lifetime=1800,
        kwargs={'autocommit': True, 'connect_timeout': 5, 'prepare_threshold': None},
        reset=reset, check=ConnectionPool.check_connection,
        open=False, name='nexo-crm-read',
    )
