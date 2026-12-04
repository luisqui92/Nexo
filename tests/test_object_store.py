import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from nexo_api.object_store import LocalObjectStore,IntegrityError


class ObjectStore(unittest.TestCase):
    def test_integrity_and_immutability(self):
        key='private/'+'a'*64+'/12345678-1234-1234-1234-123456789abc'
        data=b'private data'
        digest=hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            store=LocalObjectStore(root)
            with self.assertRaises(IntegrityError):
                store.put_verified(key,io.BytesIO(b'wrong'),len(data),digest)
            self.assertFalse((Path(root)/key).exists())
            def put():
                return store.put_verified(key,io.BytesIO(data),len(data),digest)
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(lambda _:put(),range(2))),[(len(data),digest)]*2)
            self.assertEqual((Path(root)/key).read_bytes(),data)
            changed=b'different'
            with self.assertRaises(IntegrityError):
                store.put_verified(key,io.BytesIO(changed),len(changed),hashlib.sha256(changed).hexdigest())
            self.assertEqual((Path(root)/key).read_bytes(),data)
            self.assertEqual(list((Path(root)/key).parent.glob('.upload-*')),[])
            with self.assertRaises(ValueError):
                store.put_verified('../outside',io.BytesIO(data),len(data),digest)
