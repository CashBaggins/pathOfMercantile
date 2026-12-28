"""Report the extent of a gold series independently of session eligibility.

A confirmed balance is an endpoint. Silence before, between or after readings
is not a series of zeroes. A gap can hide turnover even when net is exact.
"""
from datetime import datetime
from math import isfinite


def interval(start, end, readings):
    """Use chronological (observation epoch, balance, signed change) rows."""
    first = last = opening = closing = None
    count = 0
    broken = False
    for at, value, delta in readings:
        if not count:
            first, opening = at, value
            broken = delta not in (None, 0)
        elif at < last or (at == last and value != closing) or delta != value - closing:
            broken = True
        last, closing = at, value
        count += 1
    if not count:
        return dict(status="unavailable", net=None, count=0)
    if first < start or last > end or (count > 1 and last == first):
        broken = True
    status = (
        "break"
        if broken
        else "single"
        if count == 1
        else "partial"
        if first > start or last < end
        else "bounded"
    )
    return dict(
        status=status,
        count=count,
        first=first,
        last=last,
        first_balance=opening,
        last_balance=closing,
        lead=max(0, first - start),
        tail=max(0, end - last),
        net=closing - opening if not broken and count > 1 else None,
    )


def from_events(start, end, rows):
    def events():
        for row in rows:
            at = datetime.fromisoformat(row["observed_utc"])
            if at.utcoffset() is None:
                raise ValueError("Missing UTC offset")
            yield at.timestamp(), row["balance"], row["net"]

    return interval(start, end, events())


def describe(start, end, rows, states, changes):
    result = from_events(start, end, rows)
    if not result["count"]:
        return result

    def edge(lo, hi):
        focus = away = obscured = 0
        for s in states:
            dt = max(0, min(s["b"], hi) - max(s["a"], lo))
            if s["focus"] == "foreground":
                focus += dt
                if s["wallet"] == "unreadable":
                    obscured += dt
            elif s["focus"] == "background":
                away += dt
        return dict(
            focus=focus,
            background=away,
            unreadable=obscured,
            unknown=max(0, hi - lo - focus - away),
        )

    result.update(
        before=edge(start, result["first"]),
        after=edge(result["last"], end),
        mixed=sum(bool(c["mixed"] or c["away"] or len(c["panels"]) > 1) for c in changes),
    )
    return result


def observation_edges(session, start, end, rows, readings):
    """Actual sighting times on the opening/closing ledger rows, if proven.

    A crop, a confirmed balance, and a recorder checkpoint are different
    events. Only an exact confirmation-time and value match can annotate a
    ledger endpoint. Never advance the ledger clock or bridge an outage.
    """
    from capture_history import gold_runs

    if not readings or not any("gold_v1" in (row.get("trace") or "") for row in rows):
        return None
    wanted = {
        (datetime.fromisoformat(row["observed_utc"]).timestamp(), row["balance"]): key
        for key, row in (("opening", readings[0]), ("closing", readings[-1]))
    }
    edges = {}
    ambiguous = set()
    for run in gold_runs(session, rows):
        if run.get("gap") or run.get("state") != "confirmed":
            continue
        first, at, last = (
            datetime.fromisoformat(run[k]).timestamp() for k in ("first", "at", "last")
        )
        key = wanted.get((at, run["value"]))
        if key is None or not start <= first <= at <= last <= end:
            continue
        receipt = run.get("receipt")
        if receipt is not None and (
            type(receipt) not in (float, int) or not isfinite(receipt) or receipt < last
        ):
            continue
        edge = dict(first=first, confirmed=at, last=last, receipt=receipt, run=run["id"][1])
        if key in edges and edges[key] != edge:
            ambiguous.add(key)
        edges[key] = edge
    for key in ambiguous:
        edges.pop(key, None)
    if len(readings) == 1 and "closing" in edges:
        edges["opening"] = edges["closing"]
    return edges or None


