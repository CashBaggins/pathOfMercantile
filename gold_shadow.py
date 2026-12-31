"""Opt-in, local-only gold research. Never a source for a sizing decision."""
import hashlib
import json
import mmap
import os
import queue
import sqlite3
import struct
import threading
import time
import zlib
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

# A fresh trial ID, inherited by children, keeps old recorders and readers apart.
TRIAL = os.getenv("POM_GOLD_SHADOW", "")
ENABLED = os.name == "nt" and len(TRIAL) == 32 and all(c in "0123456789abcdef" for c in TRIAL)
_SIZE = 1024
_HEADER = struct.Struct("<II")


def _mapping(folder):
    # Same local namespace and CRC convention as order_notice. No path resolution I/O.
    path = os.path.normcase(os.path.abspath(folder))
    key = hashlib.sha256(os.fsencode(path)).hexdigest()
    return mmap.mmap(-1, _SIZE, tagname=rf"Local\MercantileGold-v1-{TRIAL}-{key}")


def _process(pid):
    """A mapping can be held open by a reader after death. Check process incarnation too."""
    import win32api
    import win32event
    import win32process
    handle = win32api.OpenProcess(0x100000 | 0x1000, False, pid)  # synchronize + limited query
    try:
        created = win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
        return created if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_TIMEOUT else None
    finally:
        handle.Close()


