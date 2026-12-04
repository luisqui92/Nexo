"""Fresh Core v2 bootstrap on a disposable database, no production access."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import accounts
from scripts.bootstrap_core import bootstrap,provision_first_agency,MIGRATIONS,ROLE_NAMES

DSN=os.environ.get('NEXO_TEST_POSTGRES_DSN')

@unittest.skipUnless(DSN,'Requires disposable PostgreSQL')
class PostgresBootstrap(unittest.TestCase):
    def test_fresh_install_and_immutable_history(self):
        import psycopg
        with psycopg.connect(DSN) as owner:
            self.assertEqual(owner.execute('SELECT current_database()').fetchone()[0],'nexo_test')
            self.assertIsNone(owner.execute("SELECT to_regnamespace('nexo')").fetchone()[0])
        try:
            with self.assertRaises(ValueError): bootstrap(DSN,'wrong_database')
            result=bootstrap(DSN,'nexo_test')
            self.assertEqual(result['applied'],len(list(MIGRATIONS.glob('*.sql'))))
            self.assertEqual(bootstrap(DSN,'nexo_test')['applied'],0)
            with tempfile.TemporaryDirectory() as tmp:
                for p in MIGRATIONS.glob('*.sql'): shutil.copyfile(p,Path(tmp)/p.name)
                with (Path(tmp)/'0001_baseline.sql').open('a') as stream: stream.write('\n-- changed\n')
                with self.assertRaises(ValueError): bootstrap(DSN,'nexo_test',directory=tmp)
            agency=provision_first_agency(DSN,'nexo_test',company='Agencia QA',username='gerencia',name='Gerencia QA',password='fixture-bootstrap-password')
            with self.assertRaises(ValueError):
                provision_first_agency(DSN,'nexo_test',company='Otra',username='otra',name='Otra',password='fixture-bootstrap-password')
            with psycopg.connect(DSN) as owner:
                self.assertEqual(owner.execute('SELECT count(*) FROM nexo.workspaces').fetchone()[0],1)
                u=owner.execute('SELECT role,password_hash,salt,platform_admin FROM nexo.users WHERE id=%s',(agency['managerId'],)).fetchone()
                self.assertEqual(u[0],'admin')
                self.assertEqual(u[1],accounts.password_hash('fixture-bootstrap-password',u[2]))
                self.assertEqual(u[3],'0')
                self.assertEqual(owner.execute('SELECT status,advisor_limit FROM nexo.workspace_subscriptions').fetchone(),('restricted',0))
                self.assertEqual(owner.execute('SELECT ai_enabled FROM nexo.workspaces').fetchone()[0],0)
                self.assertEqual(owner.execute("SELECT count(*) FROM nexo.sessions").fetchone()[0],0)
                owner.execute("CREATE ROLE nexo_api_runtime LOGIN PASSWORD 'ci-only-runtime-password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
                owner.execute('GRANT nexo_client_writer,nexo_authenticator TO nexo_api_runtime')
            from psycopg.conninfo import make_conninfo
            from nexo_api.private_service import preflight
            runtime=make_conninfo(DSN,user='nexo_api_runtime',password='ci-only-runtime-password')
            self.assertEqual(preflight(runtime,'nexo_test'),result['total'])
            with self.assertRaises(ValueError): preflight(runtime,'wrong_database')
            with self.assertRaises(ValueError): preflight(DSN,'nexo_test')
            with psycopg.connect(DSN) as owner:
                owner.execute('GRANT nexo_provider_worker TO nexo_api_runtime')
            with self.assertRaises(ValueError): preflight(runtime,'nexo_test')
            with psycopg.connect(DSN) as owner:
                owner.execute('REVOKE nexo_provider_worker FROM nexo_api_runtime')
                owner.execute("UPDATE nexo.schema_migrations SET sha256=repeat('0',64) WHERE name='0001_baseline.sql'")
            with self.assertRaises(ValueError): preflight(runtime,'nexo_test')

        finally:
            with psycopg.connect(DSN) as owner:
                owner.execute('DROP SCHEMA IF EXISTS nexo CASCADE')
                owner.execute('DROP ROLE IF EXISTS nexo_api_runtime')
                for role in reversed(ROLE_NAMES): owner.execute('DROP ROLE IF EXISTS '+role)
