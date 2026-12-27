"""Shadow-only recovery of serial personal orders with interrupted card visibility.

Require a complete chain of single occupancy, direct fees, named stack movements
and independent inventory checkpoints. Never search for a profitable endpoint.
"""

from collections import Counter
from datetime import datetime, timedelta

from execution_evidence import elapsed, utc
from execution_replay import (
    _audit,
    _boundaries,
    _checkpoint,
    _credits,
    _gold_window,
    _orders,
    _pickups,
    _safe_exchange,
    _settlements,
    Incomplete,
    require,
)
from execution_routes import FIELDS, association


def _window(rows, session, count):
    # An empty panel delimits a run. It does not establish a pickup.
    runs = []
    current = empty = None
    checks = []
    previous = None
    for r in rows:
        f, kind = r["facts"], r["kind"]
        if kind == "inventory" and r["source"] == "wealth_log":
            audit = _audit(f["row"])
            require(
                audit
                and not audit.get("source")
                and not audit.get("partial_edit")
                and not (audit.get("coverage") or {}).get("corrections"),
                "unpaired interim check",
            )
            checks.append(r)
            if len(runs) == count and not current:
                return runs, checks, False
        if kind == "gap":
            require(f.get("reason") != "expired", "lost coverage")
        if kind != "panel":
            continue
        require(r["source"] == "order_cards" and f["session"] == session, "foreign panel")
        if f.get("empty_counter") is True and f.get("visible_count") == 0 and not f["cards"]:
            current, empty = None, r
            continue
        if f.get("visible_count") is None and not current and not f["cards"]:
            empty = None
            continue
        require(
            f.get("visible_count") == len(f["cards"]) == 1 and not f.get("empty_counter"),
            "competing orders",
        )
        require(previous != r["at"], "duplicate panel")
        previous = r["at"]
        if current is None:
            require(empty and 0 < elapsed(empty["at"], r["at"]) <= 3, "no witnessed appearance")
            current = []
            runs.append((empty, current))
            require(len(runs) <= count, "extra personal order")
        current.append(r["at"])
    # Keep a proven listing through an interim check. Its commitment is
    # known even if the final fill and collectible quantity are still unknown.
    require(len(runs) == count and len(checks) == 1, "still waiting for independent close")
    return runs, checks, True


def _link(group, leg, charge, session, *, open_order):
    # Only quantities in visible fields are used. A missing take icon on
    # a listing requires a readable one on the same order at completion.
    fields = {k: set() for k in (*FIELDS, "slot", "native_id")}
    full = []
    terminal = False
    for r in group:
        f = r["facts"]
        visible = f.get("field_visibility", {})
        require(
            f.get("session") == session
            and f.get("slot")
            and f.get("label") in ("listed", "completed")
            and visible.get("label") == "visible",
            "unverified status",
        )
        reasons = set(f.get("reasons", []))
        require(
            (not f.get("ambiguous") or reasons)
            and reasons
            <= {
                "take",
                "give",
                "buy_badge",
                "sell_badge",
                "requested",
                "incomplete_view",
                "inconsistent_listing",
                "terminal_counters",
            },
            "uncertain order identity",
        )
        if "inconsistent_listing" in reasons:
            require(f["label"] == "listed" and f.get("buy_badge") is None, "conflicting counters")
        for k, values in fields.items():
            if f.get(k) is not None:
                require(k not in FIELDS or visible.get(k) == "visible", "hidden terms")
                values.add(f[k])
        require(not terminal or f["label"] == "completed", "order reopened")
        terminal = f["label"] == "completed"
        if f.get("offered") and f.get("requested") and (f.get("give") or f.get("take")):
            full.append(r)
    require(
        full and terminal != open_order and fields["slot"] and all(len(v) <= 1 for v in fields.values()),
        "conflicting terms",
    )
    require(fields["take"] == {leg["take"]} and fields["give"] <= {leg["give"]}, "unverified direction")
    require(
        any(
            r["facts"]["label"] == ("listed" if open_order else "completed") and r["facts"].get("take")
            for r in full
        ),
        "no named payout",
    )
    require(
        utc(charge["facts"]["previous_utc"]) < group[0]["at"]
        and -1 <= elapsed(charge["at"], group[0]["at"]) <= 3,
        "ambiguous posting interval",
    )

    # Leave all masks and missing fields intact. An unnamed input is only
    # a hypothesis until the exact source stack and its prior receipt agree.
    return full, not fields["give"]


