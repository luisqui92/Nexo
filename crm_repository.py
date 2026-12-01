"""Tenant-scoped CRM reads. Keep SQL details behind a narrow repository API."""
import json
import re

import accounts

KINDS = ('clients', 'properties', 'visits', 'operations', 'events')
DEFAULT_LIMIT = 25
MAX_LIMIT = 100


def page_parameters(query):
    if set(query) - {'limit', 'after'} or any(len(v) != 1 for v in query.values()):
        raise ValueError('Parámetros de paginación inválidos')
    raw = query.get('limit', [str(DEFAULT_LIMIT)])[0]
    if not re.fullmatch(r'[0-9]{1,3}', raw) or not 1 <= int(raw) <= MAX_LIMIT:
        raise ValueError('El límite debe estar entre 1 y 100')
    after = query.get('after', [''])[0]
    if len(after) > 128 or (after and not re.fullmatch(r'[A-Za-z0-9_-]+', after)):
        raise ValueError('Cursor inválido')
    return int(raw), after


def page(conn, user, kind, limit, after=''):
    """Keyset pagination by stable record ID, never by an offset or client tenant."""
    if kind not in KINDS or not 1 <= limit <= MAX_LIMIT:
        raise ValueError('Consulta inválida')
    workspace = user['workspaceId']
    where = ['r.workspace_id=?', 'r.kind=?', 'r.id>?']
    args = [workspace, kind, after]
    if user['role'] != 'admin':
        if user['role'] != 'advisor':
            raise accounts.AccessError('Acceso no autorizado')
        if kind == 'properties':
            where.append("""json_type(r.body,'$.advisorIds')='array' AND EXISTS (
                SELECT 1 FROM json_each(r.body,'$.advisorIds') a
                WHERE a.type='text' AND a.value=?)""")
        else:
            where.append("json_type(r.body,'$.advisorId')='text' AND json_extract(r.body,'$.advisorId')=?")
        args.append(user['id'])
    rows = conn.execute(
        'SELECT r.id,r.body FROM records r WHERE ' + ' AND '.join(where) +
        ' ORDER BY r.id LIMIT ?', (*args, limit + 1)
    ).fetchall()
    items = []
    for row in rows[:limit]:
        obj = {**json.loads(row['body']), 'workspaceId': workspace}
        # Defense in depth: preserve the same authorization policy as the old API.
        if not accounts.can_access(conn, user, kind, obj):
            raise accounts.AccessError('Acceso no autorizado')
        items.append(obj)
    return {'items': items, 'limit': limit,
            'nextCursor': rows[limit - 1]['id'] if len(rows) > limit else None}
