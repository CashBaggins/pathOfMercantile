"""Read-only historical bridge for the experimental subledger. No game or worker imports."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
import math

import earnings
import inventory_value
import session_review as sr
import wealth


def value(counts, rates):
    """A missing quote matters only for a nonzero exposure."""
    if not any(counts.values()):
        return 0.0
    if (
        not rates
        or wealth.EX not in rates
        or any(n and a not in rates for a, n in counts.items())
    ):
        return None
    return math.fsum(n * rates[a] / rates[wealth.EX] for a, n in counts.items() if n)


def bridge(before, current, old_rates, rates, opening):
    """At end marks, isolate changed quantities and newly covered stock from repricing."""
    delta = Counter(current)
    delta.subtract(before)
    delta.subtract(opening)
    old = value(before, old_rates)
    repriced = value(before, rates)
    return dict(
        quantity_ex=value(delta, rates),
        opening_ex=value(opening, rates),
        revaluation_ex=None if old is None or repriced is None else repriced - old,
        balance_ex=value(current, rates),
    )


def timeline(folder, history, session, review):
    """Retain original reads, separating price-only refreshes from quantity observations."""
    start, end = session["start"], session["seen"]
    state = wealth._Changes((session["id"], start, end))
    marks, receipts = [], []
    before, previous_rates = None, None
    evidence = defaultdict(Counter)
    for move in review["earnings"]:
        if move["confirmed"] is not None and move["seen"] not in {
            "Wallet check",
            "Edit",
        }:
            evidence[move["confirmed"]][move["item"]] += move["delta"]
    records = [r for r in history if sr.epoch(r["Timestamp"]) <= end]
    baseline = max(
        (j for j, r in enumerate(records) if sr.epoch(r["Timestamp"]) < start),
        default=-1,
    )
    for j, row in enumerate(records):
        t = sr.epoch(row["Timestamp"])
        last = len(state.receipts)
        state.observe(row)
        opening = {}
        if len(state.receipts) != last:
            _, counts, audit = state.receipts[-1]
            opening = inventory_value.opening_credit(audit, evidence[t])
            receipts.append((t, counts, audit, opening, row["Event"]))
        if j < baseline or state.current is None:
            continue
        current = state.current
        rates = {}
        try:
            sr.fixed_prices(folder, [row], history, [current], prices=rates)
        except sr.BAD_DATA:
            rates = {}
        if t >= start:
            totals = state.totals(current, rates)
            mark = dict(
                t=t,
                session=session["id"],
                scan=row["ScanID"],
                reference=row["ReferenceUTC"],
                event=row["Event"],
                session_ex=totals.get("SessionEx"),
                recorded_ex=float(row["TotalEx"]) if row["TotalEx"] else None,
                complete=bool(rates),
                rates=rates,
            )
            if before is not None:
                mark.update(bridge(before, current, previous_rates, rates, opening))
            marks.append(mark)
        before, previous_rates = current, rates
    return marks, receipts


def wallet_intervals(context, session, receipts, requested):
    start, end = session["start"], session["seen"]
    # A paired check of one stash page does not advance the clock for
    # unrelated balances carried forward by the shared wallet.
    assets = set(requested)
    receipts = list(receipts)
    for _, counts, _, opening, _ in receipts:
        assets.update(counts)
        assets.update(opening)
    assets.discard("Gold")
    prior = {}
    for t, counts, audit, opening, kind in receipts:
        split = inventory_value.paired(audit, counts)
        coverage = (audit or {}).get("coverage") or {}
        visible = assets
        if coverage:
            visible = assets.intersection((audit.get("stash") or {}).keys())
            if coverage.get("panel") != "currency":
                visible.intersection_update(coverage.get("confirmed", ()))
            for field in ("held", "deferred", "overlap", "manual"):
                visible.difference_update(coverage.get(field, ()))
        for asset in sorted(visible):
            observed = counts.get(asset, 0)
            if asset in prior and start <= t <= end:
                t0, old = prior[asset]
                delta = observed - old - opening.get(asset, 0)
                split_known = split is not None and asset in (
                    set(audit["stash"]) | set(audit["bag"])
                )
                row = dict(
                    context,
                    id=f"{t}/{asset}",
                    asset=asset,
                    start=t0,
                    t=t,
                    delta=delta,
                    balance=observed,
                    source=kind,
                    opening=opening.get(asset, 0),
                    crosses_start=t0 < start,
                )
                if split_known:
                    row.update(
                        bag=audit["bag"].get(asset, 0),
                        stash=audit["stash"].get(asset, 0),
                    )
                yield row
            prior[asset] = t, observed


def gold_intervals(db, context, session):
    # Consecutive readings include unchanged intervals. Never create a delta across a reset.
    for row in db.execute(
        "SELECT * FROM gold_events WHERE session=? ORDER BY observed_utc, seq",
        (session["id"],),
    ):
        if row["previous_utc"] is None or row["net"] is None:
            continue
        start, t = sr.epoch(row["previous_utc"]), sr.epoch(row["observed_utc"])
        if start == t and not row["net"]:
            continue
        yield dict(
            context,
            id=f'gold/{row["seq"]}',
            asset="Gold",
            start=start,
            t=t,
            delta=row["net"],
            balance=row["balance"],
            source="Gold reading",
        )


def build(folder, account, league, events):
    """Reconcile just one shared wallet across every completed session."""
    folder = Path(folder)
    events = list(events)
    earnings.require(
        all(earnings.scope(e) == (account, league) for e in events),
        "mixed wallet scopes",
    )
    assets = {wealth.EX}
    for event in events:
        for key in ("flows", "costs", "merchant_before"):
            if isinstance(event.get(key), dict):
                assets.update(event[key])
    history = list(sr.csv_rows(wealth.ledger(folder)))
    observations, sessions, marks = [], [], []
    uri = (folder / "observations.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for session in db.execute(
            "SELECT * FROM gold_sessions WHERE ended IS NOT NULL ORDER BY start"
        ):
            sid = session["id"]
            context = dict(v=1, account=account, league=league, session=sid)
            review = sr.review(db, folder, sid)
            prices, receipts = timeline(folder, history, session, review)
            observations.extend(wallet_intervals(context, session, receipts, assets))
            observations.extend(gold_intervals(db, context, session))
            marks.extend(prices)
            cash = (review["history"] or {}).get("cash") or {}
            sessions.append(
                dict(
                    id=sid,
                    start=session["start"],
                    end=session["seen"],
                    warnings=review["warnings"],
                    gold_open=review["opening"],
                    gold_close=review["closing"],
                    gold_statement={
                        k: cash.get(k) for k in ("receipts", "costs", "net", "totals")
                    },
                )
            )
    result = earnings.reconcile(events, observations)
    prices = {m["t"]: m for m in marks}
    for row in result["wallet"]:
        if row["asset"] == "Gold":
            continue
        rate = (prices.get(row["t"]) or {}).get("rates", {})
        row["residual_ex"] = value({row["asset"]: row["residual"]}, rate)
    for mark in marks:
        del mark["rates"]
    result.update(sessions=sessions, marks=marks)
    return result
