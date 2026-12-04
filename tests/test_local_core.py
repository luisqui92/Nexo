import os
from pathlib import Path
import tempfile
import unittest
from scripts.local_core import load_secrets,dsn,FIELDS

class LocalCore(unittest.TestCase):
    def test_generated_credentials_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'.env.local'
            with self.assertRaises(ValueError): load_secrets(p)
            first=load_secrets(p,create=True)
            self.assertEqual(set(first),set(FIELDS))
            self.assertEqual(len(set(first.values())),3)
            self.assertEqual(first,load_secrets(p,create=True))
            self.assertIn('host=127.0.0.1 port=55432 dbname=nexo_local user=nexo_api_runtime',dsn(first))
            self.assertNotIn(first['NEXO_LOCAL_OWNER_PASSWORD'],dsn(first))
            if os.name!='nt': self.assertEqual(p.stat().st_mode&0o777,0o600)
            p.write_text('malformed')
            with self.assertRaises(ValueError): load_secrets(p,create=True)
            self.assertEqual(p.read_text(),'malformed')
