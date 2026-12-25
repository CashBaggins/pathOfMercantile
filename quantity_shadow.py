"""One-way, local-only sampling. No input, second screen grab, or live calibration."""
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Full, PriorityQueue, Queue
import random
import sqlite3
from threading import Event, Thread
import time
from uuid import uuid4

import numpy as np

from capture_evidence import scalar
import quantity_probe as probe

# Two isolated rings. The first subsequent gameplay session is sealed even
# across ascan reloads. Later sessions cannot evict its crops or annotations.
TILES = 512  # per split, 2 * 512 * 68 * 68 * 3 = 13.55 MiB total
PAGES = 16
PAGE_BYTES = 128 * 1024
INTERVAL = .2
TTL = 2.


def _encode(value):
    return json.dumps(value, separators=(",", ":"), default=scalar, allow_nan=False).encode()


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _session(live):
    # The two launchers can race. Get only the active gameplay key. An
    # unassigned crop must never leak into the open development cohort.
    try:
        uri = (live.parent/"observations.sqlite3").resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as db:
            row = db.execute("SELECT id, seen FROM gold_sessions WHERE ended IS NULL "
                             "ORDER BY start DESC LIMIT 1").fetchone()
        if row and abs(time.time()-row[1]) < 20:
            return row[0]
    except (OSError, sqlite3.Error, TypeError):
        pass
    return None


def partition(root, session):
    if not session:
        return "unassigned"
    path = root / "cohorts.json"
    cohort = json.loads(path.read_bytes()) if path.exists() else {}
    if not cohort:
        cohort["initial"] = session
        _write(path, _encode(cohort))
    if session != cohort["initial"] and not cohort.get("sealed"):
        cohort["sealed"] = session
        _write(path, _encode(cohort))
    return "sealed" if session == cohort.get("sealed") else "study"


class Ring:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir(exist_ok=True, parents=True)
        self.tile = self._last("rgb")
        self.page = self._last("jsonl")

    def _last(self, suffix):
        files = self.folder.glob("[0-9][0-9][0-9]."+suffix)
        last = max(files, key=lambda f: f.stat().st_mtime_ns, default=None)
        return int(last.stem) if last else 0

    def append(self, row, pixels=None):
        if pixels is not None:
            if len(pixels) != 68*68*3:
                raise ValueError("Unexpected crop size")
            self.tile = (self.tile+1) % TILES
            name = f"{self.tile:03}.rgb"
            _write(self.folder / name, pixels)
            row = dict(row, crop=name)
        data = _encode(row) + b"\n"
        if len(data) > PAGE_BYTES:
            raise ValueError("Oversize shadow record")
        target = self.folder / f"{self.page:03}.jsonl"
        if target.exists() and target.stat().st_size + len(data) > PAGE_BYTES:
            self.page = (self.page+1) % PAGES
            _write(self.folder / f"{self.page:03}.jsonl", data)
        else:
            with target.open("ab") as f:
                f.write(data)


