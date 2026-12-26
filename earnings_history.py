"""Read-only historical bridge for the experimental subledger. No game or worker imports."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
import math

import earnings
import session_eligibility
import earnings_attribution as attribution
import inventory_value
import session_review as sr
import wealth
from observation_snapshot import read_snapshot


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


def bridge(before, current, old_rates, rates, opening, between=None):
    """Reconcile performance, unobserved units, new coverage and repricing to wealth."""
    delta = Counter(current)
    delta.subtract(before)
    delta.subtract(opening)
    delta.subtract(between or {})
    old = value(before, old_rates)
    repriced = value(before, rates)
    return dict(
        quantity_ex=value(delta, rates),
        unobserved_ex=value(between or {}, rates),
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
    confirmed = defaultdict(Counter)
    performance = Counter()
    gaps = iter(review.get("between_sessions", ()))
    gap = next(gaps, None)
    for move in review["earnings"]:
        if move["confirmed"] is None:
            continue
        confirmed[move["confirmed"]][move["item"]] += move["delta"]
        if move["seen"] not in {"Wallet check", "Edit"}:
            evidence[move["confirmed"]][move["item"]] += move["delta"]
    confirmations = iter(sorted(confirmed))
    due = next(confirmations, None)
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
            unobserved = Counter()
            while gap and gap["t"] <= t:
                unobserved.update(gap["items"])
                gap = next(gaps, None)
            # Use the review's timed movements, but don't show a confirmation
            # in a historical valuation before the evidence became available.
            while due is not None and due <= t:
                performance.update(confirmed[due])
                due = next(confirmations, None)
            priced = wealth.EX in rates and review.get("timing_available", True)
            mark = dict(
                t=t,
                session=session["id"],
                scan=row["ScanID"],
                reference=row["ReferenceUTC"],
                event=row["Event"],
                session_ex=value(performance, rates) if priced else None,
                recorded_ex=float(row["TotalEx"]) if row["TotalEx"] else None,
                complete=bool(rates),
                rates=rates,
            )
            if before is not None:
                mark.update(bridge(before, current, previous_rates, rates, opening, unobserved))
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
            seq=row["seq"],
            wallet_id=row["id"],
            asset="Gold",
            start=start,
            t=t,
            delta=row["net"],
            balance=row["balance"],
            source="Gold reading",
        )


def collect(folder, account, league, events, *, selected=None, measurement=None, enriched=True):
    """Read historical evidence once. A named runtime selection may include open sessions."""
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
    # A full historical report can take minutes. Only the live, bounded
    # selection uses short statements directly against the recorder.
    source = (read_snapshot(folder / "observations.sqlite3") if selected is None
              else closing(sqlite3.connect(uri, uri=True, timeout=0.25)))
    with source as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        available = list(db.execute("SELECT * FROM gold_sessions ORDER BY start"))
        vendors = attribution.vendor_evidence(
            measurement,
            selected if selected is not None else {r["id"] for r in available},
        )
        for session in available:
            sid = session["id"]
            if (selected is None and session["ended"] is None) or (
                selected is not None and sid not in selected
            ):
                continue
            context = dict(v=1, account=account, league=league, session=sid)
            review = sr.review(db, folder, sid, enriched=enriched and selected is None)
            if review["end"] != session["seen"]:
                session = dict(session, seen=review["end"])
            prices, receipts = timeline(folder, history, session, review)
            wanted = assets
            if selected is not None:
                # A requested currency outside the wallet's coverage is not a zero.
                known = set()
                for _, counts, audit, _, _ in receipts:
                    known.update(counts)
                    known.update((audit or {}).get("stash", {}))
                wanted = known & assets
            intervals = list(wallet_intervals(context, session, receipts, wanted))
            # Keep the complete interval for cross-session merchant matching.
            # This breakdown describes performance, not the cause of a transaction.
            gaps = {g["t"]: g["items"] for g in review.get("between_sessions", ())}
            seen = defaultdict(list)
            for m in review["earnings"]:
                if m.get("confirmed") and m.get("seen") not in ("Wallet check", "Edit"):
                    seen[m["confirmed"], m["item"]].append(
                        dict(t=m["t"], place=m["seen"], delta=m["delta"])
                    )
            for obs in intervals:
                if n := gaps.get(obs["t"], {}).get(obs["asset"]):
                    obs["unobserved"] = n
                if hints := seen.get((obs["t"], obs["asset"])):
                    obs["sightings"] = hints
            observations.extend(intervals)
            for obs in gold_intervals(db, context, session):
                if vendor := vendors.get((sid, obs["wallet_id"])):
                    obs["vendor"] = vendor
                observations.append(obs)
            marks.extend(prices)
            cash = (review["history"] or {}).get("cash") or {}
            sessions.append(
                dict(
                    id=sid,
                    start=session["start"],
                    end=session["seen"],
                    ended=review["ended"],
                    eligibility=review["eligibility"],
                    wallet_checks=len({w["t"] for w in intervals}),
                    gold_reads=len(review["readings"]),
                    gold_coverage=review.get("gold_coverage"),
                    warnings=review["warnings"],
                    gold_open=review["opening"],
                    gold_close=review["closing"],
                    gold_statement={
                        **{k: cash.get(k) for k in ("receipts", "costs", "net", "totals", "lines")},
                        "gold_returns": review.get("gold_returns", {}),
                    },
                )
            )
    attribution.attach_stock(measurement, observations)
    return dict(observations=observations, sessions=sessions, marks=marks)


def assemble(events, observations, sessions, marks):
    """Apply a new set of observations without rerunning the historical readers."""
    observations = list(observations)
    events = list(events)
    events += list(attribution.stock_events(events, observations))
    result = earnings.reconcile(
        attribution.checked_events(events, observations), observations
    )
    prices = {m["t"]: m for m in marks}
    gold = defaultdict(list)
    for row in result["wallet"]:
        if row["asset"] == "Gold":
            gold[row["session"]].append(row)
            continue
        rate = (prices.get(row["t"]) or {}).get("rates", {})
        row["residual_ex"] = value({row["asset"]: row["residual"]}, rate)
    ledger = {e["id"]: e for e in result["ledger"]}
    # Late recognition can prove activity after the session review was cached.
    posted = {row["session"] for row in result["ledger"]}
    projected = []
    for s in sessions:
        cash = attribution.statement(s["gold_statement"], gold[s["id"]], ledger)
        item = dict(s, gold_statement=cash)
        if s["id"] in posted and not s.get("eligibility", {}).get("included"):
            item["eligibility"] = session_eligibility.decision({"transaction"}, (), s.get("ended"))
        projected.append(item)
    result.update(
        sessions=projected,
        marks=[{k: v for k, v in mark.items() if k != "rates"} for mark in marks],
    )
    return result


def build(folder, account, league, events, *, measurement=None, enriched=True):
    """Reconcile just one shared wallet across every completed session."""
    events = list(events)
    from earnings_summary import aggregate

    result = assemble(
        events, **collect(folder, account, league, events, measurement=measurement, enriched=enriched)
    )
    result["historical"] = True
    for s in result["sessions"]:
        s.update(
            summary=aggregate(result, s["id"]),
            historical=True,
            phase="Historical report",
        )
    return result