def recover(report, rows):
    alert = report["forecast"]
    legs = alert["best_loop"]["orders"]
    session = alert["gold_read"]["session"]
    start = utc(alert["timestamp"])
    require(session and "execution_schedule" not in alert, "unknown recorder or split schedule")
    runs, checks, pending = _window(rows, session, len(legs))
    cuts = [utc(_audit(c["facts"]["row"])["at"]) for c in checks]
    end = (
        utc((datetime.fromisoformat(rows[-1]["at"]) + timedelta(microseconds=1)).isoformat())
        if pending
        else cuts[-1]
    )
    window = [r for r in rows if r["at"] <= end]
    actual = [r for r in window if r["kind"] == "card"]
    require(
        [r["at"] for r in actual] == [a for _, group in runs for a in group]
        and all(r["source"] == "order_cards" for r in actual),
        "incomplete panel sequence",
    )
    homes = set()
    for r in window:
        f = r["facts"]
        if r["kind"] == "context":
            homes.add(f.get("area"))
            require(
                f["session"] == session
                and f.get("panel") in (None, "exchange", "stash")
                and not any(
                    (f.get("bag") or {}).get(k)
                    for k in ("held", "cursor_filtered", "warnings", "partial")
                ),
                "other activity",
            )
        if r["kind"] == "inventory_point":
            require(not any(f["point"].get(k) for k in ("held", "cursor_filtered")), "item in hand")
        if r["kind"] == "ledger" and f["row"]["Event"] in ("Edit", "Scan") and not f["baseline_join"]:
            raise Incomplete("new baseline")
    require(len(homes) == 1 and None not in homes, "area changed")
    home = next(iter(homes))
    start_gold, balance, debits, credits = _gold_window(alert, window, start, idle_area=home)
    require(
        len(debits) == len(legs)
        and debits[-1]["at"] < cuts[0]
        and all(r["facts"].get("area") == home and r["source"] == "wallet" for r in debits + credits),
        "ambiguous fees",
    )
    cards, groups, unnamed = [], [], []
    directions = {}
    by_time = {r["at"]: r for r in actual}
    for (_, stamps), leg, debit in zip(runs, legs, debits):
        group = [by_time[stamp] for stamp in stamps]
        linked, missing = _link(
            group,
            leg,
            debit,
            session,
            open_order=(pending and debit is debits[-1] and group[-1]["facts"]["label"] == "listed"),
        )
        cards.extend(linked)
        for r in linked:
            directions[r["id"]] = (leg["give"], leg["take"])
        groups.append(group)
        unnamed.append(missing)

    def linked_terms(card, leg, wanted):
        return (
            directions[card["id"]] == (leg["give"], leg["take"]) and card["facts"]["requested"] == wanted
        )

    orders = _orders(report, cards, debits, end, pending=pending, matches_terms=linked_terms)
    currencies = {o[k] for o in orders for k in ("give", "take")}
    # Never infer an exchange movement across a visit to the stash. Each
    # intervening wallet must then balance exactly against timestamped receipts.
    lower = start
    require(cuts == sorted(set(cuts)), "ambiguous checkpoint order")
    for cutoff in cuts + [end] if pending else cuts:
        batch = [r for r in window if lower <= r["at"] <= cutoff and r["kind"] == "context"]
        _pickups(orders, batch, currencies)
        lower = cutoff
    settled = orders[:-1] if pending else orders
    _settlements(settled)
    _credits(settled, credits)
    net = Counter()
    by_id = {r["id"]: r for r in window}
    for i, (order, group, debit) in enumerate(zip(orders, groups, debits)):
        previous = orders[i - 1] if i else None
        open_order = pending and order is orders[-1]
        require(
            order["leg"] == i + 1
            and (open_order or order["first_terminal"] >= order["charge_bounds"][0])
            and (not previous or previous["last_pickup"] < order["charge_bounds"][0]),
            "overlapping postings",
        )
        reason = association(report, debit, previous, order)
        require(not reason, reason)
        if unnamed[i]:
            require(
                previous
                and previous["take"] == order["give"]
                and previous["received"] == order["offered"] == order.get("bag_spent")
                and order["take"] != order["give"]
                and (
                    open_order
                    or (order["badges"]["buy_badge"] and order["badges"]["buy_badge"]["complete"])
                ),
                "missing independent funding stack",
            )
            before, after = (by_id[rid]["facts"] for rid in order["bag_debit_proof"])
            inputs = before["bag"]["counts"]
            outputs = after["bag"]["counts"]
            staged = next(
                (
                    r
                    for r in reversed(window)
                    if r["kind"] == "context"
                    and r["facts"]["start"] <= order["charge_bounds"][0] <= r["facts"]["stop"]
                    and _safe_exchange(r["facts"])
                    and r["facts"].get("bag")
                    and r["facts"]["bag"]["counts"] == inputs
                ),
                None,
            )
            require(
                staged
                and after["start"] >= order["charge_bounds"][0]
                and all(v <= outputs.get(k, 0) for k, v in inputs.items() if k != order["give"]),
                "ambiguous source stack",
            )
            order["staged_input"] = staged["id"]
            order["input_identity"] = "preceding pickup and exact bag debit"
        order["posting_proofs"] = list(
            dict.fromkeys([*order["posting_proofs"], runs[i][0]["id"], *(r["id"] for r in group)])
        )
        if not open_order:
            net[order["give"]] -= order["spent"]
            net[order["take"]] += order["received"]
    if pending:
        checkpoint = _boundaries(report, currencies)
        expected = _checkpoint(orders, cuts[0])
        require(
            checkpoint["end"] == cuts[0]
            and all(checkpoint["delta"][k] == expected[k] for k in currencies),
            "unexplained interim balances",
        )
        last = orders[-1]
        status = "partial" if last["partials"] else "listed"
        if last["first_terminal"]:
            status = "awaiting_collection"
            if last["pickups"]:
                # Credit and residual attribution still await the next paired check.
                peak = max((c["facts"].get("buy_badge") or 0 for c in last["_cards"]), default=0)
                got = sum(p["quantity"] for p in last["pickups"] if p["role"] == "received")
                if got == peak == last["requested"]:
                    status = "awaiting_wallet"
        return dict(
            orders=orders, status=status, confidence="linked at interim check", interim_wallet=checkpoint
        )
    bounds = _boundaries(report, currencies, interim=orders)
    require(bounds["end"] == end and bounds["delta"] == dict(net), "receipt disagreement")
    gross = sum(o["fee"] for o in orders)
    refunds = sum(o["credit"] for o in orders)
    require(start_gold - balance == gross - refunds, "unbalanced gold")
    return dict(
        orders=orders,
        status="route_observed",
        confidence="linked receipts",
        bounds=bounds,
        exchange_only=dict(net=dict(net), gross=gross, credits=refunds, net_gold=gross - refunds),
    )
