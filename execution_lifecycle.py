"""Shadow interpretation of observed personal orders. Never writes trade history."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from execution_evidence import elapsed, utc
from execution_replay import (
    _orders,
    _pickups,
    _settlements,
    _credits,
    _terms,
    _boundaries,
    reconstruct,
    require,
    Incomplete,
)


def _timing(orders, alert, by_id):
    for i, order in enumerate(orders):
        start, stop = order["charge_bounds"]
        order["alert_to_post_s"] = [elapsed(alert, t) for t in (start, stop)]
        order["market_wait_s"] = order["approx_wait_seconds"]
        order["terminal_bounds"] = [max(start, order["last_open"] or start), order["first_terminal"]]
        # A long absence widens the interval. It never implies a fill on exit.
        order["collection_delay_s"] = None
        if order["first_terminal"] and order["pickups"]:
            pickup = order["pickups"][0]["at"]
            before = by_id[order["pickups"][0]["proof"][0]]["facts"]["stop"]
            order["first_pickup_bounds"] = [
                min(pickup, max(before, order["terminal_bounds"][0])),
                pickup,
            ]
            order["collection_delay_s"] = [
                max(0, elapsed(order["first_terminal"], before)),
                max(0, elapsed(order["terminal_bounds"][0], pickup)),
            ]
        if i and order["leg"] == orders[i - 1]["leg"]:
            prior = orders[i - 1]
            if prior["state"] == "cancelled":
                order["replaces"] = prior["order_id"]
                anchor = prior["first_terminal"]
                order["recovery_anchor"] = "cancellation_seen"
            elif prior.get("last_pickup") and prior.get("returned") == order["offered"]:
                anchor = prior["last_pickup"]
                order["recovery_anchor"] = "return_seen"
            else:
                continue
            order["recovery_to_post_s"] = [max(0, elapsed(anchor, t)) for t in (start, stop)]


def _direct_change(row):
    f = row["facts"]
    return (
        f["visibility"] == "visible"
        and f.get("crossed_areas") == []
        and f.get("previous_utc")
        and 0 < elapsed(utc(f["previous_utc"]), row["at"]) <= 5
    )


def _pending(report, rows, result):
    """Find a supported prefix, even before a paired closing wallet exists."""
    plan = report["forecast"]["best_loop"]["orders"]
    first = plan[0]
    cards = [r for r in rows if r["kind"] == "card" and r["source"] == "order_cards"]
    debits = []
    credits = []
    ignored = []
    start = result["alert_utc"]
    end = (datetime.fromisoformat(rows[-1]["at"]) + timedelta(microseconds=1)).isoformat(
        timespec="microseconds"
    )
    for r in rows:
        if r["kind"] != "gold" or not r["facts"].get("net"):
            continue
        f = r["facts"]
        if f.get("context") != "hideout" or not _direct_change(r) or utc(f["previous_utc"]) < start:
            ignored.append(r["id"])
            continue
        if f["net"] > 0:
            credits.append(r)
            continue
        nearby = [c for c in cards if -1 <= elapsed(r["at"], c["at"]) <= 3]
        if not debits:
            if elapsed(start, r["at"]) > 300:
                break
            if -f["net"] != first["fee"] or not any(
                _terms(c, first, first["requested"])
                and c["facts"].get("offered") in (None, first["offered"])
                for c in nearby
            ):
                ignored.append(r["id"])
                continue
        elif not any(
            leg["fee"] * (c["facts"].get("requested") or 0) == -f["net"] * leg["requested"]
            and _terms(c, leg, c["facts"].get("requested"))
            for c in nearby
            for leg in plan
        ):
            ignored.append(r["id"])
            continue
        debits.append(r)
    if ignored:
        result["excluded_gold_ids"] = ignored
    if not debits:
        return
    # Reserve the first charge for collision checks even when later evidence conflicts.
    result["first_debit_id"] = debits[0]["id"]
    try:
        orders = _orders(report, cards, debits, end, pending=True)
    except Incomplete:
        # A new charge with a missing transition must not erase an already
        # observed open order. Preserve the last independently supported prefix.
        for i in range(len(debits) - 1, 0, -1):
            try:
                stop = debits[i]["at"]
                result["orders"] = _orders(
                    report, [c for c in cards if c["at"] < stop], debits[:i], stop, pending=True
                )
                break
            except Incomplete:
                continue
        raise
    result["orders"] = orders
    result["status"] = "pending"
    result["confidence"] = "observed"
    last = orders[-1]
    if last["first_terminal"] is None:
        result["status"] = "partial" if last["partials"] else "listed"
    else:
        result["status"] = "cancelled" if last["state"] == "cancelled" else "awaiting_collection"
    currencies = {o[k] for o in orders for k in ("give", "take")}
    # Never bridge an unseen bag movement. Leave the prefix and order identity visible.
    _pickups(orders, rows, currencies)
    prefix = []
    for o in orders:
        if not o["first_terminal"] or not o["pickups"]:
            break
        # An incomplete pickup must not become a fabricated full spend.
        prefix.append(dict(o))
    if not prefix:
        return
    _settlements(prefix)
    matched = []
    for c in credits:
        if any(abs(elapsed(o["first_pickup"], c["at"])) <= 2 for o in prefix):
            matched.append(c)
        else:
            result.setdefault("excluded_gold_ids", []).append(c["id"])
    _credits(prefix, matched)
    orders[: len(prefix)] = prefix
    if len(prefix) < len(orders):
        return
    last = orders[-1]
    if last["leg"] == len(plan) and last["state"] == "completed":
        result["status"] = "awaiting_wallet"
        try:
            _corroborate_route(report, result, currencies)
        except Incomplete as exc:
            if str(exc) != "no paired closing inventory":
                raise
    elif last["state"] == "completed":
        result["status"] = "recovery" if last.get("returned") else "between_legs"


def _corroborate_route(report, result, currencies):
    """Check every individual exchange receipt when global continuity was lost.

    Only a limited observation of the route is returned. No claim about the
    whole wallet, intervening earnings, or unobserved activity is implied.
    """
    orders = result["orders"]
    bounds = _boundaries(report, currencies, isolated=orders)
    require(all(o["last_pickup"] <= bounds["end"] for o in orders), "pickup after first inventory")
    by_id = {r["id"]: r for r in report["evidence"]}
    net = Counter()
    for o in orders:
        require(all(b and b["complete"] for b in o["badges"].values()), "missing independent badges")
        require(o["charge_bounds"][0] <= o["first_terminal"], "terminal predates charge")
        for p in o["pickups"]:
            before, after, card = (by_id[r]["facts"] for r in p["proof"])
            require(
                before["session"] == after["session"] == card["session"],
                "collection crosses recorder sessions",
            )
        net[o["give"]] -= o["spent"]
        net[o["take"]] += o["received"]
    require(dict(net) == bounds["delta"], "exchange and wallet differ")
    for rid in result.get("excluded_gold_ids", []):
        r = by_id[rid]
        require(
            r["at"] > bounds["end"] or r["facts"].get("context") not in (None, "hideout", "unknown"),
            "unexplained local gold movement",
        )
    gross = sum(o["fee"] for o in orders)
    credits = sum(o["credit"] for o in orders)
    result.update(
        status="route_observed",
        confidence="interrupted",
        bounds=bounds,
        exchange_only=dict(net=dict(net), gross=gross, credits=credits, net_gold=gross - credits),
    )


def _summary(result, by_id):
    orders = result["orders"]
    if not orders:
        return
    _timing(orders, result["alert_utc"], by_id)
    result["first_debit_id"] = orders[0]["posting_proofs"][0]
    result["observed_charges"] = sum(o["fee"] for o in orders)
    result["observed_credits"] = sum(o.get("credit", 0) for o in orders)
    for o in orders:
        o.pop("_trail", None)
        terminal = o.pop("_cards", [])
        if terminal:
            o["first_display"] = {k: terminal[0]["facts"].get(k) for k in ("buy_badge", "sell_badge")}
        if o["partials"]:
            o["last_observed_fill"] = o["partials"][-1]


def _consistent_sessions(orders, facts):
    """The production feed uses gold recorder IDs. Archived media has its own clock."""
    for o in orders:
        debit, first_card = o["posting_proofs"][:2]
        if facts[debit]["segment"] != facts[first_card]["session"]:
            return False
        for p in o["pickups"]:
            before, after, card = (facts[k] for k in p["proof"])
            if not before["session"] == after["session"] == card["session"]:
                return False
        if o.get("credit_proof"):
            pickup = o["pickups"][0]["proof"][1]
            if facts[o["credit_proof"]]["segment"] != facts[pickup]["session"]:
                return False
    return True


def interpret(report, now):
    alert = report["forecast"]
    start = utc(alert["timestamp"])
    now = utc(now)
    readings = sorted((r for r in report["evidence"] if r["at"] <= now), key=lambda r: r["at"])
    rows = [r for r in readings if start <= r["at"]]
    result = dict(
        schema="execution-shadow/v1",
        attempt_id=report["attempt_id"],
        scan=alert["scan_id"],
        alert_utc=start,
        requires_review=True,
        status="awaiting_post",
        confidence="unconfirmed",
        orders=[],
        totals=None,
        issues=[],
    )
    report = dict(report, evidence=readings)
    strict = reconstruct(report)
    if strict["totals"]:
        result.update(
            orders=strict["orders"],
            bounds=strict["bounds"],
            totals=strict["totals"],
            status="reconciled",
            confidence="corroborated",
            incomplete_badges=strict["missing_or_incomplete_badges"],
        )
    else:
        if rows:
            try:
                _pending(report, rows, result)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
                result["status"] = "review"
                result["issues"].append(str(exc))
        if result["status"] == "awaiting_post":
            if any(r["kind"] == "decision" and r["facts"].get("decision") == "skip" for r in rows):
                result["status"] = "skipped"
            elif elapsed(start, now) > 300:
                result["status"] = "no_verified_post"
        if result["status"] not in ("awaiting_post", "skipped"):
            result["issues"].extend(strict["issues"])
    _summary(result, {r["id"]: r for r in readings})
    plan = Counter()
    for leg in alert["best_loop"]["orders"]:
        plan[leg["give"]] -= leg["offered"]
        plan[leg["take"]] += leg["requested"]
    result["prediction"] = dict(net=dict(plan), gold=sum(o["fee"] for o in alert["best_loop"]["orders"]))
    if result["orders"]:
        first = result["orders"][0]
        prior = any(
            r["kind"] == "card"
            and r["at"] < start
            and _terms(r, first, first["requested"])
            and r["facts"].get("offered") == first["offered"]
            for r in readings
        )
        cutoff = result.get("bounds", {}).get("end", now)
        expired = any(
            r["source"] == "exchange_spool"
            and r["facts"].get("reason") == "expired"
            and r["at"] <= cutoff
            for r in rows
        )
        gaps = Counter(
            r["facts"].get("reason", "unknown") for r in rows if r["kind"] == "gap" and r["at"] <= cutoff
        )
        result["partial_card_readings"] = gaps.pop("partial_card", 0)
        result["gap_reasons"] = dict(gaps)
        result["gap_count"] = sum(gaps.values())
        result["sessions"] = sorted(
            {
                r["facts"].get("session")
                for r in rows
                if r["kind"] == "card" and r["at"] <= cutoff and r["facts"].get("session")
            }
        )
        skipped = any(
            r["kind"] == "decision"
            and r["facts"].get("decision") == "skip"
            and r["at"] < first["charge_bounds"][0]
            for r in rows
        )
        conflicting_clock = any(
            o["first_terminal"] and o["first_terminal"] < o["charge_bounds"][0] for o in result["orders"]
        )
        inconsistent = report.get("recorder_sessions") and not _consistent_sessions(
            result["orders"], {r["id"]: r["facts"] for r in readings}
        )
        if prior or expired or skipped or conflicting_clock or inconsistent:
            result.update(status="review", confidence="uncertain", totals=None)
            result.pop("exchange_only", None)
            for condition, issue in (
                (prior, "matching card predates alert"),
                (expired, "capture coverage expired"),
                (skipped, "desk skipped this alert before the posting"),
                (conflicting_clock, "terminal card predates posting interval"),
                (inconsistent, "card and transaction recorder sessions disagree"),
            ):
                if condition:
                    result["issues"].append(issue)
    return result


def conflicts(summaries):
    """A single debit, card, credit or observed withdrawal cannot fund two attempts."""
    owners = defaultdict(set)
    for aid, s in summaries.items():
        if s.get("first_debit_id"):
            owners[s["first_debit_id"]].add(aid)
        for order in s["orders"]:
            for rid in order["posting_proofs"]:
                owners[rid].add(aid)
            if order.get("credit_proof"):
                owners[order["credit_proof"]].add(aid)
            for p in order["pickups"]:
                owners[p["proof"][-1]].add(aid)
                owners[tuple(p["proof"][:2])].add(aid)
    collisions = defaultdict(set)
    for group in owners.values():
        if len(group) > 1:
            for aid in group:
                collisions[aid].update(group - {aid})
    for aid, others in collisions.items():
        item = summaries[aid]
        item.update(
            status="review", confidence="conflict", totals=None, competing_attempts=sorted(others)
        )
        item.pop("exchange_only", None)
        if "shared execution evidence" not in item["issues"]:
            item["issues"].append("shared execution evidence")
    return collisions
