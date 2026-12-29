"""Presentation bridge. The shared reader owns precedence and user-report storage."""
import csv
from dataclasses import dataclass
import json
from datetime import datetime, timezone
from uuid import uuid4

import desk_progress
import desk_observer
import scan_planner
import trade_log

try:
    import execution_assertions as reports
except ModuleNotFoundError as exc:
    if exc.name != "execution_assertions":
        raise
    reports = None


def current(profile, record):
    if not profile or not record or reports is None:
        return None
    try:
        return reports.completion(profile, record)
    except (OSError, KeyError, TypeError, ValueError):
        return None  # A missed read is never a correction.


def history(profile):
    if reports is not None:
        yield from reports.history(profile)
        return
    # Standalone operation with the original immutable mark archive.
    for path in desk_progress.history(profile):
        try:
            _, record = desk_progress.reopen(profile, path)
            if state := desk_progress.completion(profile, record):
                yield record, state
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            continue


def identity(record):
    return str(record["scan_id"]), record["session"], record["timestamp"]


def entries(profile):
    return {identity(record): (record, state) for record, state in history(profile)}


def source(state):
    if state.get("via") == "all_steps":
        return "All steps"
    return "Trade finished" if state.get("via") == "finish" else "Your report"


def result(state):
    return next((f["value"] for f in state.get("facts", ()) if f["field"] == "result"
                 and not f.get("step")), None)


def declare(profile, record, *, undo=None):
    if reports is None:
        raise ValueError("Report storage unavailable")
    return reports.report(profile, record=record, source="desk", reference=uuid4().hex,
                          at=datetime.now(timezone.utc).isoformat(),
                          statement="Correction in Trade history" if undo else "I completed the trade",
                          retract=[undo] if undo else [],
                          facts=[] if undo else [dict(field="completed", value=True)])


@dataclass
class Entry:
    key: tuple
    record: dict
    state: dict
    ledger: dict | None = None
    unlinked: dict | None = None

    @property
    def route(self):
        return (self.record.get("best_loop", {}).get("path_string")
                or (self.ledger or {}).get("Path") or "Route details unavailable")

    @property
    def label(self):
        if self.unlinked:
            return "Unlinked report   ·   " + clock(self.unlinked["at"])
        tag = source(self.state) if self.state.get("complete") else (
            "Progress" if self.state.get("steps") else
            "Report" if self.state else "Ledger" if self.ledger else "Quote")
        return f"Scan {self.key[0]}    {clock(self.key[2] or (self.ledger or {}).get('Timestamp'))}    {tag}"


def clock(stamp):
    if not stamp:
        return "Time unknown"
    return datetime.fromisoformat(stamp).astimezone().strftime("%m/%d %H:%M:%S")


def choices(profile):
    """Only actual, specifically identifiable focused plans can be selected for a report."""
    for path in (profile / "live" / "plans").glob("desk-*.result.json"):
        try:
            record = json.loads(path.read_bytes())
            original = scan_planner.path(profile, record["session"], record["scan_id"])
            if (path != original.with_suffix(".result.json") or record.get("plan", {}).get("mode") != "refresh"
                    or record.get("problem") or record.get("comparison_only") or record.get("modeled_only")
                    or not record.get("best_loop", {}).get("orders") or not desk_observer.attempt(profile, record)):
                continue
            yield Entry(identity(record), record, {})
        except (OSError, TypeError, ValueError, AttributeError, KeyError, IndexError):
            continue


def review(reader, profile, past):
    """On-demand projection only. Do not manufacture ledger rows for declarations."""
    warnings = []
    try:
        rows = trade_log.history(profile)
    except (OSError, ValueError, csv.Error):
        rows = []
        warnings.append("Trade ledger unavailable")
    by_key = {}
    for row in rows:
        k = trade_log.key(row)
        try:
            record = json.loads(row.get("Prediction") or "{}")
            if identity(record) != k:
                record = {}
        except (TypeError, KeyError, ValueError):
            record = {}
        by_key[k] = Entry(k, record, {}, row)
    pending = []
    try:
        for record, state in history(profile):
            k = identity(record)
            old = by_key.get(k)
            if old and "best_loop" not in record and old.record:
                record = old.record
            by_key[k] = Entry(k, record, state, old and old.ledger)
        if reports:
            pending = reports.unlinked(profile)
    except (ValueError, OSError, KeyError, TypeError):
        warnings.append("Reports unavailable")
    ordered = sorted(by_key.values(), key=lambda e: e.key[2] or (e.ledger or {}).get("Timestamp", ""), reverse=True)
    ordered.extend(Entry(("unlinked", r["id"]), {}, {}, unlinked=r) for r in pending)
    focused = sorted(choices(profile), key=lambda e: e.key[2], reverse=True) if past or pending else []
    if past:
        ordered += [e for e in focused if e.key not in by_key]
    return ordered, focused, "   ·   ".join(warnings)


def undo_mark(profile, record, step, state):
    """Undo precisely the mark that was displayed, including when a desk is open."""
    marks = desk_progress.Marks()
    marks.bind(profile, state["attempt_id"], record)
    if (marks.revision != state["revision"] or marks.identity["plan_id"] != state["plan_id"]
            or (marks.finish if step is None else marks.active.get(step)) is None
            or not marks.save(marks.target(step), datetime.now(timezone.utc))):
        raise ValueError("Progress changed. Refresh to check the latest marks.")
