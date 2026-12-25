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