def _frame(fields):
    raw = json.dumps(fields, allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(raw) + _HEADER.size > _SIZE:
        raise ValueError("oversized gold sample")
    return (_HEADER.pack(len(raw), zlib.crc32(raw)) + raw).ljust(_SIZE, b"\0")


def _in_window(start, observed, read):
    # The authoritative ledger stores ISO timestamps at datetime precision.
    return (observed.tzinfo is not None and
            datetime.fromtimestamp(start, timezone.utc) <= observed <= datetime.fromtimestamp(read, timezone.utc))


class Publisher:
    """One publisher per claimed writer. Only admitted checkpoints can carry an amount."""

    def __init__(self, writer):
        self.buf = _mapping(writer.path.parent)
        self.invalidate()
        self.pid = os.getpid()
        self.created = _process(self.pid)
        self.start = time.time()
        self.amount = self.revision = self.observed = self.last = None
        self.count = self.total_us = self.peak_us = 0

    def invalidate(self):
        self.buf[0:8] = bytes(8)

    def publish(self, writer, at, read, wallet, accepted):
        # On a refused packet or lost continuity, no old amount can reappear on a
        # later hidden heartbeat. Wait for actual confirmation in this generation.
        if not accepted or writer.failure or (self.last is not None and not 0 <= at - self.last <= 3):
            self.amount = self.revision = self.observed = None
        self.last = at
        if accepted and wallet:
            observed = datetime.fromisoformat(wallet[2])
            if wallet[1] != writer.session or read != at or not _in_window(self.start, observed, at):
                self.amount = self.revision = self.observed = None
            else:
                if wallet[3] != self.amount:
                    self.revision = writer.seq
                self.amount, self.observed = wallet[3], observed.timestamp()
        # The FIFO head remains present until the primary transaction succeeds.
        # durable can include the outbox. ack concerns cleanup. Neither is this proof.
        # Only the sampler appends. A concurrent retirement can only advance this prefix.
        seq = writer.seq
        committed = seq - len(writer.queue)
        data = dict(pid=self.pid, created=self.created, start=self.start, session=writer.session,
                    owner=writer.owner, seq=seq, committed=committed, revision=self.revision,
                    amount=self.amount, observed=self.observed, read=read, tick=at,
                    mono=time.monotonic(), accepted=accepted, publish_count=self.count,
                    publish_us=self.total_us, peak_us=self.peak_us)
        self.buf[:] = _frame(data)


def open_publisher(writer):
    if ENABLED:
        try:
            return Publisher(writer)
        except Exception:
            pass  # No live comparison is preferable to stopping observation.


def revoke(writer, *, disable=False):
    pub = writer.shadow
    if pub is not None:
        try:
            pub.invalidate()
        except Exception:
            disable = True
        if disable:
            writer.shadow = None


def sample(writer, at, read, wallet, accepted):
    # Best effort, no disk, reader lock, waiting on the writer or callbacks to the UI.
    pub = writer.shadow
    if pub is None:
        return
    try:
        if writer.failure is None:
            started = time.perf_counter_ns()
            pub.publish(writer, at, read, wallet, accepted)
            us = (time.perf_counter_ns()-started) // 1000
            pub.count += 1
            pub.total_us += us
            pub.peak_us = max(pub.peak_us, us)
        if writer.failure is not None or pub is not writer.shadow:
            pub.invalidate()
    except Exception:
        revoke(writer, disable=True)


def _snapshot(folder):
    try:
        with _mapping(folder) as buf:
            data = buf[:]
            size, crc = _HEADER.unpack_from(data)
            if not size:
                return None, "absent"
            raw = data[_HEADER.size:_HEADER.size+size]
            if len(raw) != size or zlib.crc32(raw) != crc:
                return None, "torn"
            s = json.loads(raw)
            if _process(s["pid"]) != s["created"] or not s["created"]:
                return None, "dead"
            if data != buf[:]:
                return None, "racing"
            return s, None
    except Exception:
        return None, "unavailable"


def _reason(s, start, now, mono, ttl, previous):
    if not (s["session"] and s["owner"] and s["created"]):
        return "rejected"
    if not (s["start"] <= start <= now):
        return "other_run"
    if not (0 <= now-s["tick"] <= ttl and 0 <= mono-s["mono"] <= ttl):
        return "sampler_stale"
    if not (type(s["seq"]) is int and type(s["committed"]) is int
            and 0 <= s["committed"] <= s["seq"]):
        return "sequence"
    if previous:
        if previous["owner"] == s["owner"]:
            if (any(previous[k] != s[k] for k in ("session", "start", "pid", "created"))
                    or any(s[k] < previous[k] for k in ("seq", "tick", "mono", "committed", "publish_count"))
                    or (s["publish_count"] == previous["publish_count"] and s != previous)
                    or (previous["revision"] is not None and s["revision"] is not None
                        and (s["revision"] < previous["revision"] or
                             (s["amount"] != previous["amount"] and s["revision"] <= previous["seq"])))):
                return "regressed"
        elif s["start"] <= previous["start"]:
            return "old_owner"
    if s["accepted"] is not True:
        return "rejected"
    if type(s["amount"]) is not int or s["amount"] < 0 or type(s["revision"]) is not int:
        return "no_confirmation"
    if not (s["read"] <= s["tick"] and 0 < s["revision"] <= s["seq"]
            and _in_window(s["start"], datetime.fromtimestamp(s["observed"], timezone.utc), s["read"])):
        return "invalid"
    if s["committed"] < s["revision"]:
        return "pending_amount"
    return "eligible"


def _identity(s):
    return s["session"], s["owner"], s["revision"], s["amount"]


class Comparison:
    """Per reader, one current scan. Hold ambiguous cases out of the recovery count."""

    def __init__(self):
        self.last = self.entry = None

    def read(self, folder, start, ttl):
        s, reason = _snapshot(folder)
        if reason:
            return None, reason
        reason = _reason(s, start, time.time(), time.monotonic(), ttl, self.last)
        if reason in ("eligible", "no_confirmation", "pending_amount", "rejected"):
            self.last = s
        return s, reason

    def compare(self, step, start, before, after, result, baseline, session):
        a, first = before
        b, second = after
        reason = second if second != "eligible" else first
        if reason == "eligible" and _identity(a) != _identity(b):
            reason = "changed_during_read"
        if reason == "eligible" and session is not None and session != b["session"]:
            reason = "session_mismatch"
        if step == "sizing":
            self.entry = ((start, _identity(b)) if reason == "eligible" and result
                          and result["balance"] == b["amount"] else None)
        if step == "final" and reason == "eligible" and self.entry != (start, _identity(b)):
            reason = "sizing_changed"
        if reason != "eligible":
            return reason
        if result is not None:
            return "agree" if result["balance"] == b["amount"] else "disagree"
        # A missing DB answer is never itself proof that we could safely recover.
        return "candidate" if baseline in ("seen_stale", "SQLITE_BUSY", "SQLITE_LOCKED") else "unverified"


@lru_cache(maxsize=4)
def _comparison(folder):
    return Comparison()


class Probe:
    def __init__(self, folder, scan, stage, ttl):
        self.start = time.perf_counter()
        self.folder, self.scan, self.stage, self.ttl = folder, scan, stage, ttl
        self.reader = _comparison(folder)
        if stage == "sizing":
            self.reader.entry = None
        self.before = self.reader.read(folder, scan, ttl)
        self.row = self.error = None
        self.checked = None
        self.sql = time.perf_counter()

    def finish(self, result):
        end = time.perf_counter()
        after = self.reader.read(self.folder, self.scan, self.ttl)
        s, reason = after
        at = time.time()
        sid, start, seen, ended, last = self.row or (None,)*5
        if result is not None:
            baseline = "ok"
            sid = result["session"]
        elif isinstance(self.error, sqlite3.Error):
            baseline = getattr(self.error, "sqlite_errorname", "sqlite")
        elif self.error:
            baseline = type(self.error).__name__
        elif not sid or ended is not None or self.scan < start:
            baseline = "session"
        elif self.checked is not None and start <= self.scan <= self.checked and self.checked-seen > self.ttl:
            baseline = "seen_stale"
        else:
            baseline = "other"
        verdict = self.reader.compare(self.stage, self.scan, self.before, after, result, baseline, sid)
        if verdict == "candidate" and self.row is not None and (
            ended is not None or not start <= self.scan <= at or seen > at
        ):
            verdict = "unverified"
        data = dict(at=at, scan=self.scan, stage=self.stage, baseline=baseline, verdict=verdict,
                    before=self.before[1], after=reason, session=sid, seen=seen, last_read=last,
                    db_amount=result and result["balance"], sample=s,
                    sql_checked=self.checked, producer_age_ms=round((at-s["tick"])*1000, 1) if s else None,
                    sql_ms=round((end-self.sql)*1000, 3),
                    probe_ms=round((self.sql-self.start+time.perf_counter()-end)*1000, 3))
        _offer(self.folder, self.stage == "preview", data)


def begin(folder, scan, stage, ttl):
    if ENABLED and stage:
        return Probe(folder, scan, stage, ttl)


# Bounded, lossy diagnostics. Separate processes own preview vs sizing. Never wait
# for a file operation or for the tail to flush on worker exit.
_sink = None
_losses = 0


def _offer(folder, preview, data):
    global _sink, _losses
    if _sink is None:
        q = queue.Queue(maxsize=64)
        threading.Thread(target=_write, args=(q,), name="Gold comparison", daemon=True).start()
        _sink = q
    try:
        _sink.put_nowait((folder, preview, dict(data, lost=_losses)))
    except queue.Full:
        _losses += 1


def _write(q):
    global _losses
    while True:
        folder, preview, data = q.get()
        try:
            path = Path(folder) / "live" / ("gold-shadow-" + TRIAL + ("-preview" if preview else "-engine") + ".jsonl")
            raw = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
            with path.open("ab") as f:
                if f.tell() + len(raw) <= 4 * 1024 * 1024:
                    f.write(raw)
                else:
                    _losses += 1
        except Exception:
            _losses += 1
