"""Short, serialized merchant commits. No capture, OCR or sleeps under the gate."""
import logging
import sqlite3
import threading
import time


class Deferred(Exception):
    """Stop touching the producer after the shared shutdown deadline."""


class Writes:
    def __init__(self):
        self.gate = threading.Lock()
        self.stopping = threading.Event()
        self.deadline = None
        self.retries = {}
        self.blocked = {}
        self.last = {}

    def stop_by(self, deadline):
        self.deadline = deadline
        self.stopping.set()

    def run(self, stage, work, *, commit=False, deadline=None):
        """Only replay a read, a single prepared insert or an atomic boundary.

        While active retain the same work item under backpressure. Limit
        each wait, release the gate between attempts, and let the other
        worker progress. Once stopping, never start another attempt late.
        """
        delay = 0.02
        while True:
            end = self.deadline if self.stopping.is_set() else deadline
            if end is not None and time.monotonic() >= end:
                raise Deferred(stage)
            try:
                if commit:
                    with self.gate:
                        if self.stopping.is_set() and time.monotonic() >= self.deadline:
                            raise Deferred(stage)
                        result = work()
                else:
                    result = work()
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0)
                if (code & 255) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if stage not in self.blocked:
                    self.blocked[stage] = time.time()
                    logging.getLogger(__name__).warning(
                        "Merchant %s blocked (%s), retaining work", stage, code
                    )
                self.last[stage] = code
                self.retries[stage] = self.retries.get(stage, 0) + 1
            else:
                self.blocked.pop(stage, None)
                return result
            if self.stopping.is_set():
                time.sleep(max(0, min(delay, self.deadline - time.monotonic())))
            else:
                remaining = (
                    delay if deadline is None else max(0, deadline - time.monotonic())
                )
                self.stopping.wait(min(delay, remaining))
            delay = min(delay * 2, 0.25)
