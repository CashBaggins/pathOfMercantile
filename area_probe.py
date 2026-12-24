"""Session-local, read-only inventory_probe_v1 adapter for area projections.

The two producers have independent clocks and visibility runs. A frame
belongs to the capture span even if it was delivered after a close or sync.
No cursor candidates, ground cues, inferred zeroes or synthetic history.
"""
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from math import isfinite
from typing import NamedTuple


class ProbeRun(NamedTuple):
    opening: str
    segment: int


def _utc(event):
    stamp = datetime.fromisoformat(event["utc"])
    if stamp.utcoffset() is None:
        raise ValueError
    return stamp.timestamp()


def _counts(event):
    mask = event["mask"]
    if (
        not isinstance(mask, str)
        or len(mask) != 60
        or set(mask) - set("+qhicosug?.~-!")
        or not isinstance(event["items"], list)
    ):
        raise ValueError
    # Neither a named hold nor two stacks of the same currency can vote
    # for an exact quantity. Leave unrelated clean cells usable.
    required = {i for i, flag in enumerate(mask) if flag in "+qh"}
    for slot, *_ in event.get("candidates", ()):
        if (
            not isinstance(slot, int)
            or isinstance(slot, bool)
            or not 0 <= slot < 60
            or mask[slot] != "!"
        ):
            raise ValueError
    values = {}
    for slot, item, n, score in event["items"]:
        if (
            not isinstance(slot, int)
            or isinstance(slot, bool)
            or slot not in required
            or not isinstance(item, str)
            or not item
            or type(score) not in (float, int)
            or not 0 < score <= 1.00001
        ):
            raise ValueError
        required.remove(slot)
        if mask[slot] == "+" and (not isinstance(n, int) or isinstance(n, bool) or n <= 0):
            raise ValueError
        values[item] = n if mask[slot] == "+" and item not in values else None
    if required:
        raise ValueError
    return values


def _source(event, at, delivered, starts, states):
    receipt = event["receipt"]
    j = bisect_right(starts, at) - 1
    # The producer clears log hints after 1.5 seconds. A delayed result
    # cannot borrow the receiving tick's panel, scene or instance.
    if (
        type(receipt) not in (int, float)
        or not 0 <= receipt - at <= 1.5
        or not 0 <= j <= delivered
        or at >= states[j]["b"]
        or event["visibility"] not in ("visible", "unreadable")
        or event["panel"] is not None
        or event.get("held")
        or event.get("warning")
        or not event["area"]
        or not event["seed"]
        or states[j].get("panel")
    ):
        raise ValueError
    for k in range(j, delivered + 1):
        s = states[k]
        if (
            s["focus"] != "foreground"
            or s.get("login")
            or s.get("unreliable")
            or s["code"] != event["area"]
            or s.get("seed") != event["seed"]
            or (k > j and (s.get("entry") or s["a"] != states[k - 1]["b"]))
        ):
            raise ValueError
    return starts[j]


def index(states):
    """Return (capture UTC, run, count) tuples keyed by original span and item."""
    events = [(i, row) for i, s in enumerate(states) for row in s.get("inventory_probe_v1", ())]
    if not events:
        return {}
    starts = [s["a"] for s in states]
    ids, frames, gaps = {}, {}, set()
    invalid = set()
    uncertain_batches = set()
    for i, row in events:
        at = starts[i]
        try:
            if not isinstance(row, dict):
                raise ValueError
            if row.get("gap"):
                # Overrun notices may lack UTC. Fence at receipt and break
                # outstanding runs, including results waiting in that batch.
                if "utc" in row:
                    gaps.add(_utc(row))
                else:
                    uncertain_batches.add(i)
                    when = row.get("receipt")
                    if type(when) in (int, float) and isfinite(when):
                        gaps.add(when)
                    gaps.add(starts[max(0, i - 1)])
                    gaps.add(at)
                continue
            at = _utc(row)
            identity, opening = row["id"], row["opening"]
            if (
                not isinstance(identity, str)
                or not identity
                or not isinstance(opening, str)
                or not opening
            ):
                raise ValueError
            if identity in ids:
                if ids[identity] != row:
                    invalid.update((identity, frames.get(at, (None,))[0]))
                    gaps.add(at)
                continue
            ids[identity] = row
            source = _source(row, at, i, starts, states)
            values = _counts(row)
            if at in frames:
                if frames[at][1:4] != (source, opening, values):
                    invalid.update((identity, frames[at][0]))
                    gaps.add(at)
                continue
            frames[at] = identity, source, opening, values, i
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            gaps.add(at)
    output = defaultdict(list)
    cuts = sorted(gaps)
    for ordinal, (at, (identity, source, opening, values, delivery)) in enumerate(
        sorted(frames.items())
    ):
        if identity in invalid or at in gaps:
            continue
        # A receipt-only overrun cannot order the lost frames within this batch.
        run = ProbeRun(
            opening, -ordinal - 1 if delivery in uncertain_batches else bisect_right(cuts, at)
        )
        for name, count in values.items():
            output[source, name].append((at, run, count))
    return output


def compatible(points, before=0):
    """All positive clues constrain the path, even those discarded as repeat votes."""
    last = None
    for at, qty in sorted(points, key=lambda pair: pair[0]):
        if qty is None or qty < before or (at == last and qty != before):
            return False
        last, before = at, qty
    return True


def bracket(probes, window, item, start, end, before, delta, points, runs):
    """Check probe counterevidence even on the older fast inference paths."""
    if not any((s["a"], item) in probes for s in window):
        return True
    field = False
    samples = []
    for s in window:
        if s["kind"] not in {"town", "hideout"}:
            field = True
        key = s["a"], item
        observations = [(at, qty) for at, _, qty in runs.get(key, ())]
        if key in points:
            qty, at = points[key]
            observations.append((at, qty))
        if item in s.get("bag_items", {}):
            observations.append((s["a"], s["bag_items"][item]))
        for at, qty in observations:
            if not start < at <= end:
                continue
            if qty is None or qty > before + (delta if field else 0):
                return False
            samples.append((at, qty))
    return compatible(samples, before)
