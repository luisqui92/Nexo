"""Experimental PostgreSQL read adapter; not wired into the live HTTP server.

Use only a dedicated least-privilege backend login granted nexo_crm_reader.
User identity must already have been authenticated and authorized by the backend.
"""
import accounts
from crm_repository import KINDS, page_parameters


def page(conn, user, kind, limit, after=''):
    from psycopg.pq import TransactionStatus

    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError('CRM read requires a fresh transaction')
    with conn.transaction():
        conn.execute('SET LOCAL ROLE nexo_crm_reader')
        return page_in_transaction(conn, user, kind, limit, after)


def page_in_transaction(conn, user, kind, limit, after=''):
    """Internal: caller owns transaction and has selected the restricted role."""
    if kind not in KINDS:
        raise ValueError('Consulta inválida')
    limit, after = page_parameters({'limit': [str(limit)], 'after': [after]})
    if user.get('role') not in ('admin', 'advisor') or not all(
        isinstance(user.get(key), str) and user[key] for key in ('id', 'workspaceId')
    ):
        raise accounts.AccessError('Acceso no autorizado')
    conn.execute(
        "SELECT set_config('nexo.workspace_id', %s, true), "
        "set_config('nexo.user_id', %s, true), set_config('nexo.user_role', %s, true)",
        (user['workspaceId'], user['id'], user['role']))
    # Repeat the already-enforced RLS scope as query predicates so PostgreSQL
    # can choose the matching indexes. RLS remains the authorization boundary.
    scope = ''
    params = [user['workspaceId'], kind, after]
    if user['role'] == 'advisor':
        if kind == 'properties':
            scope = " AND jsonb_typeof(body->'advisorIds')='array' AND (body->'advisorIds') ? %s"
        else:
            scope = " AND jsonb_typeof(body->'advisorId')='string' AND body->>'advisorId'=%s"
        params.append(user['id'])
    rows = conn.execute(
        'SELECT id,body FROM nexo.records '
        'WHERE workspace_id=%s AND kind=%s AND id COLLATE "C" > %s' +
        scope + ' ORDER BY id COLLATE "C" LIMIT %s',
        (*params, limit + 1)).fetchall()
    items = []
    for _, body in rows[:limit]:
        obj = {**body, 'workspaceId': user['workspaceId']}
        if not accounts.can_access(conn, user, kind, obj):
            raise accounts.AccessError('Acceso no autorizado')
        items.append(obj)
    return {'items': items, 'limit': limit,
            'nextCursor': rows[limit - 1][0] if len(rows) > limit else None}
