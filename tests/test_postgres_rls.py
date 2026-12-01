"""Real PostgreSQL checks of restricted role, RLS, reuse and SQLite parity."""
import json
import os
from pathlib import Path
import sqlite3
import unittest

import crm_postgres
import crm_repository

DSN = os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[1]
ROWS = [
    ('a1', 'clients', {'id':'a1','advisorId':'u1'}, 'a'),
    ('a2', 'clients', {'id':'a2','advisorId':'u2'}, 'a'),
    ('a3', 'clients', {'id':'a3','advisorId':'u1'}, 'a'),
    ('b1', 'clients', {'id':'b1','advisorId':'u1'}, 'b'),
    ('p1', 'properties', {'id':'p1','advisorIds':['u1','u2']}, 'a'),
    ('p2', 'properties', {'id':'p2','advisorIds':['u2']}, 'a'),
    ('j1', 'transcription_jobs', {'id':'j1'}, 'a'),
]


@unittest.skipUnless(DSN, 'PostgreSQL integration service not configured')
class PostgresRLS(unittest.TestCase):
    def test_read_role_isolation_and_repository_parity(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from psycopg.conninfo import make_conninfo
        from contextlib import closing

        # Only the disposable CI database may be modified by this fixture.
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0], 'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            owner.execute((ROOT/'migrations/postgres/0001_baseline.sql').read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,0,'2026-10-01')", (wid,wid))
            for rid, kind, body, wid in ROWS:
                owner.execute("INSERT INTO nexo.records VALUES (%s,%s,%s,'2026-10-01',%s)", (rid,kind,Jsonb(body),wid))
            owner.execute((ROOT/'migrations/postgres/0002_crm_read_rls.sql').read_text())
            owner.execute("CREATE ROLE nexo_test_reader LOGIN PASSWORD 'ci-only-reader-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute("GRANT nexo_crm_reader TO nexo_test_reader")
        try:
            reader_dsn = make_conninfo(DSN, user='nexo_test_reader', password='ci-only-reader-password')
            with psycopg.connect(reader_dsn, autocommit=True) as reader, closing(sqlite3.connect(':memory:')) as legacy:
                legacy.row_factory = sqlite3.Row
                legacy.execute('CREATE TABLE records(id text,kind text,body text,workspace_id text)')
                legacy.executemany('INSERT INTO records VALUES(?,?,?,?)',
                                   [(rid,kind,json.dumps(body),wid) for rid,kind,body,wid in ROWS])
                a = {'id':'u1','workspaceId':'a','role':'advisor'}
                b = {'id':'u1','workspaceId':'b','role':'advisor'}
                admin = {'id':'manager','workspaceId':'a','role':'admin'}
                for user in (a,b,admin):
                    for kind in crm_repository.KINDS:
                        for after in ('','a1','a3'):
                            expected = crm_repository.page(legacy,user,kind,1,after)
                            actual = crm_postgres.page(reader,user,kind,1,after)
                            self.assertEqual(actual,expected)
                with reader.transaction():
                    reader.execute('SET LOCAL ROLE nexo_crm_reader')
                    # No tenant context remains after any earlier adapter call.
                    self.assertEqual(reader.execute('SELECT id FROM nexo.records').fetchall(), [])
                    reader.execute("SELECT set_config('nexo.workspace_id','a',true),set_config('nexo.user_id','u1',true),set_config('nexo.user_role','advisor',true)")
                    # Deliberately omit tenant and advisor predicates to exercise RLS.
                    ids = {row[0] for row in reader.execute('SELECT id FROM nexo.records')}
                    self.assertEqual(ids, {'a1','a3','p1'})
                for sql in ('SELECT * FROM nexo.users','DELETE FROM nexo.records','UPDATE nexo.records SET body=body','ALTER TABLE nexo.records DISABLE ROW LEVEL SECURITY'):
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        with reader.transaction():
                            reader.execute('SET LOCAL ROLE nexo_crm_reader')
                            reader.execute(sql)
                self.assertEqual(crm_postgres.page(reader,b,'clients',25)['items'][0]['id'],'b1')
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                owner.execute('DROP ROLE nexo_test_reader')
                owner.execute('DROP ROLE nexo_crm_reader')
