"""Read-only SQLite adapter for the transition; no schema or startup writes."""
from contextlib import contextmanager, closing
from pathlib import Path
import sqlite3


@contextmanager
def read_snapshot(path):
    uri = Path(path).resolve(strict=True).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        # Authentication and the actual CRM read share one consistent snapshot.
        yield conn
