"""Private, bounded offline shadow journal. No integration with the production archive."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import zlib
from dataclasses import replace

from partial_evaluation import Control, Evaluation
from partial_replay import reducer
from partial_wallet import Cell, Confirmed, Grid, Poll, Shadow, Slot

VERSION = "wallet-study/v1"
MODES = ("automatic", "assisted", "simulated")
MAX_INPUT = 192 * 1024
MAX_RECORD = 256 * 1024
MAX_HEADER = 2 * 1024 * 1024
MAX_DECODE = 8 * 1024 * 1024
CHUNK = 32
BUDGET = 16 * 1024 * 1024
FILE = "partial-wallet-v1.sqlite3"


def encode(obj):
    return json.dumps(
        obj, default=vars, allow_nan=False, separators=(",", ":"), sort_keys=True, ensure_ascii=False
    ).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def _pack(obj, limit):
    raw = encode(obj)
    data = zlib.compress(raw, 1)
    if len(raw) > MAX_DECODE or len(data) > limit:
        raise ValueError("oversized evidence")
    return data


def _unpack(data):
    d = zlib.decompressobj()
    raw = d.decompress(data, MAX_DECODE + 1)
    if len(raw) > MAX_DECODE or not d.eof or d.unused_data:
        raise ValueError("invalid private record")
    return json.loads(raw)


def _local(root):
    root = Path(root).absolute()
    if os.name == "nt":
        import ctypes

        for path in (root, root.resolve()):
            if path.drive.startswith("\\") or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
                raise ValueError("require fixed local storage")
    return root / FILE


def _check_control(c, p):
    if (
        c.schema != "whole-wallet-control/v1"
        or c.capture != p.capture
        or c.status not in ("failed", "full", "manual", "deferred", "unknown", "sampling", "closed", "start")
        or (c.status == "closed" and (p.guarded or p.cells or p.veto != "panels closed"
                                      or c.totals or c.at_ms is not None or c.veto))
        or not isinstance(c.veto, str)
        or len(c.veto) > 128
        or not isinstance(c.totals, dict)
        or len(c.totals) > 1024
        or any(
            not isinstance(k, str)
            or not k
            or len(k) > 160
            or not isinstance(v, int)
            or isinstance(v, bool)
            or v < 0
            for k, v in c.totals.items()
        )
    ):
        raise ValueError("invalid control")
    if c.status == "full" and (
        c.veto
        or p.veto
        or not p.guarded
        or not isinstance(c.at_ms, int)
        or isinstance(c.at_ms, bool)
        or abs(c.at_ms - p.utc_ms) > 5000
    ):
        raise ValueError("invalid confirmation clock or guard")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def _invalid_number(value):
    raise ValueError("nonfinite evidence")


def parse(data):
    if not isinstance(data, bytes) or len(data) > MAX_INPUT:
        raise ValueError("invalid payload size")
    fields = json.loads(data, object_pairs_hook=_unique, parse_constant=_invalid_number)
    if fields.pop("schema") != "paired-cells/v1" or len(fields["cells"]) > 256:
        raise ValueError("unsupported input")
    fields["cells"] = tuple(Cell(**c) for c in fields["cells"])
    p = Poll(**fields)
    if any(
        not isinstance(v, str) or len(v) > 160
        for v in (p.league, p.session, p.character, p.scanner, p.calibration, p.revision, p.panel, p.veto)
    ) or not isinstance(p.guarded, bool):
        raise ValueError("invalid context")
    for c in p.cells:
        if (
            any(
                not isinstance(v, str) or len(v) > 256
                for v in (c.capture, c.key, c.kind, c.reason, c.evidence)
            )
            or c.item is not None
            and (not isinstance(c.item, str) or not c.item)
            or not isinstance(c.exhaustive, bool)
            or not isinstance(c.candidates, (list, tuple))
            or len(c.candidates) > 128
            or any(not isinstance(n, str) or not n for n in c.candidates)
        ):
            raise ValueError("invalid cell")
    return p


class Study:
    """Replay state. Each retained segment has a self-contained starting checkpoint."""

    def __init__(self, plan, mode):
        if mode not in MODES or len(plan["owners"]) > 1024 or len(plan["layouts"]) > 12:
            raise ValueError("invalid scope")
        self.plan = plan
        self.mode = mode
        self.shadow = reducer(plan)
        self.metrics = Evaluation()
        self.invalidated = False

    def checkpoint(self):
        s = self.shadow
        return dict(
            schema=VERSION,
            plan=self.plan,
            mode=self.mode,
            invalidated=self.invalidated,
            metrics=vars(self.metrics),
            grids=[
                Grid(name, layout, tuple(slots.values())) for (name, layout), slots in s.grids.items()
            ],
            seed=s.confirmed,
            blocked=s.blocked,
            full=s.full,
            watermark=s.watermark,
            previous=replace(s.previous, cells=()) if s.previous else None,
            scanners=sorted(s.scanners),
            disappeared=sorted(s.disappeared),
            rebase=sorted(s.rebase),
            streaks=s.streaks,
        )

    @classmethod
    def restore(cls, data):
        if data["schema"] != VERSION or data["mode"] not in MODES:
            raise ValueError("unknown checkpoint")
        obj = cls.__new__(cls)
        obj.plan = data["plan"]
        obj.mode = data["mode"]
        obj.invalidated = data["invalidated"]
        obj.metrics = Evaluation(data["metrics"])
        grids = tuple(
            Grid(g["panel"], g["layout"], tuple(Slot(**x) for x in g["slots"])) for g in data["grids"]
        )
        s = obj.shadow = Shadow(
            obj.plan["league"],
            obj.plan["revision"],
            grids,
            obj.plan["owners"],
            seed={k: Confirmed(**v) for k, v in data["seed"].items()},
            blocked=data["blocked"],
            last_full_ms=data["full"],
            observation_policy=obj.plan.get("observation_policy", "legacy/v1"),
        )
        s.watermark = data["watermark"]
        if data["previous"]:
            s.previous = Poll(**data["previous"])
        s.scanners = set(data["scanners"])
        s.disappeared = set(data["disappeared"])
        s.rebase = set(data["rebase"])
        s.streaks = {
            n: (tuple(map(tuple, rows)), tuple(ids)) for n, (rows, ids) in data["streaks"].items()
        }
        return obj

    def interrupt(self):
        self.shadow.streaks.clear()
        self.shadow.rebase.update(self.shadow.owners)
        self.metrics.censor()

    def apply(self, poll, control, lost=0, restart=False, tail=False):
        s = self.shadow
        counts = self.metrics.counts
        if lost or restart:
            self.interrupt()
            counts["transport_drops"] += lost
            counts["reloads"] += int(restart)
        if poll is None:
            self.interrupt()
            if not tail:
                counts["invalid_records"] += 1
            return None
        _check_control(control, poll)
        last = s.previous
        discontinuity = last and (last.scanner != poll.scanner or last.seq + 1 != poll.seq)
        if discontinuity:
            counts["sequence_breaks"] += 1
        if poll.revision != s.revision or poll.league != s.league or control.status == "manual":
            self.invalidated = True
        veto = "requires new plan" if self.invalidated else poll.veto or control.veto
        if control.status == "start":
            s.streaks.clear()
        receipt = s.observe(replace(poll, veto=veto))
        self.metrics.add(poll, receipt, control, interrupted=bool(discontinuity))
        return receipt


def _segment(db, key, visit=None):
    header, checksum, expected = db.execute(
        "SELECT header, checksum, records FROM segment WHERE id=?", (key,)
    ).fetchone()
    data = _unpack(header)
    if digest(data) != checksum:
        raise ValueError("checkpoint mismatch")
    study = Study.restore(data)
    count = 0
    for ix, blob, checksum in db.execute(
        "SELECT ix, payload, checksum FROM event WHERE seg=? ORDER BY ix", (key,)
    ):
        if ix != count or hashlib.sha256(blob).hexdigest() != checksum:
            raise ValueError("journal corruption or missing record")
        count += 1
        event = _unpack(blob)
        poll = parse(encode(dict(event["poll"], schema="paired-cells/v1"))) if event["poll"] else None
        control = Control(**event["control"]) if event["control"] else None
        r = study.apply(poll, control, event["lost"], event["restart"], event.get("tail", False))
        if encode(r) != encode(event["receipt"]):
            raise ValueError("receipt mismatch")
        if visit and r:
            visit(study, poll, control, r)
    if not count or count != expected:
        raise ValueError("incomplete segment")
    return study, count


def verify(root, visit=None, *, all_revisions=False):
    """Read-only replay after close. Prior evicted evidence is explicitly outside validation."""
    path = _local(root)
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        keys = [r[0] for r in db.execute("SELECT id FROM segment ORDER BY id")]
        if not keys:
            raise ValueError("no committed observations")
        current = _unpack(db.execute("SELECT header FROM segment WHERE id=?", (keys[-1],)).fetchone()[0])
        retained = 0
        revision_retained = 0
        previous = None
        for key in keys:
            header = _unpack(db.execute("SELECT header FROM segment WHERE id=?", (key,)).fetchone()[0])
            if previous and header["plan"]["revision"] == previous.plan["revision"]:
                if digest(header) != digest(previous.checkpoint()):
                    raise ValueError("discontinuous checkpoints")
            else:
                revision_retained = 0
            included = all_revisions or header["plan"] == current["plan"]
            study, n = _segment(db, key, visit if included else None)
            previous = study
            retained += n
            revision_retained += n
        return dict(
            schema=VERSION,
            mode=study.mode,
            revision=study.plan["revision"],
            retained=retained,
            revision_retained=revision_retained,
            rotated=keys[0] > 1,
            invalidated=study.invalidated,
            report=study.metrics.report(),
        )
    finally:
        db.close()


class Journal:
    """One exclusive background writer. SQLite rolls back uncommitted segment eviction too."""

    def __init__(self, root, plan, mode, *, budget=BUDGET):
        if budget < MAX_HEADER + CHUNK * MAX_RECORD or budget > BUDGET:
            raise ValueError("invalid retention budget")
        self.path = _local(root)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        self.budget = budget
        self.db = db = sqlite3.connect(self.path, timeout=0.15)
        try:
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA cache_size=-1024")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA max_page_count=8192")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS segment(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, header BLOB NOT NULL,
                    checksum TEXT NOT NULL, size INTEGER NOT NULL, records INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS event(
                    seg INTEGER, ix INTEGER, payload BLOB NOT NULL, checksum TEXT NOT NULL,
                    PRIMARY KEY(seg,ix)) WITHOUT ROWID;
            """
            )
            self.study = Study(plan, mode)
            latest = db.execute("SELECT MAX(id) FROM segment").fetchone()[0]
            self.restart = bool(latest)
            if latest:
                old, _ = _segment(db, latest)
                if old.mode != mode or old.plan["league"] != plan["league"]:
                    raise ValueError("use separate study directories")
                self.study = old
                self.replan(plan)
            self.index = 0
            self.total = db.execute("SELECT coalesce(sum(size),0) FROM segment").fetchone()[0]
        except BaseException:
            db.close()
            raise

    def replan(self, plan):
        """A new certified seed is a new study epoch, never a change in earnings."""
        old = self.study
        new = Study(plan, old.mode)
        if old.plan["league"] != plan["league"]:
            raise ValueError("foreign plan")
        if old.plan["revision"] == plan["revision"]:
            if old.plan != plan or old.shadow.grids != new.shadow.grids:
                raise ValueError("plan or layout changed without revision")
            return
        for row in self.db.execute("SELECT header FROM segment ORDER BY id DESC"):
            if _unpack(row[0])["plan"]["revision"] == plan["revision"]:
                raise ValueError("retired revision")
        before, after = old.shadow, new.shadow
        after.watermark = max(before.watermark, after.watermark)
        if after.legacy:
            after.disappeared.update(before.disappeared)
        for name in before.confirmed.keys() & after.owners.keys():
            if name not in after.confirmed:
                # Plans deliberately omit zeros. An omitted seed isn't proof
                # of a new zero or grounds to reject future guarded evidence.
                if after.legacy:
                    after.confirmed[name] = before.confirmed[name]
                    after.blocked.setdefault(name, "missing revised baseline")
                elif before.confirmed[name].total:
                    after.confirmed[name] = before.confirmed[name]
                    after.rebase.add(name)
        for name in before.blocked.keys() & after.owners.keys():
            after.blocked.setdefault(name, before.blocked[name])
        new.interrupt()
        self.study = new
        self.index = 0

    def append(self, data, control=None, lost=0):
        """Only malformed input is recoverable here. A write error stops this writer."""
        try:
            p = parse(data)
            if control is None:
                control = Control(p.capture, "unknown")
            _check_control(control, p)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            p = control = None
        header = None
        if not self.index:
            state = self.study.checkpoint()
            header = _pack(state, MAX_HEADER)
            header_hash = digest(state)
        tail = data is None and lost > 0
        receipt = self.study.apply(p, control, lost, self.restart, tail)
        event = dict(poll=p, control=control, lost=lost, restart=self.restart, tail=tail, receipt=receipt)
        payload = _pack(event, MAX_RECORD)
        size = len(payload) + (len(header) if header else 0)
        with self.db as db:
            while self.total + size > self.budget:
                oldest, n = db.execute("SELECT id,size FROM segment ORDER BY id LIMIT 1").fetchone()
                db.execute("DELETE FROM event WHERE seg=?", (oldest,))
                db.execute("DELETE FROM segment WHERE id=?", (oldest,))
                self.total -= n
            if header:
                self.key = db.execute(
                    "INSERT INTO segment(header,checksum,size) VALUES(?,?,0)", (header, header_hash)
                ).lastrowid
            db.execute(
                "INSERT INTO event VALUES(?,?,?,?)",
                (self.key, self.index, payload, hashlib.sha256(payload).hexdigest()),
            )
            db.execute("UPDATE segment SET size=size+?,records=records+1 WHERE id=?", (size, self.key))
        self.index = (self.index + 1) % CHUNK
        self.restart = False
        self.total += size
        return receipt

    def close(self):
        self.db.close()
