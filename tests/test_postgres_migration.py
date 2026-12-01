"""Integration tests require the disposable PostgreSQL CI service."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from scripts.migrate_postgres import migrate, TABLES

DSN = os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(DSN, 'PostgreSQL integration service not configured')
class PostgresMigration(unittest.TestCase):
    def test_snapshot_roundtrip_and_atomic_refusal(self):
        import psycopg
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, '-c', 'import server'], cwd=ROOT,
                           env={**os.environ, 'NEXO_DATA_DIR': folder}, check=True)
            source = Path(folder) / 'nexo.sqlite3'
            with sqlite3.connect(source) as conn:
                conn.execute("INSERT INTO users(id,username,name,role,password_hash,salt,active,created,workspace_id,workspace_kind,platform_admin) VALUES('u','qa','Asesor QA','admin','test-hash','test-salt',1,'2026-10-01','legacy','agency','1')")
                conn.execute("INSERT INTO sessions VALUES('session-hash','u',2000000000)")
                conn.execute("INSERT INTO login_attempts VALUES('attempt',1,2000000000)")
                conn.execute("INSERT INTO user_avatars VALUES('u','image/png',?)", (b'\x00\x01',))
                conn.execute("INSERT INTO records(id,kind,body,updated,workspace_id) VALUES('p','properties',?,'2026-10-01','legacy')", (json.dumps({'id':'p','title':'Casa ñ','workspaceId':'legacy','price':85000}),))
                conn.execute("INSERT INTO files VALUES('f','p','foto.jpg','image/jpeg',4,'f.jpg','2026-10-01')")
                conn.execute("INSERT INTO audit VALUES(42,'save_properties','p','2026-10-01')")
                conn.execute("INSERT INTO publications VALUES('pub','p','legacy','u','published',0,'{}','2026-10-01','2026-10-01')")
                conn.execute("INSERT INTO inquiries VALUES('inq','pub','legacy','u','{}','Nueva','2026-10-01')")
                conn.execute("INSERT INTO publication_reports VALUES('rep','pub','Otro','QA',0,'2026-10-01')")
                conn.execute("INSERT INTO api_rate_limits VALUES('rate',1,2000000000)")
            before = hashlib.sha256(source.read_bytes()).digest()
            with psycopg.connect(DSN) as check:
                self.assertEqual(check.execute('SELECT current_database()').fetchone()[0], 'nexo_test')
                self.assertIsNone(check.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            created = False
            try:
                report = migrate(source, DSN)
                created = True
                self.assertEqual(set(report), set(TABLES))
                self.assertTrue(all(n == 1 for n in report.values()), report)
                self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), before)
                with self.assertRaises(psycopg.errors.DuplicateSchema):
                    migrate(source, DSN)
                with psycopg.connect(DSN) as check:
                    self.assertEqual(check.execute("SELECT body->>'title' FROM nexo.records").fetchone()[0], 'Casa ñ')
                    self.assertEqual(check.execute("SELECT body FROM nexo.user_avatars").fetchone()[0], b'\x00\x01')
                    self.assertEqual(check.execute("INSERT INTO nexo.audit(action,created) VALUES('test','2026-10-01') RETURNING id").fetchone()[0], 43)
                    check.execute('DROP SCHEMA nexo CASCADE')
                created = False
                # A row referencing a non-existent tenant was allowed by the old
                # records table. PostgreSQL rejects it and rolls back the entire schema.
                with sqlite3.connect(source) as conn:
                    conn.execute("UPDATE records SET workspace_id='missing',body='{}' WHERE id='p'")
                with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                    migrate(source, DSN)
                with psycopg.connect(DSN) as check:
                    self.assertIsNone(check.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            finally:
                if created:
                    with psycopg.connect(DSN) as check:
                        check.execute('DROP SCHEMA nexo CASCADE')
