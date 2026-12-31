"""One ordered recorder owner. Only the worker touches its connection and outbox."""
from collections import deque
from contextlib import closing
from itertools import islice
import json
import sqlite3
import threading
import time

import gold_persistence as gp

try:
    import gold_shadow
except Exception:  # An older bundle without the optional comparison must still record.
    gold_shadow = None


class Ordered(gp.Recorder):
    """The queue includes the in-flight head through successful COMMIT."""

    def __init__(self, db, session):
        super().__init__(db, session)
        if not self.path:
            raise ValueError("A background recorder needs a local file")
        self.cv = threading.Condition()
        self.times = deque()
        self.high = self.high_bytes = self.high_memory = 0
        self.shadow = None
        self.deadline = self.failure = self.result = None
        self.diagnostics = Notices(self)
        self.log = self.diagnostics.log
        # Normal shutdown always joins the writer under the mutex. An abort
        # during startup must not strand the process waiting on an idle queue.
        self.thread = threading.Thread(target=self._worker, name="Gold writer", daemon=True)

    def ready(self):
        # claim() belongs to the startup transaction. Never pass its
        # connection across threads or change another owner's busy timeout.
        self.db = None
        self.thread.start()
        self.diagnostics.start()
        self.shadow = gold_shadow.open_publisher(self) if gold_shadow else None

    def pump(self):
        # Session.update calls pump even for a coalesced heartbeat.
        if self.failure:
            raise RuntimeError("Gold writer failed") from self.failure

    @property
    def pressured(self):
        # A single newly admitted tick is normal (including a vendor tick).
        with self.cv:
            return self.overflow or self.since is not None or len(self.queue) > 1

    def status(self, phase):
        # _sync can report an outbox failure. The reporter samples the same
        # counters, independently of both capture and the database worker.
        self.diagnostics.wake.set()

    def submit(self, at, read, rows, wallet, final=False):
        if self.shadow is None:
            return self._submit(at, read, rows, wallet, final)
        # Withdraw the old comparison before admitting a wallet change. Only
        # accepted observations can set a new revision. Never wait on disk.
        gold_shadow.revoke(self, disable=final)
        accepted = self._submit(at, read, rows, wallet, final)
        if not final:
            gold_shadow.sample(self, at, read, wallet, accepted)
        return accepted

    def _submit(self, at, read, rows, wallet, final):
        started = time.perf_counter()
        number = self.seq + 1  # Single producer. No caller-owned mutable data crosses over.
        packet = (self.session, self.owner, number, at, read, rows, wallet, final)
        body = json.dumps(packet, separators=(",", ":"), allow_nan=False).encode()
        self.timing.duration("serialize", time.perf_counter() - started)
        with self.cv:
            if self.failure or self.deadline is not None:
                return False
            if not final and (len(self.queue) >= gp.MAX_PACKETS or self.size + len(body) > gp.MAX_BYTES):
                self.overflow = True
                self.dropped += 1
                return False
            self.overflow = False
            self.seq = number
            self.size += len(body)
            self.queue.append((number, body))
            self.times.append(time.perf_counter())
            self.high = max(self.high, len(self.queue))
            self.high_memory = max(self.high_memory, self.seq - self.durable)
            self.high_bytes = max(self.high_bytes, self.size)
            self.cv.notify()
        return True

    def _step(self, pending):
        before = time.perf_counter()
        packets = [json.loads(body) for _, body in pending]
        self.timing.duration("unpack", time.perf_counter() - before)
        try:
            written = self._try(packets)
        except sqlite3.OperationalError:
            # Full disk or temporary I/O failure. Do not miscount as lock
            # contention. Preserve the same bodies for repair and replay.
            self.timing.count("primary_errors")
            self._backoff()
            written = False
        with self.cv:
            if written:
                oldest = self.times[0]
                for seq, body in pending:
                    self.queue.popleft()
                    self.times.popleft()
                    self.size -= len(body)
                    if seq <= self.durable:
                        self.ack = seq
                self.durable = max(self.durable, pending[-1][0])
                self.since = None
            missing = () if written else self._missing()
        if written:
            self.timing.duration("commit_age", time.perf_counter() - oldest)
        self._sync(missing)

    def _drain(self):
        attempted = 0
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.queue or self.deadline is not None)
                if not self.queue:
                    break
                now = time.monotonic()
                if self.deadline is not None and now >= self.deadline:
                    break
                if self.retry > now:
                    # On a lock, spool new arrivals even during backoff. Do
                    # not spin if the side file is unavailable too.
                    if attempted == self.seq or self.durable == self.seq:
                        until = self.retry if self.deadline is None else min(self.deadline, self.retry)
                        self.cv.wait(until - now)
                        continue
                    attempted = self.seq
                    missing = self._missing()
                    pending = ()
                else:
                    pending = tuple(islice(self.queue, gp.BATCH))
                    attempted = self.seq
            if pending:
                self._step(pending)
            else:
                self._sync(missing)
        # No admissions after close. Include the reserved terminal even
        # when the primary write consumed the whole drain budget.
        self._sync()
        return not self.queue

    def _worker(self):
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                self.db = db
                self.result = self._drain()
        except Exception as exc:
            # An ownership/sequence violation is not a lock. Never let a
            # caller believe this worker closed its session successfully.
            self.failure = exc
            if self.shadow is not None:
                gold_shadow.revoke(self, disable=True)
            self.timing.count("writer_failure")
        finally:
            if self.spool:
                self.spool.close()
                self.spool = None

    def close(self, timeout=.75):
        if self.shadow is not None:
            gold_shadow.revoke(self, disable=True)
        with self.cv:
            if self.deadline is None:
                self.deadline = time.monotonic() + timeout
                self.cv.notify()
        # As with a synchronous close, the deadline bounds retries, not
        # the OS I/O call. Keep the mutex through the last write.
        self.thread.join()
        self.diagnostics.finish()
        self.pump()
        return self.result

    def stats(self):
        with self.cv:
            queued = len(self.queue)
            persisted = self.seq - queued
            oldest = round((time.perf_counter() - self.times[0]) * 1000, 1) if queued else 0
            fields = dict(session=self.session, owner=self.owner, queued=queued, bytes=self.size,
                          memory_only=self.seq - self.durable, dropped=self.dropped,
                          blocked_since=self.since, retries=self.retries, persisted=persisted,
                          seq=self.seq, peak_queued=self.high, peak_bytes=self.high_bytes,
                          peak_memory_only=self.high_memory, oldest_ms=oldest)
            copy = self.atlas_pending
            if copy and copy["seq"] > persisted:
                fields["atlas_pending"] = copy
            if self.failure:
                phase = "undurable shutdown"
            elif self.result is not None:
                phase = "ended" if self.result else (
                    "deferred" if not fields["memory_only"] else "undurable shutdown")
            elif self.overflow:
                phase = "gap"
            elif queued:
                phase = "memory only" if fields["memory_only"] else "buffering"
            else:
                phase = "ack pending" if self.ack else "ready"
        return dict(fields, state=phase, timing=self.timing.snapshot())


