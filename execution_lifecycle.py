"""Shadow interpretation of observed personal orders. Never writes trade history."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from execution_evidence import elapsed, posting_cards, utc
import execution_routes as routes
import execution_support
import execution_collection
import execution_checkpoints
import execution_receipts
import execution_window
import execution_outcome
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
            before = by_id[order["pickups"][0]["proof"][0]]["facts"]["start"]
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
    near = posting_cards(cards)
    debits = []
    credits = []
    ignored = []
    start = result["alert_utc"]
    closed = routes.stop_at(report["forecast"], rows)
    end = (datetime.fromisoformat(rows[-1]["at"]) + timedelta(microseconds=1)).isoformat(
        timespec="microseconds"
    )
    seen_terms = set()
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
        if closed and r["at"] >= closed:
            if debits and any(
                tuple(c["facts"].get(k) for k in routes.FIELDS) in seen_terms
                and _terms(c, p, c["facts"].get("requested"))
                and p["fee"] * (c["facts"].get("requested") or 0) == -f["net"] * p["requested"]
                for c in near(r["at"])
                for p in plan
            ):
                # Never let a fresh identical order after a pass impersonate
                # an outstanding one. Retain the supported prefix for review.
                end = r["at"]
                cards = [c for c in cards if c["at"] < end]
                rows = [e for e in rows if e["at"] < end]
                result.setdefault("unlinked_debits", []).append(
                    dict(proof=r["id"], reason="post after pass")
                )
                break
            ignored.append(r["id"])
            continue
        nearby = near(r["at"])
        if not debits:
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
        reason = None if debits else routes.association(report, r)
        if reason:
            result.setdefault("unlinked_debits", []).append(dict(proof=r["id"], reason=reason))
            ignored.append(r["id"])
            continue
        debits.append(r)
        seen_terms.update(tuple(c["facts"].get(k) for k in routes.FIELDS) for c in nearby)
    if ignored:
        result["excluded_gold_ids"] = ignored
    if not debits:
        return
    # Reserve the first charge for collision checks even when later evidence conflicts.
    result["first_debit_id"] = debits[0]["id"]
    try:
        orders = _orders(report, cards, debits, end, pending=True)
    except Incomplete as failure:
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
        if not result["orders"]:
            # One later conflicting display must not erase the first
            # independently supported order. Never choose between peers
            # shown at the same instant. Bound fallback work on noisy input.
            cuts = sorted({c["at"] for c in cards if c["at"] > debits[0]["at"]})
            for cut in list(dict.fromkeys([*cuts[-12:][::-1], *cuts[:1]])):
                try:
                    result["orders"] = _orders(
                        report, [c for c in cards if c["at"] < cut], debits[:1], cut, pending=True
                    )
                    stop = cut
                    break
                except Incomplete:
                    continue
        if not result["orders"]:
            raise
        result.setdefault("unlinked_debits", []).append(
            dict(proof=debits[-1]["id"], reason=str(failure))
        )
        orders = result["orders"]
        rows = [r for r in rows if r["at"] < stop]
        credits = [r for r in credits if r["at"] < stop]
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
    try:
        _pickups(orders, rows, currencies, gaps=result.setdefault("bag_gaps", []))
    finally:
        for i in range(1, len(orders)):
            reason = routes.association(report, debits[i], orders[i - 1], orders[i])
            if reason:
                result.setdefault("unlinked_debits", []).append(
                    dict(proof=debits[i]["id"], reason=reason, at=debits[i]["at"],
                         amount=-debits[i]["facts"]["net"])
                )
                del orders[i:]
                break
    prefix = []
    for o in orders:
        if not o["first_terminal"] or not o["pickups"]:
            break
        # An incomplete pickup must not become a fabricated full spend.
        counts = routes.sum_pickups(o["pickups"])
        if any(
            (c["facts"].get(k) or 0) > counts[role]
            for c in o["_cards"]
            for k, role in (("buy_badge", "received"), ("sell_badge", "returned"))
        ):
            break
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
    orders[: len(prefix)] = prefix
    # Keep separately proven withdrawals even if fee attribution fails.
    _credits(prefix, matched)
    require(not result["bag_gaps"], "bag change across an observation gap")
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
        trail = o.pop("_trail", None)
        if trail:
            o["terminal_witnesses"] = [r["id"] for r in trail]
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
    readings = sorted(
        (
            r
            for r in report["evidence"]
            if r["at"] <= now and (r["kind"] != "inventory_point" or r["facts"]["available"] <= now)
        ),
        key=lambda r: r["at"],
    )
    unique = {}
    duplicates = set()
    for reading in readings:
        rid = reading["id"]
        if unique.setdefault(rid, reading) != reading:
            duplicates.add(rid)
    readings = [r for rid, r in unique.items() if rid not in duplicates]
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
    linked = None
    if not strict["totals"] and not duplicates and any(r["kind"] == "inventory" for r in rows):
        try:
            linked = execution_receipts.recover(report, rows)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
            # Incomplete serial evidence must never erase the regular prefix,
            # individual pickups, cancellations or independent support checks.
            pass
    if linked:
        result.update(linked)
    elif strict["totals"]:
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
        if result.get("unlinked_debits"):
            result["status"] = "review"
            result["issues"].extend(d["reason"] for d in result["unlinked_debits"])
            result.pop("exchange_only", None)
        if result["status"] != "awaiting_post":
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
    if duplicates or "execution_schedule" in alert:
        result.update(status="review", confidence="conflict", totals=None)
        result.pop("exchange_only", None)
        result["issues"].append(
            "conflicting evidence id" if duplicates else "unsupported posting schedule"
        )
    routes.attach(result, report, rows)
    if not result["totals"] and not result.get("exchange_only") and not result.get("interim_wallet"):
        if result.get("unassigned_cards"):
            result["issues"].extend(strict["issues"])
        currencies = {p[k] for p in alert["best_loop"]["orders"] for k in ("give", "take")}
        try:
            # Keep independently observed movements visible for audit. No
            # postings, fee allocation or profit follow from wallet agreement.
            bounds = _boundaries(report, currencies)
            if result.get("unassigned_cards"):
                result["unassigned_wallet"] = bounds
            support = execution_support.assess(report, result, bounds, _direct_change)
            if support:
                result["support"] = support
                if support["conversions"] == "supported_conversions":
                    result.update(status="review", confidence="conversions supported")
                    # The paired observation closes this evidence window, not
                    # an outstanding order or explicit user selection.
                    if not result["route"]["outstanding"] and not result["route"]["selection"]:
                        result["route"].update(watch=False, evidence_end=bounds["end"])
                    result["issues"].append(
                        "personal cards and wallet agree, economic receipt incomplete"
                    )
                elif support["conversions"] == "consistent_unconfirmed":
                    result.update(status="review", confidence="consistent only")
        except Incomplete:
            pass  # No usable paired boundary.
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            result["issues"].append(f"incomplete supporting evidence: {exc}")
    if (
        result["status"] in ("review", "awaiting_collection", "awaiting_wallet")
        and result["confidence"] not in ("conflict", "uncertain")
        and not result.get("interim_wallet")
    ):
        try:
            result["review_window"] = execution_window.review(report, result, _direct_change)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
            # A balance check while collecting can legitimately differ from
            # the close. Keep the account snapshots outside all receipts.
            if result["orders"] and not duplicates and any(r["kind"] == "inventory" for r in rows):
                try:
                    result["review_fragments"] = execution_window.review(
                        report, result, _direct_change, fragments=True
                    )
                except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
                    pass  # No alternative attribution. Retain the strict prefix.
        if (
            result.get("unassigned_cards")
            and not duplicates
            and not result.get("support")
            and not result.get("review_window")
            and not result.get("review_fragments")
            and not result.get("totals")
            and not result.get("exchange_only")
        ):
            try:
                result["observed_sequence"] = execution_window.review(
                    report, result, _direct_change, display_only=True
                )
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
                pass  # Retain earlier independent observations.
    try:
        execution_collection.attach(result, report, rows)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError) as exc:
        result["issues"].append(f"incomplete collection evidence: {exc}")
    window = result.get("review_window") or result.get("observed_sequence")
    if window and window.get("progress"):
        try:
            window["route_check"] = execution_outcome.compare(report, result, window)
            routes.partition_sightings(result, alert, rows, window["wallet"]["end"])
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
            pass  # Preserve the independent review and any strict receipts.
    # This is read-only account context. It must not relax the first-close
    # rule in settlement or compete for any financial claim.
    if not duplicates and (result["orders"] or result["route"].get("selection")
                           or report.get("player_activity")):
        try:
            trail = execution_checkpoints.observe(alert, readings, result)
            if trail:
                result["account_observations"] = trail
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
            result["account_observations_unavailable"] = True
    result["issues"] = list(dict.fromkeys(result["issues"]))
    return result


def review_evidence(view):
    """Read-only proposals in descending order of evidence strength."""
    return view.get("review_window") or view.get("review_fragments") or view.get("observed_sequence")


def dispute(item, issue, *, pending=False):
    """Defer financial attribution on missing evidence. Only a conflict revokes pickups."""
    if pending and item["confidence"] == "conflict":
        return
    if item.get("order_receipts") is not None:
        item["order_receipts"]["withheld"] = pending
    confidence = "pending" if pending else "conflict"
    if pending and item["confidence"] == "uncertain":
        confidence = "uncertain"
    item.update(status="review", confidence=confidence, totals=None)
    item.pop("exchange_only", None)
    if window := review_evidence(item):
        window["pending" if pending else "disputed"] = True
        window.pop("route_check", None)
    if not pending and (evidence := item.get("competition")):
        evidence.update(disputed=True, posts=[])
    if not pending and (collection := item.get("collection")):
        collection.update(disputed=True, withdrawals=[], complete=False)
        for order in collection["orders"]:
            order.update(quantities={}, progress="disputed")
    if support := item.get("support"):
        support["conversions"] = "pending" if pending else "disputed"
        support.pop("residual_consistent", None)
        support.update(verified_net_gold=None, fee_receipt=None)
        if issue not in support["issues"]:
            support["issues"].append(issue)
    if route := item.get("route"):
        if route["disposition"] == "completed":
            route.update(
                disposition=route.get("explicit_close")
                or ("selected" if route["selection"] else "offered"),
                open=not route.get("explicit_close"),
            )
        route["watch"] = True
    if performance := item.get("performance"):
        performance.update(
            actual=None, interrupted=None, supported_result=None, category="attempt_unresolved"
        )
    if issue not in item["issues"]:
        item["issues"].append(issue)


def conflicts(summaries):
    """A single debit, card, credit or observed withdrawal cannot fund two attempts."""
    owners = defaultdict(set)
    for aid, s in summaries.items():
        support = s.get("support") or {}
        for rid in support.get("claims", ()):
            owners[rid].add(aid)
        for rid in (s.get("collection") or {}).get("claims", ()):
            owners[("withdrawal", rid)].add(aid)
        bounds = support["wallet"] if support.get("claims") else s.get("bounds")
        if bounds and bounds.get("end"):
            owners[("inventory", bounds["end"])].add(aid)
        if s.get("first_debit_id"):
            owners[s["first_debit_id"]].add(aid)
        for order in s["orders"]:
            if order.get("input_identity"):
                owners[tuple(order["bag_debit_proof"])].add(aid)
            if link := order.get("continuation"):
                for rid in link["cards"]:
                    owners[rid].add(aid)
                owners[("staged", link["staged"], order["give"])].add(aid)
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
        item["competing_attempts"] = sorted(others)
        dispute(item, "shared execution evidence")
    # Proposed review links must yield to stronger evidence, never revoke it.
    proposals = defaultdict(set)
    for aid, item in summaries.items():
        if window := review_evidence(item):
            proposals[("inventory", window["wallet"]["end"])].add(aid)
            for rid in window.get("route_check", {}).get("stack_keys", ()):
                proposals[("withdrawal", rid)].add(aid)
            for checkpoint in window["wallet"].get("partial_checks", ()):
                proposals[("inventory", checkpoint["at"])].add(aid)
            for proof in window.get("stack_proofs", {}).values():
                for rid in proof:
                    proposals[rid].add(aid)
            for leg in window.get("progress", {}).get("orders", ()):
                for point in leg.get("residual_comparison", {}).get("observations", ()):
                    proposals[point["id"]].add(aid)
                for rid in leg["card_ids"]:
                    proposals[rid].add(aid)
                for sample in (leg.get("comparison") or {}).get("samples", ()):
                    proposals[("withdrawal", sample["claim"])].add(aid)
                for movement in leg["movements"]:
                    proposals[("withdrawal", movement["claim"])].add(aid)
            for event in window["gold"]:
                proposals[event["id"]].add(aid)
            for card in window["cards"]:
                proposals[card["first_id"]].add(aid)
    for ref, group in proposals.items():
        for aid in group:
            others = (group | owners.get(ref, set())) - {aid}
            if others:
                entry = summaries[aid]
                window = review_evidence(entry)
                window["disputed"] = True
                window.pop("route_check", None)
                collisions[aid].update(others)
    return collisions
