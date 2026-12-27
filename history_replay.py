"""Offline replay primitives. No recorder, desktop or production ledger writes."""
from bisect import bisect_right
from collections import Counter
from dataclasses import asdict
import math


def coverage(start, end, intervals):
    """Seconds in the clipped union. Pass pause-split intervals, never file spans."""
    tail, total = start, 0.0
    for left, right in sorted(intervals):
        if not all(math.isfinite(t) for t in (left, right)) or left > right:
            raise ValueError("Invalid media interval")
        total += max(0, min(right, end) - max(left, tail))
        tail = max(tail, right)
    return total


def segments(start, duration, pauses):
    """Map a probed media duration to wall windows and corresponding PTS origins."""
    if not math.isfinite(start) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid media clock")
    wall, offset = start, 0
    result = []
    for left, right in pauses:
        # Recorder stop can precede the final pause marker by a few frames.
        if math.isfinite(left) and left >= wall + (duration - offset):
            break
        if (right is None or not math.isfinite(left) or not math.isfinite(right)
                or not wall <= left < right or offset + (left - wall) > duration):
            raise ValueError("Invalid pause")
        if left > wall:
            result.append((wall, left, offset))
        offset += left - wall
        wall = right
    if offset < duration:
        result.append((wall, wall + (duration - offset), offset))
    return result


def frame_time(windows, pts):
    for start, end, origin in windows:
        if 0 <= pts - origin < end - start:
            return start + (pts - origin)
    return None


def benchmark(predictions, references, tolerance):
    """One independently keyed observation per trial. None means abstention.

    References must include explicit negatives. Missing reference keys are
    unscored. Keep one detection per key, with duplicates counted separately.
    """
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("Invalid tolerance")
    counts = Counter()
    seen = set()
    errors = []
    for key, value in predictions:
        if key not in references:
            counts["unscored"] += 1
            continue
        if value is None:
            continue
        if not math.isfinite(value):
            raise ValueError("Nonfinite prediction")
        if key in seen:
            counts["duplicates"] += 1
            continue
        seen.add(key)
        target = references[key]
        if target is None:
            counts["false_positive"] += 1
        else:
            errors.append(abs(target - value))
            counts["incorrect" if errors[-1] > tolerance else "correct"] += 1
    for key, value in references.items():
        if key not in seen:
            counts["negative" if value is None else "missed"] += 1
    return {k: counts[k] for k in (
        "correct", "incorrect", "missed", "false_positive", "negative", "duplicates", "unscored"
    )} | {"trials": len(references), "max_error": max(errors, default=None)}


def play_samples(states, signals, hold=5):
    """Split historical states only inside actual evidence windows.

    A sparse frame never fills a recording pause or the remainder of a visit.
    A native signal always wins. Entry/login flags apply only to the first slice.
    """
    times = sorted(signals)
    visit = -math.inf
    for s in states:
        a, b = s["a"], s["b"]
        if s.get("entry") or s.get("login") or s["focus"] != "foreground":
            visit = a
        if s.get("play") or s["focus"] != "foreground" or b <= a:
            yield s
            continue
        i = bisect_right(times, a)
        bounds = [a, b]
        for t in times[max(i-1, 0):bisect_right(times, b)]:
            bounds.extend((max(a, t), min(b, max(a, t + hold))))
        bounds = sorted(set(bounds))
        for lo, hi in zip(bounds, bounds[1:]):
            j = bisect_right(times, lo) - 1
            if j >= 0 and lo - times[j] < hold:
                signal, area = signals[times[j]]
                if area != s["code"] or times[j] < visit:
                    signal = None
            else:
                signal = None
            part = dict(s, a=lo, b=hi, play=signal)
            if lo != a:
                part.update(entry=False, login=False)
            yield part


