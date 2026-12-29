"""Comparable wallet observations only. These are not execution receipts.

A card, a report, a wallet movement and a gold charge each answer different
questions. Preserve the actual observation on either side of an interruption.
No amount here feeds the claim, settlement, reservation or earnings reducers.
"""
import json

import inventory_value
from execution_evidence import utc


def _point(event, names):
    row = event["facts"]["row"]
    audit = json.loads(row.get("BalanceRead") or "{}")
    at = utc(audit["at"])
    if at > event["at"]:
        raise ValueError("Wallet observation after write")
    # Do not insert a zero for a missing column. Accept an explicit zero
    # only from an audit which independently shows both locations.
    values = {k: int(row[k]) for k in names if row.get(k) not in (None, "")}
    for k in names - values.keys():
        if audit.get("stash", {}).get(k) == audit.get("bag", {}).get(k) == 0:
            values[k] = 0
    proof = inventory_value.receipt_evidence(audit, values)
    seen = {k: dict(bag=bag, stash=stash) for k, (bag, stash) in proof["splits"].items()
            if k in values and k in audit["bag"] and k in audit["stash"]}
    return dict(id=event["id"], at=at, written=event["at"], source=audit.get("source") or "currency",
                captured_at=audit.get("captured_at"), observed=seen,
                blocked=sorted(names.intersection(proof["blocked"])))


def observe(alert, rows, view):
    """Rows are unique and time-ordered. A new scan ends this comparison only."""
    names = {o[k] for o in alert["best_loop"]["orders"] for k in ("give", "take")}
    scan = utc(alert.get("scan_timestamp", alert["timestamp"]))
    wallets = [r for r in rows if r["source"] == "wealth_log"]
    anchors = [r for r in wallets if r["facts"].get("baseline_join")]
    if len(anchors) != 1:
        return
    anchor, = anchors
    base = anchor["facts"]["row"]
    number = str(alert["scan_id"])
    if (anchor["at"] != scan or anchor["facts"].get("sizing_matches") is not True
            or base["Event"] != "Scan" or str(base["ScanID"]) != number):
        return

    # Only use a linked posting interval as an execution clock. An unlinked
    # debit can fence an opening but cannot establish that an order was placed.
    orders = view.get("orders", [])
    post = min((o["charge_bounds"] for o in orders if o.get("charge_bounds")), default=None)
    start = utc(alert["timestamp"])
    fence = min((r["facts"].get("previous_utc") or scan for r in rows
                 if r["kind"] == "gold" and r["at"] >= scan and r["facts"].get("net")),
                default=post[0] if post else start)
    fence = min(fence, post[0] if post else start)
    end = (view.get("bounds") or {}).get("end")
    opening, visits, gaps = {}, [], []
    direct = True
    for event in wallets:
        if event is anchor:
            continue
        row = event["facts"]["row"]
        if row["Event"] == "Refresh":
            continue
        if row["Event"] != "Inventory" or (event["at"] >= scan and str(row["ScanID"]) != number):
            if event["at"] >= scan:
                break
            opening.clear()
            continue
        try:
            point = _point(event, names)
        except (KeyError, ValueError, TypeError, AttributeError):
            gaps.append(event["id"])
            direct = False
            if event["at"] <= fence:
                opening.clear()
            continue
        if end and point["at"] > end:
            break
        if event["at"] <= fence:
            if point["blocked"]:
                direct = False
            for k in point["blocked"]:
                opening.pop(k, None)
            for name, split in point["observed"].items():
                opening[name] = dict(id=point["id"], at=point["at"], **split)
            # A carried or edited number cannot refresh a previous observation.
            for k in list(opening):
                if row.get(k) not in (None, "") and int(row[k]) != opening[k]["bag"] + opening[k]["stash"]:
                    del opening[k]
        elif event["at"] >= scan and point["at"] > fence:
            if direct and not visits and not gaps:
                # Some historical exports only retained the first close.
                # Its direct, dated prior total is not a location split.
                audit = json.loads(row["BalanceRead"])
                if (audit.get("beforeAt") and not audit.get("source") and point["observed"]
                        and utc(audit["beforeAt"]) <= min(scan, fence)):
                    for k in names - opening.keys():
                        n = (audit.get("before") or {}).get(k)
                        if type(n) is int and n >= 0 and base.get(k) not in (None, "") and int(base[k]) == n:
                            opening[k] = dict(id=event["id"], at=utc(audit["beforeAt"]), prior_total=n)
            visits.append(point)

    if not visits and not opening:
        return
    for k, first in list(opening.items()):
        first["total"] = first["prior_total"] if "prior_total" in first else first["bag"] + first["stash"]
        if first["at"] <= scan and base.get(k) not in (None, "") and int(base[k]) != first["total"]:
            del opening[k]
    for point in visits:
        # Differences all use the original opening, never sum checkpoint deltas.
        point["account_change"] = {
            k: pair["bag"] + pair["stash"] - opening[k]["total"]
            for k, pair in sorted(point["observed"].items()) if k in opening
        }
    return dict(observations_only=True, sizing_id=anchor["id"], first_post_bounds=post,
                opening=opening, missing_opening=sorted(names - opening.keys()), visits=visits, gaps=gaps)

