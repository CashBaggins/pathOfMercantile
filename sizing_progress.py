"""Best-effort desktop counter. Only the watcher owns the active attempt."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Condition, Lock, Thread
import time


class SizingProgress:
    """One writer and one replaceable pending sample across watcher retries."""

    def __init__(self):
        # Reports only take _work. Changing the active token takes _commit
        # then _work so it cannot race a final rename or a report.
        self._work = Condition()
        self._commit = Lock()
        self._active = self._pending = self._worker = None

    @contextmanager
    def attempt(self, path):
        # Even a balance retry can have the same session, scan and destination.
        token = object()
        with self._commit, self._work:
            self._active, self._pending = token, None
            self._error = None
        last = None

        def report(route, total, sizes):
            nonlocal last
            now = time.monotonic()
            if last is not None and now - last < .15:
                return
            last = now
            with self._work:
                if self._active is not token:
                    return
                if self._worker is None:
                    worker = Thread(target=self._run, name="sizing-progress", daemon=True)
                    try:
                        worker.start()
                    except (OSError, RuntimeError) as exc:
                        self._error = str(exc)
                        return
                    self._worker = worker
                self._pending = token, path, dict(route=route, total=total, sizes=sizes)
                self._work.notify()

        try:
            yield report
        finally:
            # Fence an already issued rename before revalidation. Never join
            # the writer or drain pending work on the calculation thread.
            error = None
            with self._commit, self._work:
                if self._active is token:
                    error = self._error
                    self._active = self._pending = None
                    self._work.notify()
            if error:
                try:
                    print(f"[WARN] Sizing progress missed an update: {error}")
                except (OSError, ValueError):
                    pass  # A closed console must not mask a calculation error.

    def _run(self):
        while True:
            with self._work:
                self._work.wait_for(lambda: self._pending or self._active is None)
                if self._active is None:
                    self._worker = None
                    return
                token, path, sample = self._pending
                self._pending = None
            try:
                self._publish(token, path, sample)
            except OSError as exc:
                # A locked counter can miss a sample. The next one retries.
                with self._work:
                    if self._active is token:
                        self._error = str(exc)

    def _publish(self, token, path, sample):
        tmp = None
        try:
            with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                    prefix=f".{path.name}.", delete=False) as file:
                tmp = Path(file.name)
                json.dump(sample, file)
            # Same Windows sharing retries as scan_protocol.replacement, but
            # only the atomic replace holds the fence. A newer sample or
            # retirement cancels the wait without delaying the producer.
            for attempt in range(6):
                with self._commit:
                    if self._active is not token:
                        return
                    try:
                        tmp.replace(path)
                    except PermissionError as exc:
                        self._error = exc.strerror or str(exc)
                    else:
                        tmp = None
                        self._error = None
                        return
                with self._work:
                    if attempt == 5 or self._work.wait_for(
                            lambda: self._pending or self._active is not token, .05):
                        return
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
