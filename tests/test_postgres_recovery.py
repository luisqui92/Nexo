"""Real pg_dump/pg_restore round-trip, disposable PostgreSQL only."""
import os
from pathlib import Path
import tempfile
import unittest
import accounts
from scripts.postgres_backup import create_backup,restore_drill,verify_archive
from scripts.recover_manager import recover_manager

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')
ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(DSN,'Requires disposable PostgreSQL')
class PostgresRecovery(unittest.TestCase):
    def test_recovery_and_restore(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from psycopg.conninfo import make_conninfo
        password='fixture-recovery-password'
        original,salt=accounts.password_values(password)
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
            for migration in sorted((ROOT/'migrations/postgres').glob('*.sql')):
                owner.execute(migration.read_text())
            for wid in ('a','b'):
                owner.execute("INSERT INTO nexo.workspaces VALUES (%s,%s,'agency',1,0,'2026-10-01')",(wid,wid))
            for uid,wid,role in [('admin-a','a','admin'),('admin-b','b','admin'),('advisor-a','a','advisor')]:
                owner.execute("INSERT INTO nexo.users VALUES (%s,%s,%s,%s,%s,%s,1,'2026-10-01','','','','','',%s,'agency','0')",
                              (uid,uid,uid,role,original,salt,wid))
                owner.execute("INSERT INTO nexo.sessions VALUES(%s,%s,4102444800)",(uid+'-session',uid))
            owner.execute("INSERT INTO nexo.records(id,kind,body,updated,workspace_id) VALUES('client','clients',%s,'2026-10-01','a')",(Jsonb({'id':'client','name':'Fixture ñ','advisorId':'advisor-a'}),))
            owner.execute("CREATE ROLE nexo_recovery_test LOGIN PASSWORD 'ci-only-recovery-password' NOSUPERUSER NOBYPASSRLS")
            owner.execute("GRANT nexo_crm_reader TO nexo_recovery_test")
        try:
            with self.assertRaises(ValueError):
                recover_manager(DSN,'b','admin-a','new-recovery-password','ticket-001')
            with self.assertRaises(ValueError):
                recover_manager(DSN,'a','advisor-a','new-recovery-password','ticket-001')
            runtime=make_conninfo(DSN,user='nexo_recovery_test',password='ci-only-recovery-password')
            with self.assertRaises(ValueError):
                recover_manager(runtime,'a','admin-a','new-recovery-password','ticket-001')
            self.assertEqual(recover_manager(DSN,'a','admin-a','new-recovery-password','ticket-001'),1)
            with psycopg.connect(DSN) as owner:
                digest,salt2=owner.execute("SELECT password_hash,salt FROM nexo.users WHERE id='admin-a'").fetchone()
                self.assertEqual(digest,accounts.password_hash('new-recovery-password',salt2))
                self.assertEqual(owner.execute("SELECT password_hash FROM nexo.users WHERE id='admin-b'").fetchone()[0],original)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.sessions").fetchone()[0],2)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.audit WHERE action='operator_manager_recovery_v2'").fetchone()[0],1)
            with tempfile.TemporaryDirectory() as tmp:
                folder=create_backup(DSN,tmp)
                archive,manifest=verify_archive(folder)
                self.assertEqual(manifest['tables']['sessions'],2)
                self.assertEqual(manifest['tables']['records'],1)
                self.assertEqual(archive.stat().st_mode&0o777,0o600)
                result=restore_drill(DSN,folder)
                self.assertTrue(result['isolated'])
                self.assertTrue(result['sessionsRevoked'])
                self.assertEqual(result['tables'],len(manifest['tables']))
                with psycopg.connect(DSN) as owner:
                    self.assertEqual(owner.execute("SELECT count(*) FROM nexo.sessions").fetchone()[0],2)
                    self.assertEqual(owner.execute("SELECT body->>'name' FROM nexo.records WHERE id='client'").fetchone()[0],'Fixture ñ')
                    self.assertEqual(owner.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'nexo_restore_%'").fetchone()[0],0)
                with archive.open('ab') as out: out.write(b'corrupted')
                with self.assertRaises(ValueError): restore_drill(DSN,folder)
        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA nexo CASCADE')
                for role in ('nexo_recovery_test','nexo_market_public','nexo_authenticator','nexo_provider_worker','nexo_ai_worker','nexo_client_writer','nexo_crm_reader'):
                    owner.execute('DROP ROLE '+role)