class Study:
    """Single producer. The worker only gets detached facts and immutable bytes."""
    def __init__(self, live, reader):
        self.live = Path(live)
        self.root = self.live / "quantity-shadow"
        self.reader = reader
        self.run = uuid4().hex
        self.scanner = os.getenv("POM_SESSION")
        self.stats = Counter(dict.fromkeys(("attempted", "skipped", "dropped", "stale",
                                            "lost_checks", "evaluated", "alternatives",
                                            "resolved_numbers", "conflict", "uncertain", "error"), 0))
        self.tasks = PriorityQueue(maxsize=16)
        self.checks = Queue(maxsize=32)
        self.stop = Event()
        self.wake = Event()
        self.rng = random.Random()
        self.previous = {}
        self.at = self.visit = self.context = None
        self.seq = 0
        self.issues = []
        self.series = []
        self.last = 0
        self.thread = Thread(target=self._run, name="quantity-shadow", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.thread.join(timeout=.35)

    def observe(self, at, source, layout, xy, paired, rgb, baseline, signature):
        if self.stop.is_set():
            return
        now = time.monotonic()
        if self.at != at:
            if self.at is not None or now-self.last > TTL or self.context != paired:
                self._reset()
            self.at, self.last, self.context = at, now, paired
            if self.visit is None:
                self.visit = uuid4().hex
        name, value, reason, _ = baseline
        key = source, layout, xy
        old = self.previous.get(key)
        state = (name, value, reason, signature if reason else None)
        if old and old[0] == state:
            if reason:
                self.issues.append(old[1])
            self.stats["unchanged"] += 1
            return
        self.stats["changed"] += 1
        self.previous[key] = state, None
        if not reason and self.rng.randrange(80 if value == 0 else 24):
            self.stats["skipped"] += 1
            return
        self.stats["attempted"] += 1
        self.seq += 1
        priority = 0 if reason in ("digits", "unverified vacancy") else 1 if reason else 2
        try:
            if self.tasks.full() or priority == 2 and self.tasks.qsize() >= 4:
                raise Full
            data = rgb()
            if not isinstance(data, bytes) or len(data) != 68*68*3:
                raise ValueError("Non-native tile")
            digest = hashlib.sha256(data).hexdigest()
            oid = f"{self.run}-{self.seq}"
            row = dict(kind="tile", id=oid, visit=self.visit, utc=at, mono=now, rgb=digest,
                       source=source, layout=layout, xy=xy, paired=bool(paired),
                       theme=f"{source}-{layout}", wide=source == "bag" and xy in probe.ct.WIDE_BAG_SLOTS,
                       sample="challenge" if reason else "control", baseline=baseline)
            self.tasks.put_nowait((priority, self.seq, row, data))
            self.wake.set()
            self.previous[key] = state, oid
            self.stats["high_water"] = max(self.tasks.qsize(), self.stats["high_water"])
        except Full:
            self.stats["dropped"] += 1
        if reason:
            self.issues.append(self.previous[key][1])

    def _reset(self):
        self.visit = None
        self.previous.clear()
        self.series.clear()
        self.issues.clear()

    def finish(self, panel=None, matches=0, confirmed=False, warnings=0, unknown=0, veto=False):
        """Sample one group per actual confirmation run, including failed refreshes."""
        if self.at is None or self.stop.is_set():
            self._reset()
            return
        issues = tuple(self.issues)
        if panel and self.context:
            if matches == 1:
                self.series.clear()
            if matches <= 3:
                self.series.append(issues)
                self.series = self.series[-3:]
            if matches in (1, 3):
                stable = (len(self.series) == 3 and all(x == issues for x in self.series)
                          and len(issues) == warnings+unknown and all(issues))
                row = dict(kind="check", visit=self.visit, utc=self.at, mono=self.last, panel=panel,
                           matches=matches, warnings=warnings, unknown=unknown, stable=stable,
                           blockers=issues, confirmed=confirmed, veto=veto)
                try:
                    self.checks.put_nowait(row)
                    self.wake.set()
                except Full:
                    self.stats["lost_checks"] += 1
        else:
            self.series.clear()
        self.issues.clear()
        self.at = None

    def _run(self):
        try:
            if os.name == "nt":
                import win32api, win32process
                win32process.SetThreadPriority(win32api.GetCurrentThread(), -1)
            self.root.mkdir(exist_ok=True, parents=True)
            self._worker()
        except Exception as error:
            self.stop.set()
            print(f"Quantity shadow stopped: {error}", flush=True)
            try:
                _write(self.root/"health.json", _encode(dict(state="failed", error=str(error), run=self.run)))
            except OSError:
                pass

    def _worker(self):
        started = time.monotonic()
        model = hashlib.sha256(Path(probe.__file__).read_bytes()+Path(__file__).read_bytes()).hexdigest()
        calibration_error = None
        try:
            bank = probe.References.load(self.root/"controls.json", self.reader)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            calibration_error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            print(f"Quantity shadow glyphs only: {calibration_error}", flush=True)
            bank = probe.References()
        session = _session(self.live)
        split = partition(self.root, session)
        journal = Ring(self.root / split) if session else None
        info = dict(run=self.run, session=session, scanner=self.scanner, reader=self.reader,
                    model=model, calibration=bank.digest, calibration_error=calibration_error,
                    render=probe.RENDER, split=split)
        print(f"Quantity shadow initialized ({split}, {len(bank.empty)} vacancy controls, "
              f"{len(bank.strips)} artwork groups).", flush=True)
        next_tile = next_health = 0
        cpu = time.thread_time()
        while True:
            now = time.monotonic()
            closing = self.stop.is_set()
            if now >= next_health or closing:
                if not session and (session := _session(self.live)):
                    split = partition(self.root, session)
                    journal = Ring(self.root / split)
                    info.update(session=session, split=split)
                if closing:
                    self.stats["shutdown_drops"] = self.tasks.qsize()
                self.stats["cpu_ms"] = round((time.thread_time()-cpu)*1000, 3)
                state = "waiting for session" if not session else "ready" if bank.digest else "glyphs only"
                counts = dict(self.stats)
                if split == "sealed":
                    for k in ("conflict", "alternatives", "resolved_numbers", "agreement",
                              "quantity only", "uncertain"):
                        counts.pop(k, None)
                health = dict(info, at=time.time(), elapsed=now-started, queue=self.tasks.qsize(),
                              state="closed" if closing else state, counts=counts, reference_bytes=bank.size)
                _write(self.root/"health.json", _encode(health))
                next_health = now+(10 if session else 1)
            if not session:
                if closing:
                    return
                self.stop.wait(.15)
                continue
            while not self.checks.empty():
                journal.append(dict(info, **self.checks.get_nowait()))
            if closing:
                return
            if now < next_tile or self.tasks.empty():
                if self.tasks.empty():
                    self.wake.wait(1)
                    self.wake.clear()
                else:
                    self.stop.wait(max(0, next_tile-now))
                continue
            try:
                _, _, row, data = self.tasks.get_nowait()
            except Empty:
                continue
            lag = time.monotonic()-row["mono"]
            if lag > TTL:
                self.stats["stale"] += 1
                continue
            next_tile = time.monotonic()+INTERVAL
            t = time.perf_counter()
            try:
                img = np.frombuffer(data, np.uint8).reshape(68, 68, 3)
                result = probe.evaluate(bank, img, row["source"], row["layout"], row["xy"], row["baseline"])
            except Exception as error:
                result = dict(status="error", error=type(error).__name__)
            elapsed = round(1000*(time.perf_counter()-t), 3)
            row.update(info, result=result, latency_ms=elapsed, lag_ms=round(lag*1000, 2),
                       dropped=self.stats["dropped"])
            journal.append(row, data)
            status = result["status"]
            self.stats[status] += 1
            self.stats["evaluated"] += 1
            if status in ("alternative", "quantity only") and row["baseline"][2]:
                self.stats["resolved_numbers" if status == "quantity only" else "alternatives"] += 1
            self.stats["max_ms"] = max(self.stats["max_ms"], elapsed)
