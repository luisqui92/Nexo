"""Private immutable local object adapter for a trusted laboratory directory.

No public web root, no overwrite, no untrusted path components. The future
S3 adapter must preserve these semantics. A crash after object creation may
leave an orphan: do not delete objects without a separate reconciliation.
"""
import hashlib
import os
from pathlib import Path
import re
import tempfile

KEY = re.compile(r'private/[0-9a-f]{64}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
MAX_BYTES = 80 * 1024 * 1024
CHUNK = 256 * 1024


class IntegrityError(ValueError):
    pass


class LocalObjectStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise ValueError('Invalid storage root')

    def _path(self,key):
        if not isinstance(key,str) or not KEY.fullmatch(key):
            raise ValueError('Invalid object key')
        path=self.root.joinpath(*key.split('/'))
        if not path.resolve().is_relative_to(self.root):
            raise ValueError('Invalid object path')
        return path

    @staticmethod
    def _measure(stream,expected_size,expected_hash,output=None):
        size=0
        digest=hashlib.sha256()
        while True:
            data=stream.read(CHUNK)
            if not data:
                break
            size+=len(data)
            if size>expected_size:
                raise IntegrityError('Object too large')
            digest.update(data)
            if output is not None:
                output.write(data)
        actual=digest.hexdigest()
        if size!=expected_size or actual!=expected_hash:
            raise IntegrityError('Object integrity mismatch')
        return size,actual

    def put_verified(self,key,stream,expected_size,expected_hash):
        if type(expected_size) is not int or not 1<=expected_size<=MAX_BYTES:
            raise ValueError('Invalid object size')
        if not isinstance(expected_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',expected_hash):
            raise ValueError('Invalid object hash')
        destination=self._path(key)
        destination.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        temp=None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent,prefix='.upload-',delete=False) as f:
                temp=Path(f.name)
                measured=self._measure(stream,expected_size,expected_hash,f)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(temp,destination) # atomic creation; never replace
            except FileExistsError:
                with destination.open('rb') as existing:
                    self._measure(existing,expected_size,expected_hash)
            return measured
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def read_verified(self,key,output,expected_size,expected_hash):
        if type(expected_size) is not int or not 1<=expected_size<=MAX_BYTES:
            raise ValueError('Invalid object size')
        if not isinstance(expected_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',expected_hash):
            raise ValueError('Invalid object hash')
        with self._path(key).open('rb') as source:
            return self._measure(source,expected_size,expected_hash,output)
