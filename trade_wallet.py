"""Starting-balance evidence shared by Log Trade and the passive journal.

Quantities come from paired receipts and sizing. An unchanged visit can
corroborate their age but neither a checkpoint nor an absent header gives
a quantity. Keep this decision separate from posting and fill recognition.
"""
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3

import inventory_value
from execution_evidence import utc

FRESHNESS = timedelta(minutes=15)


def retain(history, row):
    """Keep the latest Currency audit and every subsequent potential fence."""
    if row["Event"] == "Inventory":
        audit = json.loads(row.get("BalanceRead") or "null") or {}
        if not audit.get("source"):
            history.clear()
        history.append(row)
    elif row["Event"] == "Edit":
        history.append(row)


def starting_checks(path, scan):
    """One bounded read by visit start, including a visit spanning the lower edge."""
    if not path.is_file():
        return []
    upper = utc(scan)
    lower = (datetime.fromisoformat(upper) - FRESHNESS).isoformat()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        columns = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
        if not {"first_utc", "confirmed_utc", "bag", "coverage"} <= columns:
            return []
        return [
            dict(r)
            for r in db.execute(
                "SELECT * FROM currency_checks WHERE first_utc >= COALESCE("
                "(SELECT MAX(first_utc) FROM currency_checks WHERE first_utc < ?), ?) "
                "AND first_utc <= ? AND confirmed_utc BETWEEN ? AND ? ORDER BY first_utc",
                (lower, lower, upper, lower, upper),
            )
        ]


def _amounts(row, names):
    return {k: int(row.get(k) or 0) for k in names}


def _blocked(scope, names):
    return set().union(
        *(
            names.intersection(scope.get(k) or ())
            for k in (
                "held",
                "overlap",
                "deferred",
                "corrections",
                "blocked",
                "manual",
                "unresolved",
                "bag_aliases",
            )
        )
    )


def _visit(row, names):
    first, last = utc(row["first_utc"]), utc(row["confirmed_utc"])
    scope = json.loads(row["coverage"] or "null") or {}
    panel = scope.get("panel")
    if (
        not panel
        or first > last
        or row.get("observed_at", last) != last
        or (scope.get("views") or {}).get(panel, {}).get("at") != row["first_utc"]
    ):
        return
    excluded = _blocked(scope, names)
    covered = set()
    if panel == "currency" and isinstance(scope.get("paired_items"), list) and row.get("bag") is not None:
        covered = inventory_value.covered(names, scope) - excluded
    bag = inventory_value.counts(json.loads(row["bag"])) if covered else {}
    return first, last, covered, excluded, bag


def opening(history, checks, baseline, names, before, direct, scan, alert):
    """Return the oldest proven clock across the route and explain failures."""
    names = set(names)
    scan, alert = utc(scan), utc(alert)
    expected = _amounts(baseline, names)
    clocks, split, blocked = {}, {}, set()
    anchor = None
    for row in history:
        audit = json.loads(row.get("BalanceRead") or "null") or {}
        amounts = _amounts(row, names)
        blocked.update(k for k in names if amounts[k] != expected[k])
        if row["Event"] == "Edit":
            if not anchor:
                blocked.update(names)
            continue
        proof = inventory_value.receipt_evidence(audit, amounts)
        blocked.update(names.intersection(proof["blocked"]))
        source = audit.get("source")
        if source:
            # An unrelated tab carries balances. A partial can contradict an
            # existing split, but never certifies unseen names or a complete visit.
            if audit.get("unidentified") or (audit.get("warnings") and source != "currency_partial"):
                blocked.update(names)
            for k in names.intersection(proof["splits"]):
                if k in split and proof["splits"][k] != split[k]:
                    blocked.add(k)
            continue
        if not audit.get("at") or audit.get("warnings"):
            continue
        anchor = utc(audit["at"])
        if anchor > scan or (row.get("Timestamp") and anchor > utc(row["Timestamp"])):
            blocked.update(names)
        for k in names.intersection(proof["splits"]):
            if k in audit["stash"] and k in audit["bag"]:
                split[k] = proof["splits"][k]
                clocks[k] = anchor

    # The original same-panel link is direct evidence for explicitly saved
    # amounts. A sparse zero instead needs a paired opening measurement.
    if direct:
        direct = utc(direct)
        if direct > scan or (anchor and direct < anchor):
            blocked.update(names)
        for k in names.intersection(before):
            count = before[k]
            if isinstance(count, int) and not isinstance(count, bool) and count == expected[k]:
                clocks[k] = direct
            else:
                blocked.add(k)
    original = min(clocks.values()) if clocks.keys() == names and names else None
    if anchor:
        for row in checks:
            try:
                visit = _visit(row, names)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # An unusable visit cannot refresh any asset.
            if not visit:
                continue
            first, last, covered, excluded, bag = visit
            if not anchor <= first <= last <= scan:
                continue
            blocked.update(excluded)
            for k in covered.intersection(split):
                if bag.get(k, 0) > expected[k]:
                    blocked.add(k)
                elif bag.get(k, 0) == split[k][0]:
                    clocks[k] = max(clocks[k], last)
    missing = names - clocks.keys()
    checked = min(clocks.values()) if clocks and not missing and not blocked else None
    cutoff = datetime.fromisoformat(alert) - FRESHNESS
    if blocked:
        status = "conflict"
    elif not checked:
        status = "missing"
    elif datetime.fromisoformat(checked) < cutoff:
        status = "stale"
    else:
        status = "fresh"
    return dict(
        status=status,
        checked=checked,
        paired_at=anchor,
        clocks=clocks,
        missing=sorted(missing),
        conflicts=sorted(blocked),
        rechecked=bool(checked and original and checked > original),
        direct_fresh=bool(original and datetime.fromisoformat(original) >= cutoff and not blocked),
    )
