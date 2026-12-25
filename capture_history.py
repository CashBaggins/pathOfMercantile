"""Read-only source views over one session. No screenshots, prices or wallet writes.

Use ordered gold_states mappings (include session and trace) or the corresponding
decoded inventory lists. Do not combine live and archived copies. IDs identify
observations, never purchases, deposits, or trades.
"""
from datetime import datetime, timedelta
import json
from math import isfinite

from inventory_signals import History


def _traces(session, states):
    if not isinstance(session, str) or not session:
        raise ValueError("session required")
    for state in states:
        if "session" in state.keys() and state["session"] != session:
            raise ValueError("mixed sessions")
        if "focus" in state.keys() and state["focus"] == "unobserved":
            yield {"_break": "recorder unobserved"}
        trace = state["trace"] if "trace" in state.keys() else state
        if isinstance(trace, (str, bytes)):
            try:
                trace = json.loads(trace)
            except ValueError:
                trace = {"_break": "invalid trace"}
        yield trace if isinstance(trace, dict) else ({} if trace is None else {"_break": "invalid trace"})


def _utc(stamp):
    if not isinstance(stamp, str):
        raise ValueError
    when = datetime.fromisoformat(stamp)
    if when.utcoffset() != timedelta(0):
        raise ValueError
    return when.timestamp()


def points(session, states, stream="inventory_v1"):
    """Deduplicate a finite replay before yielding. Retain breaks and original rows."""
    if stream not in ("inventory_v1", "inventory_probe_v1"):
        raise ValueError("select one source")
    rows, unique, conflicts = [], {}, set()
    for trace in _traces(session, states):
        if trace.get("_break"):
            rows.append(dict(gap=trace["_break"]))
        events = trace.get(stream, ())
        if not isinstance(events, (list, tuple)):
            events = [None]
        for event in events:
            if not isinstance(event, dict):
                event = {"gap": "invalid event"}
            token = event.get("id")
            if isinstance(token, str):
                if token in unique:
                    if unique[token] != event:
                        conflicts.add(token)
                    continue
                unique[token] = event
            rows.append(event)
    history = History()
    for row in rows:
        token = row.get("id")
        if isinstance(token, str) and token in conflicts:
            row = dict(id=token, gap="conflicting source ID")
        try:
            if not row.get("gap"):
                _utc(row["utc"])
                if type(row["receipt"]) not in (int, float) or not isfinite(row["receipt"]):
                    raise ValueError
            result = history.push(stream, row)
        except (KeyError, ValueError, TypeError, OverflowError, AttributeError, IndexError):
            result = history.push(stream, dict(gap="invalid observation"))
        yield result


def _reference(row):
    return {k: row[k] for k in ("id", "utc", "receipt", "opening", "area", "seed",
                                 "context_gap", "context_bracket", "panel", "panel_at_receipt",
                                 "held", "warning", "shutdown", "after_last_tick", "source_hint",
                                 "generation", "loss_epoch") if k in row}


def _boundary(prev, row, broken):
    if broken:
        return broken
    if row.get("shutdown") or prev.get("shutdown"):
        return "shutdown"
    if row.get("warning") or prev.get("warning"):
        return "source warning"
    if prev.get("opening") != row.get("opening"):
        return "opening changed"
    if not row.get("area") or row.get("seed") is None:
        return row.get("context_gap") or "no context"
    if not prev.get("area") or prev.get("seed") is None:
        return "no prior context"
    if any(prev.get(k) != row.get(k) for k in
           ("area", "seed", "panel", "generation", "loss_epoch", "warning", "panel_at_receipt")):
        return "context changed"
    if int(row["id"].rsplit("/", 1)[1]) != int(prev["id"].rsplit("/", 1)[1]) + 1:
        return "sequence gap or coalescing"
    if _utc(row["utc"]) - _utc(prev["utc"]) > 1.5:
        return "time gap"
    if not all(0 <= point["receipt"] - _utc(point["utc"]) <= 1.5 for point in (prev, row)):
        return "receipt age"
    return None


def cell_runs(session, states, *, surface="tab", stream="inventory_v1"):
    """Yield distinct observed levels, including unknowns, in run-end order.

    'prior' means last delivered state of this slot in the same reader epoch.
    'boundary' flags a discontinuity. Even adjacent polls cannot prove a transfer.
    For bag points use points() to look up the original mask and candidates.
    """
    if surface not in ("tab", "bag") or (surface == "tab" and stream != "inventory_v1"):
        raise ValueError("unsupported source")
    active, epoch, last, broken = {}, None, None, None
    for result in points(session, states, stream):
        row = result["event"]
        cells = result["tab" if surface == "tab" else "cells"]
        if not cells:
            gap = result.get("gap") or result.get("tab_gap") or "other panel"
            # A different panel can still be bracketed by the two original
            # endpoints. A damaged window breaks the evidence chain itself.
            if (result.get("tab_gap") or gap in ("overrun", "result overflow", "source restarted", "recorder unobserved",
                    "duplicate or nonmonotonic", "conflicting source ID", "late or clock mismatch")
                    or str(gap).startswith("invalid")):
                yield from active.values()
                active.clear()
                last = None
            broken = gap
            continue
        boot = row["id"].rsplit("/", 1)[0]
        layout = row["tab_v1"]["layout"] if surface == "tab" else None
        if epoch != (boot, layout):
            yield from active.values()
            active.clear()
            epoch, last = (boot, layout), None
        boundary = _boundary(last, row, broken) if last else broken or "first in reader"
        ref = _reference(row)
        last, broken = ref, None
        unresolved = {c["item"] for c in result["cells"] if c["kind"] == "quantity"}
        art = {}
        if surface == "bag" and isinstance(row.get("art"), list):
            for stamp in row["art"]:
                if (isinstance(stamp, list) and len(stamp) == 2
                        and isinstance(stamp[0], int) and not isinstance(stamp[0], bool)
                        and isinstance(stamp[1], str)):
                    art[stamp[0]] = stamp[1]
        for cell in cells:
            slot = cell["slot"]
            old = active.get(slot)
            fact = {k: cell.get(k) for k in ("kind", "item", "count", "issue", "fixed", "mask")}
            if slot in art:
                fact["art"] = art[slot]
            fact["bag_hold"] = cell["item"] in unresolved if surface == "tab" else False
            same = old and old["fact"] == fact
            if same and not boundary and ref.get("held") == old["last"].get("held"):
                old["last"] = ref
                old["samples"] += 1
                continue
            prior = None
            if old:
                prior = dict(old["last"], **old["fact"])
                yield old
            active[slot] = dict(session=session, stream=stream, reader=stream+"/"+boot,
                                surface=surface, layout=layout, slot=slot, first=ref, last=ref,
                                samples=1, fact=fact, score=cell.get("score"), prior=prior,
                                boundary=boundary, evidence_only=True)
    yield from active.values()