class Notices:
    """Lossy text and coalesced health. Neither can hold the writer or sampler."""

    def __init__(self, writer):
        self.writer = writer
        self.wake = threading.Event()
        self.cancelled = threading.Event()
        self.lines = deque(maxlen=64)
        self.stopping = False
        self.thread = threading.Thread(target=self._run, name="Gold diagnostics", daemon=True)

    def start(self):
        try:
            self.thread.start()
        except RuntimeError:
            self.writer.timing.count("diagnostics_unavailable")
            self.cancelled.set()

    def log(self, *args, flush=True):
        if self.cancelled.is_set():
            return
        if len(self.lines) == self.lines.maxlen:
            self.writer.timing.count("log_overflow")
        self.lines.append(args)
        self.wake.set()

    def _run(self):
        due = 0
        last = None
        next_summary = 0
        while not self.cancelled.is_set():
            self.wake.wait(max(0, due - time.monotonic()))
            self.wake.clear()
            ending = self.stopping
            now = time.monotonic()
            if ending or now >= due:
                due = now + 1
                try:
                    report = self.writer.stats()
                    state = report["state"]
                    # Do not alarm on an ordinary admission racing a fast commit.
                    transient = (state == "memory only" and report["oldest_ms"] < 500
                                 and report["blocked_since"] is None and "atlas_pending" not in report)
                    if ending or (not transient and (state != "ready" or last != state or now >= next_summary)):
                        before = time.perf_counter()
                        gp._publish(self.writer.path, cancelled=self.cancelled, **report)
                        self.writer.timing.duration("health", time.perf_counter() - before)
                        if self.cancelled.is_set():
                            return
                        if ending or last != state:
                            gp._log(f"{state}, queued={report['queued']}, memory_only={report['memory_only']}, "
                                    f"retries={report['retries']}, dropped={report['dropped']}")
                        next_summary = now + 15
                        last = state
                except Exception:
                    self.writer.timing.count("health_error")
            for _ in range(len(self.lines)):
                if self.cancelled.is_set():
                    return
                try:
                    before = time.perf_counter()
                    print(*self.lines.popleft(), flush=True)
                    self.writer.timing.duration("log", time.perf_counter() - before)
                except Exception:
                    self.writer.timing.count("log_error")
            if ending:
                return

    def finish(self):
        if self.cancelled.is_set():
            return
        self.stopping = True
        self.wake.set()
        self.thread.join(.1)
        if self.thread.is_alive():
            self.cancelled.set()
            self.wake.set()