def replay_pace(db, review, source, levels, points=(), signals=None, *, original=False):
    """Run the shared clock, giving complete thresholds priority over samples."""
    import grind
    import monitor_data as md
    from historical_analysis import RECEIPTS

    a, b = review["start"], review["end"]
    states = list(md.play_states(source, review["states"], b))
    complete = [r for r in md.xp_blocks(db, levels, b) if a <= r[0] < r[1] <= b]
    native = md.bar_points(source, md.Board(), [])
    # Do not mix channels on a single level trace. Adjacent differences across
    # two HUD calibrations can turn a stationary character into apparent XP.
    chosen = native or sorted(set(points))
    if any(not a <= t <= b or not 0 <= pct <= 100 for t, pct in chosen):
        raise ValueError("Invalid progress")
    if len(dict(chosen)) != len(chosen):
        raise ValueError("Conflicting progress")
    partial = md.outside_levels(list(md.bar_blocks(states, levels, chosen)), complete)
    receipts = Counter()
    cash = review.get("economy", {}).get("cash") or review["history"]["cash"]
    if cash:
        for row in cash["lines"]:
            if row["category"] in RECEIPTS:
                receipts[row["seq"]] += row["amount"]
    # Keep every timing boundary but remove refunds and reversed proceeds.
    changes = (review["changes"] if original else
               [dict(c, net=receipts[c["seq"]]) for c in review["changes"]])
    reads = review["readings"]
    pace = grind.measure(
        list(play_samples(states, signals)) if signals else states,
        changes, complete, partial, reads[-1][0] if reads else None,
        first_gold=reads[0][0] if reads else None, status="stopped",
    )
    # A telemetry outage disqualifies focused time, not two character
    # milestones. Replace the enclosed samples only in the elapsed view.
    elapsed = [(t, u, md.XP[k] - md.XP[n]) for (t, n), (u, k) in zip(levels, levels[1:])
               if a <= t < u <= b and k == n + 1 and 1 <= n < 100]
    elapsed_parts = md.outside_levels(partial, elapsed)
    result = asdict(pace)
    result["elapsed_blocks"] = elapsed
    result["progress"] = (sum(x[2] for x in elapsed + elapsed_parts)
                          if elapsed or elapsed_parts else None)
    result["progress_seconds"] = sum(x[1]-x[0] for x in elapsed + elapsed_parts)
    for k in ("session", "grind"):
        rate = getattr(pace, k)
        result[k].update(gph=rate.gph, xph=rate.xph)
    result.update(
        thresholds=complete, partial=partial, native=len(native),
        frames=0 if native else len(chosen),
        milestones=[(t, n) for t, n in levels if a <= t < b],
    )
    return result


def settle(moves, groups):
    """Partition confirmed quantity movements. Never add bag or order receipts.

    A turnover pair (found and used, or committed and returned) has no net
    effect. Every credited group needs a net wallet witness or an explicitly
    evidenced zero-net round trip. Unknown prices stay unknown.
    """
    seen = set()
    turnover_seen = set()
    result = []
    for group in groups:
        ids = group["rows"]
        if (not group["source"] or not group["evidence"]
                or group["confidence"] not in {"direct", "corroborated", "estimated"}
                or not ids or len(set(ids)) != len(ids) or seen.intersection(ids)
                or any(type(i) is not int or not 0 <= i < len(moves) for i in ids)):
            raise ValueError("Missing or duplicated settlement witness")
        seen.update(ids)
        actual = Counter()
        for i in ids:
            actual[moves[i]["item"]] += moves[i]["delta"]
        if actual != Counter(group["net"]):
            raise ValueError("Settlement differs from measured units")
        values = [moves[i].get("div") for i in ids]
        net = sum(values) if None not in values else None
        turns = group.get("turnover", [])
        for t in turns:
            # A receipt may show multiple items. The same item on that receipt
            # must be consolidated before grossing up either side of the ledger.
            witness = (t["proof"], t["item"])
            if (not all(witness) or witness in turnover_seen
                    or t["kind"] not in {"principal", "consumed"}
                    or type(t["units"]) is not int or t["units"] <= 0
                    or t["div"] is not None and (not math.isfinite(t["div"]) or t["div"] < 0)):
                raise ValueError("Invalid or duplicated turnover")
            turnover_seen.add(witness)
        extra = [t["div"] for t in turns if t["kind"] == "consumed"]
        gross = spent = None
        if net is not None and None not in extra:
            gross = sum(max(0, v) for v in values) + sum(extra)
            spent = sum(max(0, -v) for v in values) + sum(extra)
        result.append(dict(group, div=net, positive=gross, spent=spent))
    return result, sorted(set(range(len(moves))) - seen)