def tab_steps(session, states):
    """Native metadata-compatible *level changes*. Alternative to the rolling ring.

    Previous is a same-item observation, including across distinct openings.
    Use boundary and prior to distinguish the previous endpoint from continuity.
    No implied zeros, no carry through an unidentified predecessor.
    """
    changes = []
    for run in cell_runs(session, states):
        c, p, first = run["fact"], run["prior"], run["first"]
        if c["kind"] not in ("stack", "quantity"):
            continue
        if p and all(p[k] == c[k] for k in ("kind", "item", "count", "issue")):
            continue
        before = None
        if p and p["item"] == c["item"]:
            before = [p["item"], p["count"], p["issue"]]
        reason = c["issue"]
        if first.get("shutdown"):
            reason = "late shutdown evidence"
        elif c["bag_hold"]:
            reason = "simultaneous uncertain bag stack"
        meta = dict(session=session, source="tab", paired=True, reader=run["reader"],
                    origin=run["slot"], layout=run["layout"], poll=first["id"],
                    item=c["item"], value=c["count"], previous=before,
                    reason=reason, bag_hold=c["bag_hold"], icon_score=run["score"], held=first.get("held"),
                    first=first, last=run["last"], prior=p, boundary=run["boundary"],
                    utc=first["utc"], receipt=first["receipt"], evidence_only=True)
        changes.append((_utc(first["utc"]), meta))
    return sorted(changes, key=lambda pair: pair[0])

def _close_legacy(active, stamp, reason):
    # Legacy v1 explicitly records the last real crop on an adjacent edge.
    # A tail with its own window already has a stronger source.
    if active["id"][1] is not None or active.get("gap"):
        return
    try:
        if stamp and _utc(stamp) >= _utc(active["last"]):
            active["last"] = stamp
            active["reason"] = reason
    except (ValueError, OverflowError):
        active["gap"] = "invalid gold edge"


def gold_runs(session, states):
    """Yield source endpoints, never a net or inferred time of payment.

    Read raw trace, including zero-duration rows. Legacy records only prove
    their own explicit timestamps. A missing tail is not the state stop time.
    """
    active = None
    for trace in _traces(session, states):
        sight = trace.get("gold_v1")
        if not isinstance(sight, dict) or sight.get("state") == "lost":
            if active:
                if isinstance(sight, dict):
                    _close_legacy(active, sight.get("last"), sight.get("reason"))
                elif trace.get("_break"):
                    active["reason"] = active["reason"] or trace["_break"]
                yield active
                active = None
            continue
        window = trace.get("gold_window_v1", {})
        try:
            if not isinstance(window, dict):
                raise ValueError
            first, at, n = sight["first"], sight["at"], sight["n"]
            value, state = sight["value"], sight["state"]
            if (not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 3 or _utc(first) > _utc(at)
                    or state not in ("confirmed", "seen", "unreadable")
                    or (state == "confirmed" and n != 3)
                    or (state == "unreadable" and value is not None)
                    or (state != "unreadable" and (not isinstance(value, int) or isinstance(value, bool) or value < 0))):
                raise ValueError
            last = window.get("last", at)
            if _utc(last) < _utc(at):
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError):
            if active:
                yield active
                active = None
            yield dict(session=session, gap="invalid gold observation", evidence_only=True)
            continue
        key = (session, window.get("run"), first)
        if active and active["id"] != key:
            if not window and sight.get("previous"):
                _close_legacy(active, sight["previous"], "next observation")
            yield active
            active = None
        if active is None:
            active = dict(session=session, id=key, first=first, value=value,
                          received=window.get("receipt"), evidence_only=True)
        elif (value != active["value"] or n < active["n"]
              or _utc(last) < _utc(active["last"]) or _utc(at) < _utc(active["at"])
              or (active["state"] == "confirmed" and state != "confirmed")):
            active["gap"] = "conflicting gold observation"
            active["value"] = None
            active["state"] = "unknown"
            continue
        if not active.get("gap"):
            active.update(state=state, n=n, at=at, last=last, receipt=window.get("receipt"),
                          reason=window.get("reason"), rejected=sight.get("print"))
    if active:
        yield active
