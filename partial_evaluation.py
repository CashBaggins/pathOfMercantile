"""One-way comparison against real whole-check outcomes. No wallet writes."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from partial_wallet import Poll, Receipt

MAX_PENDING = 64


@dataclass(frozen=True)
class Control:
    """Optional consumer-side companion to an unchanged paired-cells/v1 input."""

    capture: str
    status: str  # start, sampling, failed, full, deferred, manual, unknown, closed
    totals: dict[str, int] = field(default_factory=dict)
    at_ms: int | None = None
    veto: str = ""
    schema: str = "whole-wallet-control/v1"


def whole_check(capture, reading, sync, previous_stamp):
    """Pure adapter after BalanceSync.observe. Take one outcome per three-read attempt."""
    if reading is None or sync.previous != reading:
        return Control(capture, "unknown")
    if sync.matches != 3:
        return Control(capture, "sampling")
    audit = sync.audit or {}
    if sync.pending:
        warnings = audit.get("warnings", ())
        if not warnings:
            return Control(capture, "manual", veto="manual review")
        # The optical failures are already in the cell facts. Any additional
        # aggregate safeguard vetoes the proposal, including unknown new guards.
        global_hold = any(msg not in reading.warnings for msg in warnings)
        return Control(capture, "failed", veto="whole-check safeguard" if global_hold else "")
    if not sync.last_read or sync.last_read == previous_stamp or not sync.checked:
        return Control(capture, "unknown")
    coverage = sync.coverage
    unresolved = set().union(
        *(coverage.get(key, ()) for key in ("held", "overlap", "portable", "deferred", "manual"))
    )
    # A check is complete only for its actually audited panel. Never import
    # unrelated totals carried in sync.checked or a projected zero.
    visible = audit.get("stash", {})
    bag = audit.get("bag", {})
    saved = sync.checked[1]
    totals = {
        k: saved[k]
        for k in visible
        if k in saved and k in bag and k not in unresolved and saved[k] == visible[k] + bag[k]
    }
    partial = (
        not totals
        or reading.unknown
        or reading.warnings
        or audit.get("warnings")
        or reading.panel != "currency"
        or coverage.get("panel") != reading.panel
    )
    return Control(
        capture,
        "deferred" if partial else "full",
        totals,
        int(datetime.fromisoformat(sync.last_read).timestamp() * 1000),
    )


def blockers(receipt):
    """Count each class once per attempt, even if one uncertainty affects many items."""
    labels = set()
    if receipt.guard:
        labels.add("aggregate guard")
    for item in receipt.items.values():
        for reason in item.reasons:
            key, _, issue = reason.partition(": ")
            if key.startswith("bag/"):
                label = "bag quantity" if issue == "digits" else "bag identity or visibility"
            elif "/" in key:
                label = "stash quantity" if issue == "digits" else "stash identity or vacancy"
            elif key == "no prior holding":
                continue
            elif key in ("awaiting repeats", "decrease needs review", "manual"):
                label = key
            elif receipt.guard:
                continue
            else:
                label = "ownership or coverage"
            labels.add(label)
    return labels


def clutter(poll):
    bag = [c for c in poll.cells if c.key.startswith("bag/")]
    if len(bag) < 60 or any(c.kind in ("missing", "ambiguous") for c in bag):
        return "unresolved"
    n = sum(c.kind != "empty" for c in bag)
    return "empty" if not n else "1-5" if n <= 5 else "6+"


def _inc(table, name, key):
    row = table.setdefault(name, {})
    row[key] = row.get(key, 0) + 1


class Evaluation:
    """Bounded running statistics per revision. Independent labels are joined offline only."""

    def __init__(self, state=None):
        s = state or {}
        self.counts = Counter(s.get("counts", {}))
        self.items = s.get("items", {})
        self.blockers = Counter(s.get("blockers", {}))
        self.clutter = s.get("clutter", {})
        self.pending = s.get("pending", [])
        self.context = s.get("context")
        self.peak_ms = s.get("peak_ms", 0)

    def censor(self):
        self.counts["censored"] += len(self.pending)
        self.pending.clear()

    def _compare(self, totals, observed, key):
        for name, q in observed.items():
            tag = "uncovered" if name not in totals else "same" if totals[name] == q else "different"
            self.counts[f"{key}_{tag}"] += 1
            _inc(self.items, name, f"{key}_{tag}")

    def add(self, p: Poll, r: Receipt, control: Control, *, interrupted=False):
        context = [
            p.league,
            p.session,
            # Opaque visits never establish a character. A clean panel close
            # can preserve *session wait time* only, never an item comparison.
            "unattributed" if p.character.startswith("visit/") else p.character,
            p.scanner,
            p.calibration,
            p.revision,
            p.panel,
            p.layout,
        ]
        c = self.counts
        if interrupted or self.context != context or control.status in ("unknown", "manual"):
            self.censor()
        self.context = context
        c["polls"] += 1
        if r.guard in ("scope, revision or clock", "retired scanner", "reordered poll"):
            c["rejected_polls"] += 1
            self.censor()
            return
        c[control.status] += 1
        if r.kind == "gap":
            c["gaps"] += 1
            # A known veto still tells us the official check failed. Keep its
            # timeline. A genuine evidence gap cannot prove which success was next.
            if control.status == "closed":
                c["closed_waits"] += len(self.pending)
                self.pending = [[row[0], row[1], "time only"] for row in self.pending]
            elif not (p.guarded and (p.veto or control.veto)
                      and control.status in ("failed", "sampling", "start")):
                self.censor()
        fresh = {k: v.retained.total for k, v in r.items.items() if v.status != "stale"}
        if control.status == "failed":
            bucket = clutter(p)
            _inc(self.clutter, bucket, "failed")
            self.blockers.update(blockers(r))
            for name, d in r.items.items():
                if d.status == "stale":
                    _inc(self.items, name, "held")
                    if d.retained is not None:
                        _inc(self.items, name, "carried")
            # Do not turn dozens of never-owned empty slots into a recovery.
            # Keep all decisions on the receipt. A verified liquidation of a
            # previously positive holding is useful even if nothing remains.
            vacancies = [k for k, n in fresh.items() if not n and
                         not (r.items[k].previous and r.items[k].previous.total)]
            if vacancies:
                c["vacancy_confirmations"] += len(vacancies)
                for name in vacancies:
                    del fresh[name]
            if not fresh:
                return
            c["recovered"] += 1
            _inc(self.clutter, bucket, "recovered")
            c["confirmed"] += len(fresh)
            for name in fresh:
                _inc(self.items, name, "confirmed")
                c[r.items[name].status] += 1
            if len(self.pending) == MAX_PENDING:
                self.pending.pop(0)
                c["censored"] += 1
            self.pending.append([p.utc_ms, fresh])
        elif control.status == "full":
            # A later different amount is a comparison, never an accuracy label.
            self._compare(control.totals, fresh, "simultaneous")
            for name in (control.totals.keys() & r.items.keys()) - fresh.keys():
                _inc(self.items, name, "control_only")
                c["control_only"] += 1
            for at, observed, *flags in self.pending:
                delay = control.at_ms - at
                if delay < 0 or not (observed.keys() & control.totals.keys()):
                    c["censored"] += 1
                    continue
                c["followed"] += 1
                c["lead_ms"] += delay
                self.peak_ms = max(self.peak_ms, delay)
                for name in observed.keys() & control.totals.keys():
                    x = self.items[name]
                    x["lead_ms"] = x.get("lead_ms", 0) + delay
                if flags:
                    c["session_time_only"] += 1
                else:
                    self._compare(control.totals, observed, "subsequent")
            self.pending.clear()

    def report(self):
        c = self.counts
        return dict(
            counts=dict(c),
            recovery_scope="conditional visible pair",
            account_confirmed=0,
            account_basis="No exclusive account inventory supplied by paired-cells/v1",
            items=self.items,
            clutter=self.clutter,
            blockers=dict(self.blockers),
            open_attempts=len(self.pending),
            mean_lead_ms=c["lead_ms"] / c["followed"] if c["followed"] else None,
            peak_lead_ms=self.peak_ms if c["followed"] else None,
        )