def tentative(session, start, end, rows):
    """Scoped review evidence only. Never add elapsed time or a ledger entry."""
    from capture_history import gold_runs

    # Keep barriers. Parsing only matching traces avoids decoding unrelated
    # inventory payloads on a long session. No joining by value or proximity.
    def source():
        for row in rows:
            if (row.get("session") == session and row.get("focus") == "foreground"
                    and row.get("wallet_state") == "visible"
                    and "gold_v1" in (row.get("trace") or "")):
                yield row
            else:
                yield {}

    points, excluded = {}, set()
    for run in gold_runs(session, source()):
        if not run.get("id"):
            continue
        _, owner, first = key = run["id"]
        if not isinstance(owner, str) or not owner:
            continue
        if run.get("gap") or run["state"] != "seen":
            excluded.add(key)
            continue
        times = [datetime.fromisoformat(run[k]).timestamp() for k in ("first", "at", "last")]
        receipt = run.get("receipt")
        if (type(receipt) not in (float, int)
                or not start <= times[0] <= times[1] <= times[2] <= receipt <= end):
            continue
        point = dict(run=owner, first=first, at=run["at"], last=run["last"],
                     receipt=receipt, value=run["value"], n=run["n"],
                     reason=run["reason"], evidence_only=True)
        if key in points and points[key] != point:
            excluded.add(key)
        points[key] = point
    return [point for key, point in points.items() if key not in excluded]


def _balance(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid gold balance")
    return value


def bridge(review, *, opening=None, closing=None, splits=()):
    """Make a detached display bridge from independently reviewed evidence.

    Edges extend only the visible interval. Interior splits *replace* one
    observed change with an ordered path of balances tied to its sequence.
    No candidate amount can be added on top of the net movement it explains.
    """
    window = review["gold_coverage"]
    if window["net"] is None:
        raise ValueError("A reconciled recorded interval is required")
    used = set()

    def evidence(point, lo, hi):
        key = point["id"]
        at = point["at"]
        if (
            not isinstance(key, str)
            or not key.strip()
            or key in used
            or point["session"] != review["id"]
            or not isfinite(at)
            or not lo <= at <= hi
            or not point["source"]
        ):
            raise ValueError("Duplicate, misplaced or unsupported gold evidence")
        used.add(key)
        return _balance(point["balance"])

    first, last = window["first"], window["last"]
    left, right = window["first_balance"], window["last_balance"]
    if opening is not None:
        left = evidence(opening, review["start"], first)
        if opening["at"] >= first:
            raise ValueError("Opening evidence must precede the first balance")
        first = opening["at"]
    if closing is not None:
        right = evidence(closing, last, review["end"])
        if closing["at"] <= last:
            raise ValueError("Closing evidence must follow the last balance")
        last = closing["at"]

    changes = {c["seq"]: c for c in review["changes"]}
    if (
        len(changes) != len(review["changes"])
        or sum(c["net"] for c in changes.values()) != window["net"]
    ):
        raise ValueError("Original gold changes do not reconcile")
    revised = {}
    for split in splits:
        seq = split["seq"]
        c = changes.get(seq)
        if not c or seq in revised or not split["steps"]:
            raise ValueError("Unmatched or duplicate wallet interval")
        prev, lo = c["balance"] - c["net"], c["a"]
        parts = []
        for step in split["steps"]:
            balance = evidence(step, lo, c["b"])
            if step["at"] <= lo or step["at"] <= window["first"] or balance == prev:
                raise ValueError("Non-increasing time or repeated balance")
            parts.append(dict(step, delta=balance - prev))
            prev, lo = balance, step["at"]
        if prev != c["balance"] or sum(p["delta"] for p in parts) != c["net"]:
            raise ValueError("Unbalanced replacement")
        revised[seq] = parts
    return dict(
        first=first,
        last=last,
        opening=opening,
        closing=closing,
        net=right - left,
        before=window["first_balance"] - left if opening else None,
        after=right - window["last_balance"] if closing else None,
        splits=revised,
    )
