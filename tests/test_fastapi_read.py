"""ASGI tests against a real, isolated SQLite database and current session policy."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import accounts
import crm_repository

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ('fastapi','httpx'))
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(AVAILABLE, 'Install requirements-api.txt for ASGI integration tests')
class FastAPIRead(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from httpx import ASGITransport, AsyncClient
        from nexo_api.app import create_app
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'nexo.sqlite3'
        subprocess.run([sys.executable, '-c', 'import server'], cwd=ROOT,
                       env={**os.environ,'NEXO_DATA_DIR':self.tmp.name}, check=True)
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("INSERT INTO workspaces VALUES('other','Otra empresa','agency',1,0,'2026-10-01')")
            self.user = accounts.create_user(conn, {'name':'QA','username':'qa-user','password':'test-password-123'}, 'advisor', '2026-10-01')
            self.token = accounts.session(conn, self.user['id'])
            for rid, owner, wid in [('a',self.user['id'],'legacy'),('b','other-user','legacy'),('c',self.user['id'],'legacy'),('d',self.user['id'],'other')]:
                conn.execute('INSERT INTO records(id,kind,body,updated,workspace_id) VALUES(?,?,?,?,?)',
                             (rid,'clients',json.dumps({'id':rid,'advisorId':owner}),'2026-10-01',wid))
            self.expected = crm_repository.page(conn,self.user,'clients',1)
        self.client = AsyncClient(transport=ASGITransport(app=create_app(self.path)),base_url='http://localhost')
        self.addAsyncCleanup(self.client.aclose)
        self.auth = {'Cookie':accounts.COOKIE+'='+self.token}

    async def test_same_pagination_contract_and_tenant_filter(self):
        response = await self.client.get('/api/v2/crm/clients?limit=1',headers=self.auth)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),self.expected)
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        second = await self.client.get('/api/v2/crm/clients?limit=1&after=a',headers=self.auth)
        self.assertEqual([r['id'] for r in second.json()['items']],['c'])
        self.assertIsNone(second.json()['nextCursor'])

    async def test_unauthorized_revoked_and_bad_queries(self):
        self.assertEqual((await self.client.get('/api/v2/crm/clients')).status_code,401)
        for suffix in ('?limit=101','?limit=1&limit=2','?workspaceId=other'):
            self.assertEqual((await self.client.get('/api/v2/crm/clients'+suffix,headers=self.auth)).status_code,400)
        self.assertEqual((await self.client.get('/api/v2/crm/transcription_jobs',headers=self.auth)).status_code,404)
        self.assertEqual((await self.client.post('/api/v2/crm/clients',headers=self.auth)).status_code,405)
        self.assertEqual((await self.client.get('/api/v2/crm/clients',headers={**self.auth,'Host':'outside.example'})).status_code,400)
        with sqlite3.connect(self.path) as conn:
            conn.execute('DELETE FROM sessions')
        self.assertEqual((await self.client.get('/api/v2/crm/clients',headers=self.auth)).status_code,401)

    async def test_read_only_database_and_optional_basic_gate(self):
        from httpx import ASGITransport, AsyncClient
        from nexo_api.app import create_app
        from nexo_api.persistence import read_snapshot
        with read_snapshot(self.path) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute('DELETE FROM records')
        async with AsyncClient(transport=ASGITransport(app=create_app(self.path,basic_password='test-gate')),base_url='http://localhost') as client:
            self.assertEqual((await client.get('/api/v2/crm/clients',headers=self.auth)).status_code,401)
            self.assertEqual((await client.get('/api/v2/crm/clients',headers=self.auth,auth=('user','test-gate'))).status_code,200)
