"""Approved local shadow only. No wallet, UI, settlement, feed or OCR outputs."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import monotonic, time_ns
from types import SimpleNamespace
from uuid import uuid4

import currency_tab as ct
import inventory_evidence
import paired_cells as pc
from bag_objects import CatalogReviewRequired, Objects
from partial_consumer import Consumer
from partial_evaluation import Control, whole_check
from partial_journal import encode, _local
from partial_replay import ownership

ENABLE = {"schema": "partial-wallet-shadow/v1", "enabled": True}
PACK = "objects-reviewed.npz"
OWNERS = dict.fromkeys(pc.LOCKED.values(), "currency")
LAYOUTS = [
    ["currency", 1],
    ["currency", 2],
    ["essence", 1],
    ["essence", 2],
    ["ritual", 1],
    ["runes", 1],
]


def directory(profile):
    return Path(profile) / "live" / "partial-wallet"


def _wallet(profile):
    # A before/after guard, never a source of optical confirmations.
    saved = json.loads((profile / "my_currency.json").read_bytes())
    if not isinstance(saved, dict) or not all(
        isinstance(q, int) and not isinstance(q, bool) and q >= 0 for q in saved.values()
    ):
        raise ValueError("invalid saved wallet")
    return saved


def _holds(sync):
    coverage = sync.coverage
    if coverage.get("panel") == "currency_partial":
        # The failure being evaluated cannot retroactively invalidate the
        # study's three samples. Prior plan holds remain in self.holds.
        transient = set(coverage["unresolved"]) - set(coverage["corrections"])
        coverage = dict(coverage, deferred=set(coverage["deferred"]) - transient)
    held = ownership(OWNERS, coverage)
    held.update(dict.fromkeys(sync.prior_manual.intersection(OWNERS), "manual"))
    return {n: why for n, why in held.items() if n in OWNERS}


def plan(league, saved, holds):
    # Positive floor only. A saved zero, split or old timestamp isn't evidence
    # of a current position in this visit. Never import an opening gain.
    seed = {
        n: dict(total=q, at_ms=None, bag=None, character="", session="")
        for n, q in saved.items()
        if n in OWNERS and q
    }
    return dict(
        schema="partial-wallet-plan/v1",
        observation_policy="paired-evidence/v2",
        league=league,
        revision=uuid4().hex,
        scope="conditional-visible-pair/v1",
        owners=OWNERS,
        layouts=LAYOUTS,
        seed=seed,
        coverage={"held": sorted(holds)},
        hold_reasons=dict(holds),
    )


def _binding(cx, at_ms):
    """Resolve one capture, never an inferred character or a repaired session."""
    # A crash leaves an open row forever. Apply the existing five-second
    # heartbeat test *before* uniqueness, even with many previous crashes.
    at = at_ms / 1000
    rows = cx.execute(
        """SELECT id,start,seen FROM gold_sessions
           WHERE ended IS NULL AND start <= ? AND seen >= start
           AND seen BETWEEN ? AND ? LIMIT 2""", (at, at - 5, at + 5)
    ).fetchall()
    if not rows:
        return None, "no current gameplay heartbeat"
    if len(rows) > 1:
        return None, "ambiguous gameplay sessions"
    session, start, seen = rows[0]
    # Only the latest recorder session can be resumed. A closed successor
    # or a new run starting while this job waited also fences an orphan.
    if not isinstance(session, str) or not session.strip() or len(session) > 160:
        return None, "invalid gameplay session"
    if cx.execute("SELECT 1 FROM gold_sessions WHERE start >= ? AND id <> ? LIMIT 1",
                  (start, session)).fetchone():
        return None, "superseded gameplay session"

    tables = {r[0] for r in cx.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('gold_recorder','gold_states')"
    )}
    owner = None
    if "gold_recorder" in tables:
        # claim() changes this token even on a same-session resume. The
        # writer commits seen and its sequence together under this claim.
        row = cx.execute("SELECT owner,seq FROM gold_recorder WHERE session=?", (session,)).fetchone()
        if not row or not isinstance(row[0], str) or not row[0].strip():
            return None, "missing gameplay recorder claim"
        # On resume the new claim initially inherits the old writer's
        # heartbeat. Wait for its own first checkpoint. Creation itself
        # supplies a timestamp for a brand new session.
        if row[1] == 0 and seen != start:
            return None, "awaiting resumed recorder heartbeat"
        owner = row[0]
    if "gold_states" in tables:
        span = cx.execute(
            """SELECT stop,focus FROM gold_states WHERE session=? AND start<=?
               ORDER BY start DESC LIMIT 1""", (session, at)
        ).fetchone()
        if span and span[1] == "unobserved" and at < span[0]:
            return None, "unobserved recorder interval"
    return (session, start, owner), ""


def _recorder(db, at_ms):
    # One read snapshot on the worker. Never create, repair or close a row.
    # A coverage commit can overlap a queued lookup. Allow one worker
    # idle interval for contention. Never reuse a previous identity.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as cx:
        cx.execute("BEGIN")
        return _binding(cx, at_ms)


def _session(db, at_ms):
    binding, _ = _recorder(db, at_ms)
    return binding[0] if binding else None


def _calibration(objects):
    from currency_validation import revision

    h = sha256(revision().encode())
    for name in (
        "paired_cells.py",
        "inventory_evidence.py",
        "bag_objects.py",
        "partial_runtime.py",
        "partial_journal.py",
        "partial_wallet.py",
        "partial_evaluation.py",
    ):
        h.update(Path(__file__).with_name(name).read_bytes())
    if objects and objects.held:
        h.update(encode(sorted(objects.held)))
    return h.hexdigest() + "/" + (objects.reference if objects else "no-exclusions")


@dataclass
class Tick:
    frame: pc._Frame
    seq: int
    state: SimpleNamespace
    control: Control
    revision: dict
    interrupted: str = ""
    closed: bool = False


class Worker(Consumer):
    """Only this daemon classifies objects, reads recorder identity or writes evidence."""

    def __init__(self, profile, scanner, objects, initial):
        self.scanner = scanner
        self.objects = objects
        self.calibration = _calibration(objects)
        self.db = profile / "observations.sqlite3"
        self.producer = None
        self.revision = initial["revision"]
        self.visit = ""
        self.binding = None
        self.visit_start = 0
        self.identity_gaps = 0
        self.last_health = 0
        self.faults = self.pairs = 0
        self.latest = {}
        super().__init__(directory(profile), encode(initial), mode="automatic", capacity=6)

    def send(self, tick):
        if self.stop.is_set():
            return False
        self.submitted += 1
        return self._submit(tick)

    def _prepare(self, job, control, revision, lost):
        frame = job.frame
        scope = job.revision
        interrupted = job.interrupted
        try:
            binding, issue = _recorder(self.db, frame.utc_ms)
        except (OSError, TypeError, ValueError, sqlite3.Error) as error:
            reason = getattr(error, "sqlite_errorname", type(error).__name__)
            binding, issue = None, f"recorder lookup: {reason}"
        session = binding[0] if binding else None
        resumed = self.binding is not None and binding != self.binding
        self.binding = binding
        # Bind to a single continuous guarded panel visit. No name attribution
        # and no linking character inventories using the configured watch.
        if not self.visit or lost or resumed:
            self.visit_start = job.seq
            self.visit = "visit/" + uuid4().hex
        identity = pc.Scope(
            scope["league"],
            session or "unresolved",
            self.visit,
            self.scanner,
            self.calibration,
            scope["revision"],
        )
        if self.producer is None:
            self.producer = pc.Producer(identity, self.objects)
        producer = self.producer
        revised = None if self.revision == scope["revision"] else encode(scope)
        if revised:
            self.revision = scope["revision"]
        if identity != producer.scope or lost:
            producer.revise(identity)
        # Match the real reader's first repeat, including a transfer with
        # unchanged totals. A prior stable visit isn't repeat one of this one.
        if job.state.matches == 1:
            producer.streak = 0
        producer.seq = job.seq
        producer.current = frame
        packet = producer.finish(frame.reading, job.state, interrupted=interrupted)
        if not binding:
            # Identity is independent of recognition. Retain available cells
            # for diagnosis, but break the visit and veto every comparison.
            self.identity_gaps += 1
            raw = json.loads(packet.data)
            interrupted = issue
            raw.update(guarded=False, veto=raw.get("veto") or issue)
            packet = replace(packet, data=encode(raw))
            producer.last_pair = None
            producer.streak = 0
        control = job.control
        # Preserve the guarded stock outcome only when it belongs to this
        # exact packet. Missing facts can never support an official comparator.
        if interrupted or not producer.last_pair:
            clean = job.closed and interrupted == "panels closed" and not resumed
            control = Control(packet.capture, "closed" if clean else "unknown")
            self.visit = ""
        elif (
            resumed
            or (control.status in ("failed", "full") and job.seq - self.visit_start + 1 < job.state.matches)
            or (control.status == "full" and producer.streak == 0)
        ):
            # The official reader can finish its own streak across a
            # recorder restart. Never compare it to a shorter shadow visit.
            control = Control(packet.capture, "unknown")
        elif control.status == "sampling" and job.state.matches == 1:
            control = replace(control, status="start")
        if control.capture != packet.capture:
            raise ValueError("mismatched paired outcome")
        if not producer.last_pair and control.status != "closed":
            self.faults += 1
        if producer.last_pair:
            self.pairs += 1
        self.latest = dict(
            session=session,
            last_status=control.status,
            at_ms=frame.utc_ms,
            last_gap=interrupted or frame.error or None,
            held_names=len(scope["hold_reasons"]),
        )
        return packet.data, control, revised

    def _notify(self):
        now = monotonic()
        if (
            now - self.last_health < 2
            and not self.stop.is_set()
            and self.latest.get("last_status") in ("sampling", "start")
        ):
            return
        try:
            health = self.health()
            health.update(
                schema="partial-wallet-health/v1",
                scanner=self.scanner,
                updated_ms=time_ns() // 1_000_000,
                pack=bool(self.objects),
                changed_icons=self.objects.changed if self.objects else None,
                held_objects=len(self.objects.held) if self.objects else None,
                scope="conditional visible only",
                account_confirmed=0,
                pairs=self.pairs,
                interruptions=self.faults,
                identity_gaps=self.identity_gaps,
                **self.latest,
            )
            health["alive"] = not self.stop.is_set()
            for key in ("service_ms", "latency_ms"):
                values = sorted(health.pop(key, ()))
                if values:
                    health["p95_" + key] = round(values[int(0.95 * (len(values) - 1))], 3)
            tmp = self.root / "health.tmp"
            tmp.write_bytes(encode(health))
            tmp.replace(self.root / "health.json")
            self.last_health = now
        except Exception as exc:
            print(f"Partial wallet health unavailable ({type(exc).__name__})", flush=True)


def _snapshot(sync, reading):
    # Do not queue mutable BalanceSync, its wallet, or a reference to the UI.
    warnings = tuple((sync.audit or {}).get("warnings", ()))
    return SimpleNamespace(
        previous=reading if sync.previous == reading else None,
        handled=reading if sync.handled == reading else None,
        matches=sync.matches,
        automatic=sync.automatic,
        pending=sync.pending,
        audit={"warnings": warnings} if sync.audit else None,
        prior_manual=bool(sync.prior_manual),
        checked=bool(sync.checked),
    )


class Source(pc.PairedSource):
    """A single guarded source. Its ordinary poll result always goes to BalanceSync first."""

    def __init__(self, profile, scanner, sync, evidence):
        self.profile = profile
        self.scanner = scanner
        self.saved = _wallet(profile)
        self.holds = _holds(sync)
        self.plan = plan(profile.name, self.saved, self.holds)
        self.seq = 0
        self.active = self.replan = False
        self.frame = None
        self.proofs = {}
        super().__init__(None, evidence)
        try:
            objects = _load_objects(directory(profile), self.reader)
            self.sink = Worker(profile, scanner, objects, self.plan)
        except Exception:
            self.screen.close()
            raise

    def poll(self):
        self.frame = None
        try:
            if not self.sink.stop.is_set():
                self.frame = pc._Frame(self.proofs)
        except Exception:
            self.sink.pending_loss += 1
            self.sink.dropped += 1
        self.reader.frame = self.frame
        try:
            return ct.ScreenSource.poll(self)
        finally:
            self.reader.frame = None

    def _reconcile(self, sync, saved):
        current = _wallet(self.profile)
        holds = _holds(sync)
        before = self.saved
        # A manual correction may have landed just before a real auto-save.
        if saved and getattr(sync, "partial_saved", None):
            baseline, expected = sync.partial_saved
        elif saved and sync.checked and sync.audit:
            baseline = sync.audit["before"]
            expected = sync.checked[1]
        else:
            baseline, expected = current, current
        changed = {
            n
            for n in OWNERS
            if before.get(n, 0) != baseline.get(n, 0) or current.get(n, 0) != expected.get(n, 0)
        }
        holds.update(dict.fromkeys(changed, "manual or external edit"))
        new = holds.keys() - self.holds.keys()
        self.saved = current
        if new or (self.replan and sync.automatic) or changed:
            self.holds.update(holds)
            self.plan = plan(self.profile.name, baseline, self.holds)
            self.replan = False
        return bool(changed)

    def after_publication(self, reading, sync, previous_stamp, saved, interrupted=""):
        frame, self.frame = self.frame, None
        if self.sink.stop.is_set() or (not self.active and reading is None):
            return
        try:
            self.seq += 1
            capture = f"{self.scanner}/{self.seq}"
            if frame is None or frame.reading is not reading:
                interrupted = interrupted or "poll unavailable"
            if reading is not None and self._reconcile(sync, saved):
                interrupted = "wallet edited"
            control = whole_check(capture, reading, sync, previous_stamp)
            if control.status == "manual" or not sync.automatic:
                self.replan = True
            closed = not interrupted and reading is None and self.status in ("Watching", "Bag")
            if reading is None:
                interrupted = interrupted or ("panels closed" if closed else self.status)
            self.active = reading is not None and not interrupted
            frame = frame or pc._Frame(self.proofs)
            # Detach only eligible 68px cells. No retained screen, panel or OCR pass.
            frame.eligible = {key: tile.copy() for key, tile in frame.eligible.items()}
            self.sink.send(
                Tick(frame, self.seq, _snapshot(sync, reading), control, self.plan, interrupted, closed)
            )
        except Exception:
            self.sink.pending_loss += 1
            self.sink.dropped += 1
            self.replan = True
            raise

    def close(self):
        try:
            super().close()
        finally:
            try:
                if not self.sink.close(timeout=0.75):
                    print("Partial wallet still draining, final observations uncertain.", flush=True)
            except Exception as exc:
                print(f"Partial wallet shutdown skipped ({type(exc).__name__})", flush=True)


def create_source(profile, scanner, sync, evidence):
    root = directory(profile)
    _local(root)
    if not scanner or not getattr(evidence, "enabled", True) or not (root / "enabled.json").is_file():
        return inventory_evidence.ScreenSource(evidence)
    config = json.loads((root / "enabled.json").read_bytes())
    if config != ENABLE or config["enabled"] is not True:
        return inventory_evidence.ScreenSource(evidence)
    return Source(profile, scanner, sync, evidence)


def _load_objects(root, reader):
    try:
        objects = Objects.load(root / PACK, reader)
        if objects and objects.changed:
            print(f"Partial wallet shadow checked {objects.changed} changed icons, "
                  f"held {len(objects.held)} of {len(objects.shapes)} reference objects", flush=True)
        return objects
    except Exception as exc:
        # Never include private paths or arbitrary exception messages.
        if isinstance(exc, CatalogReviewRequired):
            reason = "catalog changed or incomplete, review bag references"
        elif isinstance(exc, FileNotFoundError):
            reason = "bag reference pack missing"
        else:
            reason = f"bag references unavailable or unverified, {type(exc).__name__}"
        print(f"Partial wallet shadow running without object exclusions ({reason})", flush=True)
        return None
