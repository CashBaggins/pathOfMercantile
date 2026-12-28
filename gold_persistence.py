"""Ordered local recorder writes. The existing gold mutex owns this connection and spool.

Only the observation DB is authoritative. A blocked write is queued on an
independent, private SQLite file, not attached to the locked database.
The live watch loop uses gold_writer.Ordered to pump both paths off-thread.
Standalone callers can still use Recorder synchronously.
"""
from collections import deque
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time
from time import perf_counter
from uuid import uuid4

from gold_timing import Timing


# Leave room for the terminal checkpoint even when a prolonged stall fills the queue.
MAX_PACKETS = 8192
MAX_BYTES = 16 * 1024 * 1024
BATCH = 32

WALLET = """INSERT INTO wallet
    (id,segment,observed_utc,balance,previous_utc,net,area,scene,
     context,visibility,area_level,crossed_areas) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""
STATE = """INSERT OR REPLACE INTO gold_states
    (session,start,stop,focus,wallet_state,area,scene,level,panel,map_gold,bag,trace)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""


def busy(exc):
    code = getattr(exc, "sqlite_errorcode", 0)
    return code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def path_of(db):
    name = db.execute("PRAGMA database_list").fetchone()[2]
    return Path(name) if name else None


def pending(path):
    return path.with_name(path.name + ".pending")


def health(path):
    return path.with_name(path.name + ".health.json")


def _log(message):
    try:
        print(f"Gold persistence | {message}", flush=True)
    except OSError:
        pass


def _publish(path, *, cancelled=None, **fields):
    if path:
        try:
            dest = health(path)
            tmp = dest.with_suffix(".tmp" if cancelled is None else f".{fields['owner']}.tmp")
            tmp.write_text(json.dumps(dict(v=1, at=time.time(), **fields)), encoding="utf-8")
            if cancelled is not None and cancelled.is_set():
                tmp.unlink(missing_ok=True)
                return
            tmp.replace(dest)
        except OSError:
            pass  # Never fail recording just because the status file is open.


def starting(path, resume_id, start):
    _publish(path, state="starting", session=resume_id, blocked_since=start)
    _log("Waiting for database access before recording. This interval is unobserved.")


def _apply(db, packets, timing=None):
    """Only a committed transaction advances seq. An interrupted spool ACK is replay-safe."""
    stage = "begin"
    started = perf_counter()
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if timing:
                timing.duration(stage, perf_counter() - started)
            stage, started = "write", perf_counter()
            _write(db, packets)
            if timing:
                timing.duration(stage, perf_counter() - started)
            stage, started = "commit", perf_counter()
    except sqlite3.Error as exc:
        if timing:
            timing.count(stage + ("_busy" if busy(exc) else "_error"))
        raise
    finally:
        if timing:
            timing.duration(stage, perf_counter() - started)


def _write(db, packets):
    sid, owner, *_ = packets[0]
    cursor = db.execute(
        "SELECT seq FROM gold_recorder WHERE session=? AND owner=?", (sid, owner)
    ).fetchone()
    if not cursor:
        raise ValueError("Pending recorder data belongs to a different session owner")
    seq = cursor[0]
    for session, token, number, at, read, rows, wallet, final in packets:
        if (session, token) != (sid, owner) or number > seq + 1:
            raise ValueError("Invalid recorder queue sequence")
        if number <= seq:
            continue
        if wallet:
            if wallet[1] != sid:
                raise ValueError("Inconsistent wallet owner")
            db.execute(WALLET, wallet)
        for start, stop, focus, *rest in rows:
            if focus == "unobserved" and start < stop:
                # The previous tick may be a zero-duration point with a trace,
                # including the last tick before a resume. Its key is (session,
                # start). Leave the point intact and start the gap at the next
                # representable instant. Never extend the observed duration.
                if db.execute("""SELECT 1 FROM gold_states WHERE session=? AND
                                  start=? AND stop=start AND trace IS NOT NULL""",
                              (sid, start)).fetchone():
                    start = math.nextafter(start, stop)
            db.execute(STATE, (sid, start, stop, focus, *rest))
        result = db.execute(
            """UPDATE gold_sessions SET seen=?, last_read=?, ended=?
               WHERE id=? AND ended IS NULL AND seen<=?""",
            (at, read, at if final else None, sid, at),
        )
        if result.rowcount != 1:
            raise ValueError("Recorder checkpoint is stale or already closed")
        seq = number
    db.execute("UPDATE gold_recorder SET seq=? WHERE session=?", (seq, sid))


