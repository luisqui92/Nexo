"""Copy an upgraded Nexo SQLite snapshot to a NEW PostgreSQL nexo schema.

Run against an isolated target, never against an active deployment.
No source writes, no target replacement, one atomic transaction.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

# In dependency order. Explicit columns prevent silent data loss from schema drift.
TABLES = {
    'workspaces': 'id name kind active ai_enabled created',
    'users': 'id username name role password_hash salt active created email phone title avatar_color avatar_updated workspace_id workspace_kind platform_admin',
    'sessions': 'token_hash user_id expires',
    'login_attempts': 'attempt_key failures reset_at',
    'user_avatars': 'user_id mime body',
    'records': 'id kind body updated workspace_id',
    'files': 'id record_id filename mime size storage created',
    'audit': 'id action record_id created',
    'publications': 'id property_id workspace_id publisher_id status blocked body created updated',
    'inquiries': 'id publication_id workspace_id publisher_id body status created',
    'publication_reports': 'id publication_id reason details resolved created',
    'api_rate_limits': 'rate_key count reset_at',
}
JSON_TABLES = {'records', 'publications', 'inquiries'}
BASELINE = Path(__file__).resolve().parents[1] / 'migrations/postgres/0001_baseline.sql'


def canonical(row):
    values = [bytes(v).hex() if isinstance(v, (bytes, memoryview)) else v for v in row]
    return (json.dumps(values, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(',', ':')) + '\n').encode('utf-8')


def migrate(source, dsn):
    import psycopg
    from psycopg.types.json import Jsonb

    path = Path(source).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as src:
        src.execute('PRAGMA query_only=ON')
        src.execute('BEGIN')
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if tables != set(TABLES):
            raise ValueError('SQLite schema differs; upgrade a copy with the current Nexo first')
        for table, spec in TABLES.items():
            if {r[1] for r in src.execute(f'PRAGMA table_info({table})')} != set(spec.split()):
                raise ValueError(f'Unexpected columns in {table}')
        if src.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
        if src.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError('SQLite contains broken foreign keys')

        report = {}
        with psycopg.connect(dsn) as dst:
            # Creation and all inserts are transactional; an existing schema fails closed.
            dst.execute(BASELINE.read_text(encoding='utf-8'))
            for table, spec in TABLES.items():
                cols = spec.split()
                names = ','.join(cols)
                key = cols[0]
                body_index = cols.index('body') if table in JSON_TABLES else None
                source_rows = src.execute(f'SELECT {names} FROM {table} ORDER BY {key}')
                placeholders = ','.join(['%s'] * len(cols))
                query = f'INSERT INTO nexo.{table} ({names}) VALUES ({placeholders})'
                digest = hashlib.sha256()
                count = 0
                with dst.cursor() as writer:
                    while batch := source_rows.fetchmany(500):
                        converted = []
                        for row in batch:
                            values = list(row)
                            if body_index is not None:
                                values[body_index] = json.loads(values[body_index])
                            digest.update(canonical(values))
                            if body_index is not None:
                                values[body_index] = Jsonb(values[body_index])
                            converted.append(values)
                        writer.executemany(query, converted)
                        count += len(converted)
                # Independently read the destination in the same key order and compare
                # canonical contents, not merely the number of rows.
                actual = hashlib.sha256()
                actual_count = 0
                order = key if table == 'audit' else key + ' COLLATE "C"'
                with dst.cursor(name='verify_' + table) as reader:
                    reader.execute(f'SELECT {names} FROM nexo.{table} ORDER BY {order}')
                    for row in reader:
                        actual.update(canonical(row))
                        actual_count += 1
                if count != actual_count or digest.digest() != actual.digest():
                    raise ValueError(f'Content verification failed for {table}')
                report[table] = count
            # Preserve existing audit IDs and make future inserts start after them.
            dst.execute("SELECT setval(pg_get_serial_sequence('nexo.audit','id'), COALESCE(MAX(id),1), MAX(id) IS NOT NULL) FROM nexo.audit")
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Consistent SQLite snapshot, not live data')
    parser.add_argument('--confirm-new-target', action='store_true', required=True)
    args = parser.parse_args()
    dsn = os.environ.get('NEXO_MIGRATION_DSN')
    if not dsn:
        parser.error('Set NEXO_MIGRATION_DSN in the environment')
    try:
        report = migrate(args.source, dsn)
    except Exception as error:
        # PostgreSQL errors may include row values. Do not print raw exceptions.
        print(f'Migration failed ({type(error).__name__}); target transaction rolled back.', file=sys.stderr)
        return 1
    print(json.dumps({'verified_rows': report, 'media_copied': False}, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
