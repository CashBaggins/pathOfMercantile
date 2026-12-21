"""Optional, local-only historical evidence. Never edits the live ledger."""
from collections import Counter
import hashlib
import json
import math

from history_replay import settle


def digest(data):
    return hashlib.sha256(json.dumps(
        data, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def identity(review):
    # Include raw states, currency units/marks and the prior interpretation.
    # Fresh recordings or new reviews can invalidate old assignments.
    return digest({k: review[k] for k in (
        "id", "start", "end", "states", "readings", "changes", "earnings",
        "between_sessions", "currency", "history", "locations",
    )})


def packet(review, annotations, flows, report):
    if not review["ended"] or not review["eligibility"]["included"]:
        raise ValueError("Historical corrections require a closed, eligible session")
    data = dict(version=1, session=review["id"], original=identity(review),
                annotations=annotations, flows=flows, report=report)
    return dict(data, checksum=digest(data))


def activity_window(start, end, states, grind_spans, value, exceptional=0, turnaround=None):
    """A duration comparison for one bounded activity, never a league estimate."""
    if not start < end or turnaround is not None and turnaround < end:
        raise ValueError("Invalid activity window")
    focus = sum(max(0, min(end, s["b"]) - max(start, s["a"]))
                for s in states if s["focus"] == "foreground")
    covered = sum(max(0, min(end, s["b"]) - max(start, s["a"]))
                  for s in states if s["focus"] in ("foreground", "background"))
    if not math.isclose(covered, end-start, abs_tol=.001):
        focus = None
    stop = turnaround or end
    grinding = sum(max(0, min(stop, s.end) - max(start, s.start))
                   for s in grind_spans if s.grinding) if grind_spans is not None else None
    return dict(start=start, end=end, elapsed=end-start, focus=focus, grinding=grinding,
                turnaround=stop-start if turnaround is not None else None, value=value,
                ordinary=None if value is None else value-exceptional)


def exchange(cash):
    totals = cash["totals"]
    charges = -sum(totals.get(k, 0) for k in ("Loop fees", "Other exchange fees"))
    refund = totals.get("Exchange returns", 0)
    return dict(charged=charges, refunded=refund, net=charges-refund)


def apply(envelope, original, project):
    data = dict(envelope)
    checksum = data.pop("checksum")
    if (not original["ended"] or not original["eligibility"]["included"]
            or data["version"] != 1 or data["session"] != original["id"]
            or checksum != digest(data) or data["original"] != identity(original)):
        raise ValueError("Changed historical inputs")
    report = data["report"]
    if (not isinstance(report, dict) or not report["sources"] or not report["method"]
            or not all(isinstance(report[k], list) for k in (
                "sources", "who", "timeline", "story", "events", "breakdown"
            ))):
        raise ValueError("Unsupported evidence")
    pace = report["pace"]
    seconds = original["end"] - original["start"]
    if (not 0 <= report["media"] <= seconds + .001
            or not 0 <= pace["grind"]["seconds"] <= seconds + .001
            or not math.isclose(pace["session"]["seconds"], seconds, abs_tol=.001)
            or not 0 <= pace["progress_seconds"] <= seconds + .001):
        raise ValueError("Inconsistent replay clocks")
    values = [r.get("div") for r in original["earnings"]]
    if report["div"] is not None and (not values or None in values or not math.isclose(
            report["div"], sum(values), abs_tol=1e-8)):
        raise ValueError("Inconsistent wallet valuation")
    result = project(data["annotations"])
    before, after = original["history"]["cash"], result["cash"]
    if (not before or not after or before["net"] != after["net"]
            or after["receipts"] != pace["session"]["gold"]):
        raise ValueError("Unbalanced historical statement")
    groups, unassigned = settle(original["earnings"], data["flows"])
    return dict(original, history=result, enrichment=dict(
        report, groups=groups, unassigned=unassigned,
        original=original["history"], exchange=exchange(after),
    ))


def verified_trade(orders, movements, totals):
    """Check order-level quantities and fees against independently observed cash."""
    units = Counter()
    charged, refunded, ids = 0, 0, set()
    for o in orders:
        if (not o["order_id"] or o["order_id"] in ids or o["give"] == o["take"]
                or any(type(o[k]) is not int or o[k] < 0 for k in
                       ("offered", "received", "spent", "returned", "fee", "credit"))
                or o["offered"] != o["spent"] + o["returned"]):
            raise ValueError("Unresolved order")
        ids.add(o["order_id"])
        units[o["give"]] -= o["spent"]
        units[o["take"]] += o["received"]
        charged += o["fee"]
        refunded += o["credit"]
    if (not ids or Counter(units) != Counter(totals["net"])
            or Counter(-o["fee"] for o in orders if o["fee"]) +
            Counter(o["credit"] for o in orders if o["credit"]) != Counter(movements)
            or (charged, refunded, charged-refunded) !=
            (totals["gross"], totals["credits"], totals["net_gold"])):
        raise ValueError("Exchange does not reconcile")
    return dict(units)