def _configure_spool(db):
    """Only the single-owner queue may reuse the file. Keep main writers compatible."""
    if db.execute("PRAGMA journal_mode").fetchone()[0] == "delete":
        db.execute("PRAGMA journal_mode=PERSIST")
        db.execute("PRAGMA journal_size_limit=1048576")


def _open_spool(path):
    spool = sqlite3.connect(pending(path), timeout=0)
    try:
        _configure_spool(spool)
        spool.execute("""CREATE TABLE IF NOT EXISTS queue(
                        seq INTEGER PRIMARY KEY, body BLOB NOT NULL, checksum BLOB NOT NULL)""")
        return spool
    except BaseException:
        spool.close()
        raise


def recover(db):
    """Called under the recorder mutex before opening/resuming any session."""
    path = path_of(db)
    if path is None or not pending(path).exists():
        return
    with closing(_open_spool(path)) as spool:
        while True:
            batch = spool.execute(
                "SELECT seq,body,checksum FROM queue ORDER BY seq LIMIT ?", (BATCH,)
            ).fetchall()
            if not batch:
                return
            packets = []
            for seq, body, check in batch:
                if sha256(body).digest() != check:
                    raise ValueError("Damaged recorder queue, preserving pending evidence")
                packet = json.loads(body)
                if packet[2] != seq:
                    raise ValueError("Inconsistent recorder queue key")
                packets.append(packet)
            _apply(db, packets)
            with spool:
                spool.execute("DELETE FROM queue WHERE seq<=?", (batch[-1][0],))
            _log(f"Recovered {len(batch)} queued checkpoints for {packets[0][0]}.")


