"""Conservative, read-only execution replay from stored observations.

A result is an evidence-backed candidate, never authority to book a trade.
The reducer deliberately ignores manual annotations, game footage and ASR.
"""
from collections import Counter
import hashlib
import json
from math import gcd

from execution_evidence import elapsed, key, units, utc
from execution_routes import association
import trade_wallet


def integer_limits(offered, requested, spent, received):
    """Test feasibility under the original limit and a hard requested-output cap.

    If x more units are sold, the least integral acceptable receipt is
    ceil(x * requested / offered). This is a diagnostic, not a matching rule.
    """
    a, b = units(offered, 1), units(requested, 1)
    left, room = a - units(spent), b - units(received)
    if min(left, room) < 0:
        raise ValueError("Fill exceeds order")
    lot = a // gcd(a, b)
    maximum = min(left, room * a // b)
    return dict(
        remaining=left,
        room=room,
        minimum_for_all=(left * b + a - 1) // a,
        all_feasible=left * b <= room * a,
        maximum_feasible=maximum,
        minimum_for_maximum=(maximum * b + a - 1) // a,
        exact_rate_lot=lot,
        exact_lot_fits=maximum >= lot,
    )


class Incomplete(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Incomplete(reason)


def _audit(row):
    return json.loads(row.get("BalanceRead") or "null") or {}


def _paired_zero(audit, asset):
    """A sparse header alone says nothing about this currency."""
    coverage = audit.get("coverage") or {}
    return (
        not audit.get("source")
        and not audit.get("warnings")
        and coverage.get("panel") == "currency"
        and coverage.get("views", {}).get("currency", {}).get("at") == audit.get("at")
        and audit.get("at")
        and all(asset not in (coverage.get(k) or ()) for k in ("held", "deferred", "overlap"))
        and all(
            isinstance(n := audit.get(k, {}).get(asset), int) and not isinstance(n, bool) and n == 0
            for k in ("stash", "bag")
        )
    )


def _checkpoint(orders, at):
    """Only observed cash leaving on post and arriving on withdrawal is spendable."""
    change = Counter()
    for order in orders:
        lo, hi = order["charge_bounds"]
        require(not lo <= at <= hi, "inventory overlaps a posting")
        if hi < at:
            change[order["give"]] -= order["offered"]
        for p in order["pickups"]:
            if p["at"] <= at:
                change[order["give" if p["role"] == "returned" else "take"]] += p["quantity"]
    return change


def _covered(audit, currencies):
    # An explicit exclusion matters even when a flat column happens to
    # contain the expected number. Older captures had no coverage metadata.
    coverage = audit.get("coverage") or {}
    return not any(set(currencies).intersection(coverage.get(k) or ()) for k in ("held", "overlap", "deferred"))


def _partial_checkpoint(audit, previous, row, currencies):
    """Validate a guarded partial write. Never use its carried numbers as a close."""
    import wealth

    scope = audit["coverage"]
    confirmed = set(scope["confirmed"])
    before = audit["before"]
    blocked = set(audit["blocked"]) | set(audit.get("ownership_conflicts", ()))
    require(
        scope.get("panel") == "currency_partial"
        and scope.get("partial_at") == audit["at"]
        and audit.get("warnings")
        and not audit.get("partial_edit")
        and not scope.get("corrections")
        and confirmed == audit["stash"].keys() == audit["bag"].keys()
        and _covered(audit, confirmed)
        and not confirmed.intersection(blocked)
        and not confirmed.intersection(scope.get("unresolved", {}))
        and not confirmed.intersection(scope.get("manual", ()))
        and not (confirmed and audit.get("unidentified")),
        "uncertain inventory",
    )
    keys = (previous.keys() | row.keys() | before.keys() | confirmed) - set(wealth.FIELDS)
    allowed = confirmed & currencies
    for k in keys:
        old, new = int(previous.get(k) or 0), int(row.get(k) or 0)
        require(old == units(before.get(k, 0)), "wallet changed before comparison")
        if k in confirmed:
            require(
                units(audit["stash"][k]) + units(audit["bag"][k]) == new,
                "inconsistent partial inventory",
            )
        require(old == new or k in allowed, "unexplained partial wallet change")
    return {k: int(row.get(k) or 0) for k in allowed}


def _boundaries(report, currencies, *, isolated=None, interim=None):
    """Settlement always requires continuity through partial readings."""
    return _read_accounts(report, currencies, isolated=isolated, interim=interim, snapshots_only=False)


def _read_accounts(report, currencies, *, snapshots_only, isolated=None, interim=None, compare_aged=False):
    """Stop at the first independent paired inventory, even if a later one fits better.

    Review can retain the measured endpoints of an interrupted series. Such
    snapshots never enter the settlement, support or collection reducers.
    Age can be reported separately only in a historical display comparison.
    """
    require(not compare_aged or (snapshots_only and not isolated and not interim), "comparison only")
    forecast = report["forecast"]
    start = utc(forecast["timestamp"])
    scan = utc(forecast.get("scan_timestamp", start))
    require(scan <= start, "sizing after alert")
    require(
        not any(
            r["kind"] == "gold" and scan <= r["at"] < start and r["facts"]["net"]
            for r in report["evidence"]
        ),
        "gold movement before delayed alert",
    )
    rows = sorted((r for r in report["evidence"] if r["source"] == "wealth_log"), key=lambda r: r["at"])
    joins = [r for r in rows if r["facts"]["baseline_join"]]
    require(len(joins) == 1, "missing or ambiguous sizing row")
    anchor = joins[0]
    require(
        anchor["at"] == scan and anchor["facts"]["sizing_matches"] is True, "unverified sizing wallet"
    )
    baseline = anchor["facts"]["row"]
    active_scan = baseline["ScanID"]
    previous = baseline
    checkpoints = []
    partials = []
    confirmed = {}
    receipts = isolated or interim
    finish = max(o["last_pickup"] for o in receipts) if receipts else None
    prior = None
    history = []
    visits = [
        dict(r["facts"], observed_at=r["at"]) for r in report["evidence"]
        if r["kind"] == "currency_check" and r["source"] == "currency_checks" and r["at"] <= scan
    ]
    sparse = {k for k in currencies if k not in baseline}
    for r in rows:
        row = r["facts"]["row"]
        if r["at"] < scan:
            trade_wallet.retain(history, row)
            if row["Event"] == "Inventory" and not _audit(row).get("source"):
                prior = r
            continue
        if r["id"] == anchor["id"] or row["Event"] == "Refresh":
            continue
        if isolated and row["Event"] == "Scan":
            require(
                all(row.get(k) == previous.get(k) for k in currencies), "route changed at later scan"
            )
            active_scan = row["ScanID"]
            continue
        require(row["Event"] == "Inventory", "intervening scan or edit")
        after = _audit(row)
        if after.get("source") == "currency_partial":
            end = utc(after["at"])
            require(
                row["ScanID"] == active_scan
                and start < end <= r["at"]
                and (not partials or partials[-1]["at"] < end)
                and (not finish or end >= finish),
                "unbounded partial inventory",
            )
            values = _partial_checkpoint(after, previous, row, currencies)
            require(
                snapshots_only or all(confirmed.get(k, v) == v for k, v in values.items()),
                "conflicting partial balances",
            )
            confirmed.update(values)
            partials.append(dict(id=r["id"], at=end, confirmed=values))
            previous = row
            continue
        require(after and not after.get("warnings"), "uncertain inventory")
        if after.get("source"):
            require(all(row.get(k) == previous.get(k) for k in currencies), "intervening tab movement")
            continue
        require(_covered(after, currencies), "incomplete closing coverage")
        if prior:
            require(_covered(_audit(prior["facts"]["row"]), currencies), "incomplete opening coverage")
        require(row["ScanID"] == active_scan and r["at"] > start, "inventory belongs to another scan")
        end = utc(after["at"])
        require(end > start, "inventory predates alert")
        if partials:
            from gold_activities import activity

            # A context interval is recorded at its end. It can straddle a
            # later wallet even when the end of that interval falls outside.
            session = (forecast.get("gold_read") or {}).get("session")
            for event in report["evidence"]:
                if event["kind"] != "context":
                    continue
                f = event["facts"]
                if f.get("stop", event["at"]) < partials[0]["at"] or f.get("start", event["at"]) > end:
                    continue
                require(
                    f.get("session") == session
                    and f.get("panel") in (None, "stash", "exchange")
                    and (not f.get("area") or activity(f["area"]) in ("hideout", "town")),
                    "other activity during partial recovery",
                )
            require(
                partials[-1]["at"] < end <= r["at"]
                and not after.get("partial_edit")
                and not (after.get("coverage") or {}).get("corrections")
                and (
                    snapshots_only or (
                        all(int(row.get(k) or 0) == v for k, v in confirmed.items())
                        and not any(
                            e["kind"] == "gold"
                            and e["facts"].get("net")
                            and partials[0]["at"] <= e["at"] <= end
                            for e in report["evidence"]
                        )
                    )
                ),
                "conflicting partial balances",
            )
        before = after["before"]
        if sparse:
            require(prior, "missing prior audit for omitted currency")
            opening = _audit(prior["facts"]["row"])
            require(
                all(
                    _paired_zero(opening, k) and int(prior["facts"]["row"].get(k) or 0) == 0
                    for k in sparse
                ),
                "unproven opening zero",
            )
        require(all(k in row or _paired_zero(after, k) for k in currencies), "unproven closing zero")
        if not checkpoints:
            basis = trade_wallet.opening(
                history, visits, baseline, currencies, before,
                None if partials else after.get("beforeAt"), scan, start,
            )
            # In interrupted, exchange-only review, a currency first used
            # after an interim pickup check can start from its explicit zero
            # there. Do not backdate that observation or use it for settlement.
            if isolated and end < finish and basis["status"] == "missing" and after.get("beforeAt"):
                later = set(basis["missing"])
                untouched = all(
                    not any(o["give"] == k and o["charge_bounds"][0] <= end for o in isolated)
                    and not any(o["take"] == k and any(p["at"] <= end for p in o["pickups"])
                                for o in isolated)
                    and k not in sparse and k not in before and int(baseline[k] or 0) == 0
                    and after["bag"].get(k) == after["stash"].get(k) == 0
                    for k in later
                )
                if untouched and not partials:
                    basis = trade_wallet.opening(
                        history, visits, baseline, currencies - later, before, after["beforeAt"], scan, start
                    )
                    basis["interim_zeros"] = dict.fromkeys(sorted(later), r["id"])
            require(basis["status"] != "conflict", "conflicting starting wallet evidence")
            require(basis["checked"], "missing paired baseline")
            require(compare_aged or basis["status"] == "fresh", "stale sizing wallet")
            checked = basis["checked"]
        import wealth

        fields = (set(row) | set(baseline)) - set(wealth.FIELDS)
        require(
            all(
                int(previous.get(k) or 0) == before.get(k, 0)
                for k in (currencies if isolated else fields | set(before))
            ),
            "wallet changed before comparison",
        )
        require(
            isolated
            or all(int(row.get(k) or 0) == int(baseline.get(k) or 0) for k in fields - currencies),
            "unrelated wallet changes",
        )
        require(
            all(
                k in after["stash"]
                and k in after["bag"]
                and after["stash"][k] + after["bag"][k] == int(row.get(k) or 0)
                for k in currencies
            ),
            "incomplete closing inventory",
        )
        delta = {k: int(row.get(k) or 0) - int(baseline.get(k) or 0) for k in sorted(currencies)}
        if finish and end < finish:
            expected = _checkpoint(receipts, end)
            require(
                all(expected[k] == delta[k] for k in currencies), "unexplained interim wallet change"
            )
            checkpoints.append(r["id"])
            previous = row
            continue
        return dict(
            **({"snapshots_only": True} if snapshots_only else {}),
            **({"interim_ids": checkpoints} if checkpoints else {}),
            **({"partial_checks": partials} if partials else {}),
            start=start,
            end=end,
            checked=utc(checked),
            opening=basis,
            delta=delta,
            scan_id=anchor["id"],
            closing_id=r["id"],
            prior_id=prior["id"] if prior and (sparse or partials or basis["rechecked"] or not after.get("beforeAt")) else None,
            sparse_paired_zeros=sorted(sparse),
        )
    raise Incomplete("no paired closing inventory")


def _terms(c, leg, requested):
    f = c["facts"]
    return (
        f.get("give") == leg["give"]
        # Incomplete badges are independent of a clear direction and original
        # terms. Unexplained ambiguity or conflicting identity stays unresolved.
        and (
            not f.get("ambiguous")
            or (
                bool(f.get("reasons"))
                and set(f["reasons"])
                <= {"terminal_counters", "buy_badge", "sell_badge", "incomplete_view", "offered"}
            )
        )
        and f.get("take") == leg["take"]
        and f.get("requested") == requested
        and f.get("label") in ("listed", "completed", "cancelled")
        and not f.get("occluded")
        and "counter_conflict" not in f.get("reasons", ())
    )


def _orders(report, cards, debits, end, *, pending=False, matches_terms=_terms):
    legs = report["forecast"]["best_loop"]["orders"]
    orders = []
    for i, debit in enumerate(debits):
        fee = -debit["facts"]["net"]
        stamp = debit["at"]
        next_post = debits[i + 1]["at"] if i + 1 < len(debits) else end
        options = []
        for n, leg in enumerate(legs, 1):
            unit, rem = divmod(units(leg["fee"], 1), units(leg["requested"], 1))
            if rem or not unit or fee % unit:
                continue
            wanted = fee // unit
            # Allow sampling jitter relative to the gold read. Never search
            # an entire play session for a card explaining an unrelated fee.
            nearby = [
                c
                for c in cards
                if -1.0 <= elapsed(stamp, c["at"]) <= 3
                and c["at"] < next_post
                and matches_terms(c, leg, wanted)
            ]
            if nearby:
                options.append((n, leg, wanted, unit, nearby))
        require(len(options) == 1, "missing or ambiguous card near debit")
        n, leg, wanted, unit, nearby = options[0]
        previous = orders[-1] if orders else None
        require(
            n in ((previous["leg"], previous["leg"] + 1) if previous else (1,)), "unexpected route order"
        )
        matches = [c for c in cards if nearby[0]["at"] <= c["at"] < next_post and matches_terms(c, leg, wanted)]
        amounts = {c["facts"]["offered"] for c in matches if c["facts"].get("offered") is not None}
        require(len(amounts) == 1, "missing or conflicting original quantity")
        offered = units(amounts.pop(), 1)
        if not previous:
            require(
                (offered, wanted) == (leg["offered"], leg["requested"]),
                "first posting differs from recommendation",
            )
        require(
            not any(
                c["at"] < nearby[0]["at"]
                and matches_terms(c, leg, wanted)
                and c["facts"].get("offered") in (None, offered)
                for c in cards
            ),
            "matching card predates posting window",
        )
        require(len(set(c["at"] for c in matches)) == len(matches), "duplicate cards")
        require(
            not any(
                o["leg"] == n and o["offered"] == offered and o["requested"] == wanted for o in orders
            ),
            "identical order terms require identity review",
        )
        confirmed = [c for c in matches if c["facts"].get("offered") == offered]
        # A tooltip can obscure the quantity of a residual relist until
        # later. Allow only the prior order's independently visible return.
        residual = (
            previous
            and previous["leg"] == n
            and previous["_cards"]
            and previous["_cards"][0]["facts"].get("sell_badge") == offered
            and confirmed[0]["facts"]["session"] == nearby[0]["facts"]["session"]
        )
        require(residual or any(c in nearby for c in confirmed), "missing original quantity near debit")
        require(
            len({c["facts"]["native_id"] for c in confirmed if c["facts"].get("native_id")}) <= 1,
            "different native order identities",
        )
        terminal = [c for c in confirmed if c["facts"]["label"] in ("completed", "cancelled")]
        require(terminal or (pending and i == len(debits) - 1), "no positive terminal evidence")
        first = terminal[0] if terminal else confirmed[-1]
        label = first["facts"]["label"]
        require(
            all(c["facts"]["label"] == label for c in matches if c["at"] >= first["at"]),
            "conflicting order states",
        )
        # A cancelled order can remain collectible beside a replacement.
        # Do not constrain collection to the lifetime of the next recommendation.
        late = [
            c
            for c in cards
            if c["at"] >= next_post
            and matches_terms(c, leg, wanted)
            and c["facts"].get("offered") == offered
            and c["facts"]["label"] == label
        ]
        if terminal:
            require(
                len({c["facts"]["native_id"] for c in confirmed + late if c["facts"].get("native_id")})
                <= 1,
                "reused order identity",
            )
            terminal += late
        # A withdrawal tooltip commonly covers one of the two icons. After
        # establishing a terminal status on a clear card, allow only a
        # continuous run with both original counts and a compatible visible
        # currency as pickup context. Never create a fill from these frames.
        anchors = {c["id"] for c in terminal}
        trail = []
        for c in cards:
            if c["id"] in anchors:
                trail.append(c)
                continue
            if not trail or not 0 < elapsed(trail[-1]["at"], c["at"]) <= 2:
                continue
            f = c["facts"]
            if (
                f.get("requested") == wanted
                and f.get("offered") == offered
                and f.get("label") == label
                and (f.get("give") or f.get("take"))
                and f.get("session") == trail[-1]["facts"].get("session")
                and "counter_conflict" not in f.get("reasons", ())
                and all(f.get(k) in (None, leg[k]) for k in ("give", "take"))
            ):
                trail.append(c)
        opens = [c for c in matches if c["facts"]["label"] == "listed"]
        partials = []
        for c in opens:
            f = c["facts"]
            sold = f.get("sell_badge")
            got = f.get("buy_badge")
            if sold is None or got is None:
                continue
            if not got:
                require(sold == offered and not partials, "inconsistent open counters")
                continue
            require(0 < sold < offered and got <= wanted, "inconsistent partial counters")
            require(got * offered >= (offered - sold) * wanted, "partial below limit")
            if partials:
                prev = partials[-1]
                require(
                    prev["spent"] <= offered - sold and prev["received"] <= got,
                    "nonmonotone open counters",
                )
                if prev["spent"] == offered - sold and prev["received"] == got:
                    continue
            partials.append(
                dict(
                    at=c["at"],
                    spent=offered - sold,
                    received=got,
                    proof=c["id"],
                    integer_test=integer_limits(offered, wanted, offered - sold, got),
                )
            )
        last_open = opens[-1]["at"] if opens else None
        prev_at = utc(debit["facts"]["previous_utc"])
        observed = [
            max(0, elapsed(stamp, last_open)) if last_open else 0,
            max(0, elapsed(prev_at, first["at"])) if terminal else None,
        ]
        orders.append(
            dict(
                order_id=key(report["attempt_id"], debit["id"]),
                leg=n,
                give=leg["give"],
                take=leg["take"],
                offered=offered,
                requested=wanted,
                unit_fee=unit,
                fee=fee,
                state=label,
                charge_bounds=[prev_at, stamp],
                first_terminal=first["at"] if terminal else None,
                last_seen=trail[-1]["at"] if trail else confirmed[-1]["at"],
                last_open=last_open,
                approx_wait_seconds=observed,
                partials=partials,
                predicted_rate=leg["requested"] / leg["offered"],
                posted_rate=wanted / offered,
                posting_proofs=list(
                    dict.fromkeys(
                        [
                            debit["id"],
                            nearby[0]["id"],
                            confirmed[0]["id"],
                            first["id"],
                            terminal[-1]["id"] if terminal else confirmed[-1]["id"],
                        ]
                    )
                ),
                pickups=[],
                credit=0,
                _cards=terminal,
                _trail=trail,
            )
        )
    require(orders and (pending or orders[-1]["leg"] == len(legs)), "incomplete route")
    return orders


def _safe_exchange(f):
    from gold_activities import activity

    # Older interval sources have no area or an opaque home identifier.
    area = f.get("area") or ""
    bag = f.get("bag") or {}
    return (
        f.get("panel") == "exchange"
        and f.get("focus") == "foreground"
        and not any(bag.get(k) for k in ("held", "warnings", "cursor_filtered", "partial", "stash"))
        and bag.get("complete") is not False
        and not area.lower().startswith("map")
        and activity(area) in ("hideout", "town", "unknown", "other area")
    )


def _pickups(orders, rows, currencies, *, gaps=None):
    """A pickup needs a bag increase beside its own terminal card.

    The source stack can be split between bag and stash. Missing badges
    remain missing. Never backsolve a hidden payout solely from the fee.
    """
    bags = sorted(
        (
            r
            for r in rows
            if r["kind"] == "context"
            and _safe_exchange(r["facts"])
            and r["facts"].get("bag")
            and not r["facts"]["bag"].get("stash")
        ),
        key=lambda r: r["facts"]["start"],
    )
    other_panels = [
        (r["facts"]["start"], r["facts"]["stop"])
        for r in rows
        if r["kind"] == "context" and not _safe_exchange(r["facts"])
    ]
    for before, after in zip(bags, bags[1:]):
        a, b = before["facts"], after["facts"]
        at = b["start"]
        for currency in sorted(currencies):
            old = units(a["bag"]["counts"].get(currency, 0))
            new = units(b["bag"]["counts"].get(currency, 0))
            if old == new:
                continue
            if not (
                a["session"] == b["session"]
                and a.get("area") == b.get("area")
                and -0.001 <= elapsed(a["stop"], at) <= 5
                and not any(start < at and stop > a["start"] for start, stop in other_panels)
            ):
                require(gaps is not None, "bag change across an observation gap")
                gaps.append(dict(currency=currency, proof=[before["id"], after["id"]]))
                continue
            if new < old:
                posts = [
                    o
                    for o in orders
                    if o["give"] == currency
                    and -0.5 <= elapsed(o["charge_bounds"][1], at) <= 2
                    and old - new <= o["offered"]
                ]
                require(len(posts) == 1 and "bag_spent" not in posts[0], "unexplained outgoing stack")
                posts[0].update(bag_spent=old - new, bag_debit_proof=[before["id"], after["id"]])
                continue
            options = []
            for o in orders:
                if (
                    not o["first_terminal"]
                    or at < o["charge_bounds"][0]
                    or elapsed(o["first_terminal"], at) < -0.5
                ):
                    continue
                if o["give"] == currency:
                    role = "returned"
                    if o["state"] == "completed" and o["_cards"][0]["facts"].get("sell_badge") == 0:
                        continue
                elif o["take"] == currency and (
                    o["state"] == "completed" or o["_cards"][0]["facts"].get("buy_badge")
                ):
                    role = "received"
                else:
                    continue
                nearby = [r for r in o["_trail"] if -2 <= elapsed(r["at"], at) <= 2]
                if not nearby:
                    # The last small stack may first be read after the card
                    # clears. Bridge only an already observed collection whose
                    # final increment exactly exhausts a visible starting badge.
                    prior = [p for p in o["pickups"] if p["role"] == role]
                    badge = "sell_badge" if role == "returned" else "buy_badge"
                    if (
                        prior
                        and 0 < elapsed(prior[-1]["at"], at) <= 5
                        and 0 < elapsed(o["last_seen"], at) <= 5
                    ):
                        total = sum(p["quantity"] for p in prior) + new - old
                        nearby = [r for r in o["_cards"] if r["facts"].get(badge) == total]
                if nearby:
                    options.append((o, role, min(nearby, key=lambda r: abs(elapsed(r["at"], at)))))
            require(len(options) == 1, "ambiguous or unrelated bag pickup")
            o, role, card = options[0]
            o["pickups"].append(
                dict(role=role, quantity=new - old, at=at, proof=[before["id"], after["id"], card["id"]])
            )


def _receipts(orders, rows, currencies):
    _pickups(orders, rows, currencies)
    _settlements(orders)


def _settlements(orders):
    for i, o in enumerate(orders):
        require(o["pickups"], "no collection observed")
        o["first_pickup"] = o["pickups"][0]["at"]
        o["last_pickup"] = o["pickups"][-1]["at"]
        for role in ("received", "returned"):
            o[role] = sum(p["quantity"] for p in o["pickups"] if p["role"] == role)
        o["spent"] = o["offered"] - o["returned"]
        sold, got = o["spent"], o["received"]
        require(0 <= sold <= o["offered"] and 0 <= got <= o["requested"], "pickup above posted quantity")
        require(
            (o["state"] == "completed" and got and sold and got * o["offered"] >= sold * o["requested"])
            or (
                o["state"] == "cancelled"
                and (
                    sold == got == 0
                    or (
                        0 < sold < o["offered"]
                        and got * o["offered"] >= sold * o["requested"]
                        and o["_cards"][0]["facts"].get("buy_badge") == got
                        and o["_cards"][0]["facts"].get("sell_badge") == o["returned"]
                    )
                )
            ),
            "terminal status conflicts with collections",
        )
        require(
            all(t["spent"] <= sold and t["received"] <= got for t in o["partials"]),
            "partial exceeds pickup",
        )
        o["fill_rate"] = got / sold if sold else None
        o["integer_test"] = integer_limits(o["offered"], o["requested"], sold, got)
        o["badges"] = {}
        for k, amount in (("buy_badge", got), ("sell_badge", o["returned"])):
            seen = [r for r in o["_cards"] if r["facts"].get(k) is not None]
            peak = max(seen, key=lambda r: r["facts"][k], default=None)
            if peak:
                require(peak["facts"][k] <= amount, "card exceeds collection")
            o["badges"][k] = (
                None
                if not peak
                else dict(value=peak["facts"][k], proof=peak["id"], complete=peak["facts"][k] == amount)
            )
        if i and orders[i - 1]["leg"] == o["leg"]:
            prev = orders[i - 1]
            require(prev["first_terminal"] < o["charge_bounds"][1], "overlapping relist")
            if prev["state"] == "cancelled":
                o["replaces"] = prev["order_id"]
            else:
                require(
                    prev["returned"] == o["offered"] and prev["last_pickup"] < o["charge_bounds"][1],
                    "relist not funded by recovered stack",
                )
                o["relisted_from"] = prev["order_id"]


def _credits(orders, credits):
    for credit in credits:
        options = [
            o
            for o in orders
            if o["state"] in ("completed", "cancelled")
            and not o["credit"]
            and o["returned"]
            and abs(elapsed(o["first_pickup"], credit["at"])) <= 2
            and (o["requested"] - o["received"]) * o["unit_fee"] == credit["facts"]["net"]
        ]
        require(len(options) == 1, "unexplained or ambiguous gold credit")
        options[0].update(
            credit=credit["facts"]["net"], credit_at=credit["at"], credit_proof=credit["id"]
        )
    for o in orders:
        if o["state"] == "completed":
            require(
                o["credit"] == (o["requested"] - o["received"]) * o["unit_fee"],
                "missing collection credit",
            )
        o["net_fee"] = o["fee"] - o["credit"]
        o["fee_evidence"] = (
            "cancellation_credit_at_pickup"
            if o["state"] == "cancelled" and o["credit"]
            else "credit_at_pickup"
            if o["credit"]
            else "cancelled_no_credit_seen"
            if o["state"] == "cancelled"
            else "charged"
        )


def _gold_window(alert, rows, opening, *, idle_area=None):
    gold = [r for r in rows if r["kind"] == "gold"]
    account = alert["gold_read"]
    balance = units(account["balance"])
    start = balance
    for r in gold:
        f = r["facts"]
        require(f.get("net") is not None, "new gold baseline inside execution window")
        idle = (idle_area and not f["net"] and f.get("area") == idle_area and f.get("crossed_areas") == []
                and f["context"] == "mixed" and f.get("visibility") in ("gap", "interrupted"))
        require(
            f["segment"] == account["session"]
            and (f["context"] == "hideout" or idle)
            and not f.get("crossed_areas")
            and f["balance"] == balance + f["net"],
            "gold continuity broken",
        )
        if f["net"]:
            require(
                f["visibility"] == "visible"
                and f.get("crossed_areas") == []
                and f["previous_utc"]
                and utc(f["previous_utc"]) >= opening
                and 0 < elapsed(utc(f["previous_utc"]), r["at"]) <= 5,
                "unobserved gold change",
            )
        balance = f["balance"]
    debits = [r for r in gold if r["facts"]["net"] < 0]
    credits = [r for r in gold if r["facts"]["net"] > 0]
    require(debits, "no posting debit")
    return start, balance, debits, credits


def _candidate(report):
    alert = report["forecast"]
    require("execution_schedule" not in alert, "unsupported posting schedule")
    currencies = {leg[k] for leg in alert["best_loop"]["orders"] for k in ("give", "take")}
    bounds = _boundaries(report, currencies)
    rows = sorted(
        [r for r in report["evidence"] if bounds["start"] <= r["at"] <= bounds["end"]],
        key=lambda r: r["at"],
    )
    start, balance, debits, credits = _gold_window(alert, rows, bounds["start"])
    cards = [r for r in rows if r["kind"] == "card" and r["source"] == "order_cards"]
    orders = _orders(report, cards, debits, bounds["end"])
    require(orders[-1]["state"] == "completed", "final order cancelled without a completed replacement")
    _receipts(orders, rows, currencies)
    for i, debit in enumerate(debits):
        reason = association(report, debit, orders[i - 1] if i else None, orders[i])
        require(not reason, reason)
    _credits(orders, credits)
    net = Counter()
    for order in orders:
        del order["_cards"]
        del order["_trail"]
        net[order["give"]] -= order["spent"]
        net[order["take"]] += order["received"]
    require(dict(net) == bounds["delta"], "paired wallet does not reconcile")
    require(sum(o["net_fee"] for o in orders) == start - balance, "gold does not reconcile")
    missing = [
        dict(order=o["order_id"], field=k)
        for o in orders
        for k, v in o["badges"].items()
        if v is None or not v["complete"]
    ]
    return dict(
        status="corroborated_candidate",
        issues=[],
        bounds=bounds,
        orders=orders,
        missing_or_incomplete_badges=missing,
        nonvisible_gold_reads=sum(
            r["facts"]["visibility"] != "visible" for r in rows if r["kind"] == "gold"
        ),
        totals=dict(
            net=dict(net),
            gross=sum(o["fee"] for o in orders),
            credits=sum(o["credit"] for o in orders),
            net_gold=start - balance,
        ),
    )


def reconstruct(report):
    """Propose, never post. Failure preserves all observations in the caller's journal."""
    result = dict(schema="execution-replay/v1", attempt_id=report["attempt_id"], requires_review=True)
    try:
        result.update(_candidate(report))
    except (KeyError, ValueError, IndexError, TypeError, AttributeError) as exc:
        result.update(status="review", issues=[str(exc)], orders=[], totals=None)
    return result


def verify_case(case_file):
    """Replay a trusted private fixture without needing the game or modifying a journal."""
    metadata = json.loads(case_file.read_text(encoding="utf-8"))
    data = (case_file.parent / "raw-report.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != metadata["input_sha256"]:
        raise ValueError("Private replay input changed")
    report = json.loads(data)
    if report["attributions"]:
        raise ValueError("Regression input must be independent of reviewed claims")
    result = reconstruct(report)
    if result["status"] != "corroborated_candidate" or not result["requires_review"]:
        raise AssertionError("Unexpected classification of private evidence")
    if result["totals"] != metadata["totals"] or result["bounds"]["end"] != metadata["cutoff"]:
        raise AssertionError("Settlement totals or endpoint changed")
    if len(result["orders"]) != len(metadata["orders"]):
        raise AssertionError("Order count changed")
    for i, (order, expected) in enumerate(zip(result["orders"], metadata["orders"]), 1):
        for field, quantity in expected.items():
            if order[field] != quantity:
                raise AssertionError(f"Unexpected {field} on order {i}")
    return result
