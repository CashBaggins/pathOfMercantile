"""Detach expensive calculations from the recorder's database read lock."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
import sqlite3
import time


_display = ContextVar("display_snapshot", default=False)


@contextmanager
def display_replay():
    """Opt in only on background display workers, never the recorder or archive."""
    token = _display.set(True)
    try:
        yield
    finally:
        _display.reset(token)


@contextmanager
def read_snapshot(path):
    """Release the recorder's rollback-journal lock before calculations and CSV I/O."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.12)) as source:
        with closing(sqlite3.connect(":memory:")) as db:
            deadline = time.monotonic() + 0.25

            background = _display.get()
            best = None

            def check(status, remaining, count):
                nonlocal best, deadline
                if status == sqlite3.SQLITE_DONE:
                    return
                now = time.monotonic()
                # Backup releases the source between chunks. Allow a slow forward
                # pass, but bound busy loops and writer-induced restarts by the
                # same no-progress budget. A restart never resets the low water mark.
                if background and status == sqlite3.SQLITE_OK and (best is None or remaining < best):
                    best, deadline = remaining, now + 0.25
                elif now > deadline:
                    raise sqlite3.OperationalError("Snapshot stalled" if background else "Busy recorder")

            source.backup(db, pages=512, progress=check, sleep=0.01)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            yield db
