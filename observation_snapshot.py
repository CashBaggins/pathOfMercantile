"""Detach expensive calculations from the recorder's database read lock."""
from contextlib import closing, contextmanager
import sqlite3
import time


@contextmanager
def read_snapshot(path):
    """Release the recorder's rollback-journal lock before calculations and CSV I/O."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.12)) as source:
        with closing(sqlite3.connect(":memory:")) as db:
            deadline = time.monotonic() + 0.25

            def check(status, remaining, count):
                if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
                    raise sqlite3.OperationalError("Busy recorder")

            source.backup(db, pages=512, progress=check, sleep=0.01)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            yield db