class Recorder:
    """No sleeps in capture. One bounded transaction per pump, with backoff on BUSY."""

    def __init__(self, db, session):
        self.db, self.session = db, session
        self.timing = Timing()
        self.path = path_of(db)
        self.owner = uuid4().hex
        self.seq = self.size = self.durable = self.dropped = self.retries = 0
        self.queue = deque()
        self.delay = self.retry = self.notice = self.report = 0
        self.spool = None
        self.ack = 0
        self.since = None
        self.phase = None
        self.overflow = False
        self.atlas_pending = None

    @property
    def pressured(self):
        return bool(self.queue)

    def claim(self):
        """Part of the transaction that creates the session or verifies the resume."""
        self.db.execute("""CREATE TABLE IF NOT EXISTS gold_recorder(
            session TEXT PRIMARY KEY, owner TEXT NOT NULL, seq INTEGER NOT NULL)""")
        self.db.execute("INSERT OR REPLACE INTO gold_recorder VALUES (?,?,0)",
                        (self.session, self.owner))

    def ready(self):
        # This connection belongs solely to the recorder. A five-second sqlite
        # busy handler would block screenshots and the merchant capture loop.
        self.db.execute("PRAGMA busy_timeout=0")
        self.status("ready")

    def status(self, phase):
        now = time.monotonic()
        changed = self.phase != phase
        if not changed and now < self.report:
            return
        self.report = now + 1
        self.phase = phase
        volatile = self.queue[-1][0] - self.durable if self.queue else 0
        if self.atlas_pending and self.atlas_pending["seq"] <= self.seq - len(self.queue):
            self.atlas_pending = None
        before = perf_counter()
        _publish(self.path, state=phase, timing=self.timing.snapshot(),
                 session=self.session, queued=len(self.queue),
                 memory_only=volatile, bytes=self.size, retries=self.retries,
                 dropped=self.dropped, blocked_since=self.since, seq=self.seq,
                 persisted=self.seq - len(self.queue),
                 **({"atlas_pending": self.atlas_pending} if self.atlas_pending else {}))
        self.timing.duration("health", perf_counter() - before)
        if (changed or now >= self.notice) and (phase != "ready" or self.retries):
            self.notice = now + 15
            _log(f"{phase}, queued={len(self.queue)}, memory_only={volatile}, "
                 f"retries={self.retries}, dropped={self.dropped}")

    def _missing(self):
        # Freeze the exact prefix being spooled. New arrivals cannot become
        # durable merely because an earlier side transaction committed.
        if not self.queue or self.queue[-1][0] <= self.durable:
            return ()
        if self.queue[-1][0] == self.durable + 1:
            return (self.queue[-1],)
        return tuple(entry for entry in self.queue if entry[0] > self.durable)

    def _sync(self, missing=None):
        """A failed side write leaves the ordered copy in memory for the next attempt."""
        if missing is None:
            missing = self._missing()
        if not self.path or (not missing and not self.ack):
            return
        stage = "spool_save" if missing else "spool_ack"
        before = perf_counter()
        try:
            if self.spool is None:
                self.spool = _open_spool(self.path)
            with self.spool:
                if self.ack:
                    self.spool.execute("DELETE FROM queue WHERE seq<=?", (self.ack,))
                if missing:
                    self.spool.executemany("INSERT INTO queue VALUES (?,?,?)",
                                           ((i, b, sha256(b).digest()) for i, b in missing))
            self.ack = 0
            if missing:
                self.durable = missing[-1][0]
        except sqlite3.Error:
            # A busy diagnostic/spool file must not prevent the primary DB retry.
            self.timing.count(stage + "_error")
            self.status("memory only" if self.queue else "ack pending")
        finally:
            self.timing.duration(stage, perf_counter() - before)

    def _try(self, packets):
        try:
            _apply(self.db, packets, self.timing)
        except sqlite3.OperationalError as exc:
            if not busy(exc):
                raise
            self.retries += 1
            self._backoff()
            return False
        self.delay = self.retry = 0
        return True

    def _backoff(self):
        if self.since is None:
            self.since = time.time()
        self.delay = min(.5, max(.04, self.delay * 2))
        self.retry = time.monotonic() + self.delay

    def pump(self, *, force=False):
        if not self.queue:
            if self.ack:
                self._sync()
                if not self.ack:
                    self.status("ready")
            return
        if force or time.monotonic() >= self.retry:
            packets = [json.loads(self.queue[i][1]) for i in range(min(BATCH, len(self.queue)))]
            if self._try(packets):
                for _ in packets:
                    self.ack, body = self.queue.popleft()
                    self.size -= len(body)
                self.durable = max(self.durable, self.ack)
                if not self.queue:
                    self.since = None
                self._sync()
            elif self.durable != self.seq:
                self._sync()
        if not self.queue and not self.ack:
            self.status("ready")
        elif self.queue and not self.overflow:
            self.status("buffering" if self.durable == self.seq else "memory only")

    def submit(self, at, read, rows, wallet, final=False):
        """True means accepted in order, not necessarily visible in observations yet."""
        packet = (self.session, self.owner, self.seq + 1, at, read, rows, wallet, final)
        if not self.queue and self._try([packet]):
            self.seq += 1
            self.durable = self.seq
            if self.overflow:
                self.overflow = False
                self.since = None
                self.status("ready")
            return True
        body = json.dumps(packet, separators=(",", ":"), allow_nan=False).encode()
        if not final and (len(self.queue) >= MAX_PACKETS or self.size + len(body) > MAX_BYTES):
            self.overflow = True
            self.dropped += 1
            self.status("gap")
            return False
        self.overflow = False
        self.seq += 1
        self.size += len(body)
        self.queue.append((self.seq, body))
        self._sync()
        self.status("buffering" if self.durable == self.seq else "memory only")
        return True

    def close(self, timeout=.75):
        deadline = time.monotonic() + timeout
        try:
            while self.queue or self.ack:
                self.pump(force=True)
                if time.monotonic() >= deadline or not (self.queue or self.ack):
                    break
                if self.delay or self.ack:
                    time.sleep(min(.04, max(0, deadline - time.monotonic())))
            self._sync()
            if self.queue:
                self.status("deferred" if self.durable == self.seq else "undurable shutdown")
                return False
            self.status("ended")
            return True
        finally:
            if self.spool:
                self.spool.close()
                self.spool = None
