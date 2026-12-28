"""Local diagnostic checkpoints for one desktop archive run. Never an ACK or resume cursor."""
from contextlib import contextmanager
import sqlite3
from time import monotonic

from archive_wire import now, read, save


class Progress:
    def __init__(self, local, status):
        self.path = local / "progress.json"
        self.status = status
        self.start = monotonic()
        self.last_write = self.start
        self.stages = status["stages"] = {}
        self.copies = status["copies"] = {}
        try:
            old = read(self.path)
            if isinstance(old, dict) and old.get("phase") not in (None, "finished"):
                status["previous_unfinished"] = {
                    k: old.get(k) for k in ("started", "phase", "sampled", "copies")
                }
        except (OSError, ValueError):
            status["diagnostics"] = "Previous progress unreadable"

    def checkpoint(self, phase):
        self.last_write = monotonic()
        try:
            counts = {
                k: self.status[k]
                for k in ("new", "acknowledged", "pending")
                if k in self.status
            }
            save(
                self.path,
                dict(
                    started=self.status["started"],
                    sampled=now().isoformat(),
                    **counts,
                    phase=phase,
                    stages=self.stages,
                    copies=self.copies,
                    elapsed_ms=round(1000 * (self.last_write - self.start)),
                ),
            )
        except OSError as exc:
            self.status["diagnostics"] = f"Progress unavailable ({type(exc).__name__})"

    @contextmanager
    def stage(self, name):
        start = monotonic()
        row = self.stages[name] = dict(started=now().isoformat())
        self.checkpoint(name)
        try:
            yield
        except Exception as exc:
            row["error"] = getattr(exc, "sqlite_errorname", type(exc).__name__)
            raise
        finally:
            row["ms"] = round((monotonic() - start) * 1000, 1)

    def pulse(self, name):
        # Avoid per-page status writes. Actual delivery uses the existing durable queue.
        if monotonic() - self.last_write >= 5:
            self.checkpoint(name)


class CopyProgress:
    """SQLite backup callbacks report pages remaining, not who delayed a copy."""

    def __init__(self, name, progress=None):
        self.name = name
        self.progress = progress
        self.stats = dict(steps=0, busy=0, locked=0, regressions=0, done=False)
        if progress:
            progress.copies[name] = self.stats
        self.start = monotonic()
        self.position = 0

    def __call__(self, code, left, total):
        stats = self.stats
        stats["steps"] += 1
        base = code & 255
        if base == sqlite3.SQLITE_BUSY:
            stats["busy"] += 1
        elif base == sqlite3.SQLITE_LOCKED:
            stats["locked"] += 1
        elif code in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE):
            # A backwards move indicates recopied work. A restart before
            # progress advances past one step may not be visible here.
            if total - left < self.position:
                stats["regressions"] += 1
            self.position = total - left
            stats.update(remaining=left, pages=total, done=code == sqlite3.SQLITE_DONE)
        stats.update(code=code, ms=round(1000 * (monotonic() - self.start), 1))
        if self.progress and not stats["done"]:
            self.progress.pulse(self.name)
