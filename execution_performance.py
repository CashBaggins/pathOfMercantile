"""Empirical outcomes for the shadow journal. No forecasting or ranking."""
from collections import Counter
from fractions import Fraction
import math

from execution_evidence import context_seconds, elapsed, posting_cards, utc
from execution_sources import oriented_book


def mark(net, rates):
    """Value nonzero movements only, using one frozen Divine price vector."""
    value = 0.0
    for k, n in net.items():
        if not n:
            continue
        price = rates.get(k)
        if type(price) not in (float, int) or price <= 0 or not math.isfinite(price):
            return None
        value += n * price
    return value


def per_million(value, gold):
    if value is not None and gold > 0:
        return value * 1e6 / gold


def funding(orders):
    """Peak outside quantities if all requested proceeds are collected in sequence."""
    flows = Counter()
    peak = Counter()
    for o in orders:
        flows[o["give"]] -= o["offered"]
        peak[o["give"]] = max(peak[o["give"]], -flows[o["give"]])
        flows[o["take"]] += o["requested"]
    return dict(+peak)


def draw(orders):
    """Cash needed at observed movement times. Debit first on a tie."""
    events = []
    for o in orders:
        events.append((o["charge_bounds"][1], 0, o["give"], -o["offered"], -o["fee"]))
        for p in o["pickups"]:
            currency = o["give"] if p["role"] == "returned" else o["take"]
            events.append((p["at"], 1, currency, p["quantity"], 0))
        if o["credit"]:
            events.append((o["credit_at"], 1, "", 0, o["credit"]))
    cash = Counter()
    needed = Counter()
    gold = peak = 0
    for at, _, asset, quantity, change in sorted(events):
        gold += change
        peak = max(peak, -gold)
        if asset:
            cash[asset] += quantity
            needed[asset] = max(needed[asset], -cash[asset])
    return dict(outside_units=dict(+needed), peak_gold_draw=peak)


def decision(alert, inputs=None, discovery=None, books=()):
    loop = alert["best_loop"]
    plan = alert.get("plan") or {}
    legs = loop["orders"]
    at = utc(alert["timestamp"])
    rates = alert.get("rates") or {}
    net = Counter()
    quotes = []
    for leg in legs:
        give, take = leg["give"], leg["take"]
        net[give] -= leg["offered"]
        net[take] += leg["requested"]
        matches = [
            b
            for b in books
            if b["facts"]["scan_id"] == alert["scan_id"]
            and b["facts"]["session"] == alert["session"]
            and b["at"] <= at
            and {give, take} == {b["facts"]["want"], b["facts"]["have"]}
        ]
        if len(matches) != 1:
            quotes.append(None)
            continue
        q = oriented_book(matches[0], give, take)
        q.update(age_at_alert_s=elapsed(q["at"], at), precision="second")
        quotes.append(q)
    value = mark(net, rates)
    gross = sum(o["fee"] for o in legs)
    return dict(
        alert_utc=at,
        scan_utc=alert.get("scan_timestamp"),
        policy=alert.get("policy"),
        gold_read=alert.get("gold_read"),
        gold_cap=alert.get("gold_cap"),
        reserved=alert.get("reserved"),
        terms=legs,
        funding_orders=loop.get("funding_orders"),
        required=funding(legs),
        inputs=inputs,
        discovery=discovery,
        selected_for_refresh=plan.get("selected"),
        candidates=plan.get("candidates"),
        execution_review=alert.get("execution_review"),
        rates=rates,
        quotes=quotes,
        oldest_utc=alert.get("oldest_utc"),
        net=dict(net),
        gross=gross,
        portfolio_div=value,
        portfolio_div_per_million=per_million(value, gross),
        composition_change=loop.get("composition_change"),
        quoted_profit_div=loop.get("profit_benchmark"),
        quoted_efficiency=loop.get("efficiency"),
        trading_surplus=loop.get("trading_surplus"),
        modeled_only=True,
    )


def economics(prediction, orders, totals):
    """Observed quantities at alert marks. Exact decomposition in output units.

    For each posting: receipt - planned_rate * spend equals the sum
    of improvement over its own limit and the change of posted limit.
    Volume accounts for the remaining change in net currency.
    """
    rates = prediction["rates"]
    net = totals["net"]
    delta = {
        k: net.get(k, 0) - prediction["net"].get(k, 0) for k in sorted(set(net) | set(prediction["net"]))
    }
    value = mark(net, rates)
    details = []
    for i, leg in enumerate(prediction["terms"], 1):
        posts = [o for o in orders if o["leg"] == i]
        sold = sum(o["spent"] for o in posts)
        got = sum(o["received"] for o in posts)
        original = Fraction(leg["requested"], leg["offered"])
        listed = sum((Fraction(o["requested"] * o["spent"], o["offered"]) for o in posts), Fraction())
        # Store fractions as strings so signed allocations can be added exactly.
        details.append(
            dict(
                leg=i,
                give=leg["give"],
                take=leg["take"],
                spent=sold,
                received=got,
                spent_change=sold - leg["offered"],
                received_change=got - leg["requested"],
                fill_vs_post=str(got - listed),
                post_vs_forecast=str(listed - original * sold),
                volume_effect=str(original * (sold - leg["offered"])),
                fee_change=sum(o["fee"] for o in posts) - leg["fee"],
                credits=sum(o["credit"] for o in posts),
            )
        )
    forecast_eff = prediction["portfolio_div_per_million"]
    efficiency = per_million(value, totals["net_gold"])
    return dict(
        **totals,
        observed_draw=draw(orders),
        variance=delta,
        marked_div=value,
        variance_div=mark(delta, rates),
        marks={c: mark({c: n}, rates) for c, n in net.items() if n},
        missing_prices=[k for k, n in net.items() if n and mark({k: n}, rates) is None],
        div_per_million=efficiency,
        efficiency_change=efficiency - forecast_eff if None not in (efficiency, forecast_eff) else None,
        gross_change=totals["gross"] - prediction["gross"],
        net_gold_change=totals["net_gold"] - prediction["gross"],
        allocation=details,
    )


def receipt(view):
    """Adapter for execution_costs.settlement. Recheck eligibility after conflict detection."""
    if (
        view["status"] != "reconciled"
        or view["confidence"] != "corroborated"
        or not view.get("totals")
        or view["issues"]
        or view.get("competing_attempts")
        or view.get("earnings_withheld")
    ):
        raise ValueError("Only a paired, unambiguous settlement is eligible")
    return dict(
        schema="execution-replay/v1",
        attempt_id=view["attempt_id"],
        status="corroborated_candidate",
        requires_review=True,
        issues=[],
        orders=view["orders"],
        bounds=view["bounds"],
        totals=view["totals"],
        missing_or_incomplete_badges=view.get("incomplete_badges", []),
    )


def _uncertain_posts(rows, prediction, start):
    """Flag a matching pair and observed posting charge for investigation only."""
    leg = prediction["terms"][0]
    clues = []
    near = posting_cards([r for r in rows if r["kind"] == "card"])
    for r in rows:
        f = r["facts"]
        if (
            r["kind"] != "gold"
            or r["at"] < start
            or (f.get("net") or 0) >= 0
            or f.get("visibility") != "visible"
            or f.get("context") != "hideout"
        ):
            continue
        for c in near(r["at"]):
            card = c["facts"]
            if (
                card.get("session") == f.get("segment")
                and not card.get("occluded")
                and card.get("label") in ("listed", "completed", "cancelled")
                and card.get("give") == leg["give"]
                and card.get("take") == leg["take"]
                and card.get("offered")
                and card.get("requested")
                and leg["fee"] * card["requested"] == -f["net"] * leg["requested"]
            ):
                clues.append(dict(card=c["id"], gold=r["id"], at=r["at"]))
                break
    return clues


def _timings(o, rows):
    lo, hi = o["charge_bounds"]
    partials = o["partials"]
    terminal = o["first_terminal"]
    positive = partials[0]["at"] if partials else None
    if (
        not positive
        and terminal
        and (o.get("received") or (o.get("first_display") or {}).get("buy_badge"))
    ):
        positive = terminal
    zero = lo
    for r in rows:
        if r["kind"] != "card" or not lo <= r["at"] < (positive or o["last_seen"]):
            continue
        f = r["facts"]
        if (
            f.get("label") == "listed"
            and not f.get("occluded")
            and f.get("buy_badge") == 0
            and f.get("sell_badge") == o["offered"]
            and all(f.get(k) == o[k] for k in ("give", "take", "offered", "requested"))
        ):
            zero = max(zero, r["at"])
    releases = []
    for p in o["pickups"]:
        before = next(r["facts"]["stop"] for r in rows if r["id"] == p["proof"][0])
        releases.append(
            dict(
                kind=p["role"],
                currency=o["give"] if p["role"] == "returned" else o["take"],
                quantity=p["quantity"],
                bounds=[min(p["at"], max(lo, before)), p["at"]],
                proof=p["proof"],
            )
        )
    # After the last withdrawal we have evidence of availability, not of reinvestment.
    end = None
    if releases and "spent" in o:
        end = [max(p["bounds"][j] for p in releases) for j in (0, 1)]
    lower = max([lo, o.get("last_open") or lo] + [p["bounds"][0] for p in releases])
    return dict(
        order_id=o["order_id"],
        leg=o["leg"],
        posted=[lo, hi],
        currency=o["give"],
        units=o["offered"],
        first_fill_seen=positive,
        first_fill_bounds=[zero, positive] if positive and positive >= zero else None,
        first_fill_s=[max(0, elapsed(hi, zero)), max(0, elapsed(lo, positive))] if positive else None,
        releases=releases,
        available_again=end,
        commitment_s=[max(0, elapsed(hi, lower)), max(0, elapsed(lo, end[1])) if end else None],
    )


def _editor_matches(o, edits, by_id, planned):
    debit = by_id[o["posting_proofs"][0]]
    nearby = []
    for edit in edits:
        f = edit["facts"]
        age = elapsed(edit["at"], debit["at"])
        if f["session"] != debit["facts"]["segment"] or not 0 <= age <= 3:
            continue
        actual = f["observed"]
        if (actual["give"], actual["take"]) != (o["give"], o["take"]):
            continue
        nearby.append(
            dict(
                evidence=edit["id"],
                at=edit["at"],
                seconds_before_read=age,
                before_charge_interval=edit["at"] <= o["charge_bounds"][0],
                observed=actual,
                displayed_rate=f.get("displayed_rate"),
                differs_from_recommendation=[k for k, v in actual.items() if planned.get(k) != v],
                matches_post=all(o.get(k) == v for k, v in actual.items()),
            )
        )
    return nearby


def observations(view, rows, prediction):
    orders = view["orders"]
    start = view["alert_utc"]
    closed = (view.get("route") or {}).get("closed_at")
    paired = (view.get("support") or {}).get("wallet", {}).get("end")
    clues = (
        []
        if orders
        else _uncertain_posts(
            # A near-simultaneous skip can race a charge. Preserve it as a clue
            # only, without assigning a posting to a closed route.
            [
                r
                for r in rows
                if (not closed or elapsed(closed, r["at"]) <= 3) and (not paired or r["at"] <= paired)
            ],
            prediction,
            start,
        )
    )
    decisions = [
        dict(at=r["at"], proof=r["id"], decision=r["facts"].get("decision"))
        for r in rows
        if r["kind"] == "decision" and r["at"] >= start
    ]
    end = view.get("bounds", {}).get("end") or max(
        [start]
        + [max(o["last_seen"], o["charge_bounds"][1]) for o in orders]
        + [p["at"] for o in orders for p in o["pickups"]]
    )
    context = [r for r in rows if r["kind"] in ("context", "activity")]
    if not orders:
        end = closed or max([start] + [r["at"] for r in rows])
    rows = [r for r in rows if start <= r["at"] <= end]
    by_id = {r["id"]: r for r in rows}
    edits = sorted((r for r in rows if r["kind"] == "editor"), key=lambda r: r["at"])
    revisions = []
    for edit in edits:
        f = edit["facts"]
        if (
            not revisions
            or revisions[-1]["observed"] != f["observed"]
            or revisions[-1]["session"] != f["session"]
            or revisions[-1]["since"] != f.get("confirmed_since")
        ):
            revisions.append(
                dict(
                    observed=f["observed"],
                    session=f["session"],
                    first=edit["at"],
                    since=f.get("confirmed_since"),
                    proof=edit["id"],
                )
            )
        revisions[-1].update(last=edit["at"], last_proof=edit["id"])
    posts = []
    for o in orders:
        post = _timings(o, rows)
        q = prediction["quotes"][o["leg"] - 1]
        post["quote_age_at_post_s"] = [elapsed(q["at"], t) for t in o["charge_bounds"]] if q else None
        post["editor_near_debit"] = _editor_matches(o, edits, by_id, prediction["terms"][o["leg"] - 1])
        posts.append(post)
    repeat = []
    seen = set()
    for o in orders:
        if o["leg"] in seen:
            repeat.append(o)
        seen.add(o["leg"])
    interventions = dict(
        planned_posts=len(prediction["terms"]),
        observed_posts=len(orders),
        extra_posts=len(repeat),
        relist_links=sum(bool(o.get("relisted_from")) for o in orders),
        replacements=sum(bool(o.get("replaces")) for o in orders),
        cancellations=sum(o["state"] == "cancelled" for o in orders),
        partial_updates=sum(len(o["partials"]) for o in orders),
        returned_stacks=sum(bool(o.get("returned")) for o in orders),
        pickup_changes=len({tuple(p["proof"][:2]) for o in orders for p in o["pickups"]}),
        repeat_gross=sum(o["fee"] for o in repeat),
        repeat_credits_seen=sum(o.get("credit", 0) for o in repeat),
        relist_gross=sum(o["fee"] for o in repeat if o.get("relisted_from")),
        relist_credits_seen=sum(o["credit"] for o in repeat if o.get("relisted_from")),
        cancelled_gross=sum(o["fee"] for o in orders if o["state"] == "cancelled"),
        cancelled_credits_seen=sum(o.get("credit", 0) for o in orders if o["state"] == "cancelled"),
        stable_editor_samples=len(edits),
        context_s=context_seconds(context, start, end),
        context_through=end,
        active_seconds=None,
    )
    return dict(
        commitments=posts,
        effort=interventions,
        editor_observations=revisions,
        desk_decisions=decisions,
        unassigned_signals=clues,
    )


def outcome(view):
    level = (view.get("support") or {}).get("conversions")
    if level in ("supported_conversions", "consistent_unconfirmed"):
        return level
    if view["status"] == "reconciled" and view["totals"]:
        return "settled"
    if view["status"] == "route_observed" and view.get("exchange_only"):
        return "interrupted_receipts"
    if view["orders"] or view.get("first_debit_id"):
        if view["status"] == "cancelled":
            return "cancelled_pending_recovery"
        return "attempt_unresolved"
    if view["status"] == "skipped":
        return "declined"
    if view["status"] == "abandoned":
        return "abandoned_unposted"
    if view.get("unassigned_cards"):
        return "unconfirmed_card_evidence"
    if view["status"] == "selected":
        return "selected_unposted"
    return "no_verified_attempt"


def _supported_result(view, prediction):
    """Paired inventory at frozen marks. Never feed provisional results into settlement totals."""
    support = view.get("support") or {}
    if support.get("conversions") != "supported_conversions":
        return None
    value = mark(support["wallet"]["delta"], prediction["rates"])
    gold = support.get("verified_net_gold")
    quote = prediction.get("quoted_profit_div")
    composition = prediction.get("composition_change")
    benchmark = None
    if (
        value is not None
        and type(quote) in (int, float)
        and type(composition) in (int, float)
        and math.isclose(value - composition, quote, abs_tol=1e-10)
    ):
        benchmark = value - composition
    return dict(
        wallet_mark_div=value,
        verified_net_gold=gold,
        benchmark_div=benchmark,
        benchmark_div_per_million=per_million(benchmark, gold) if gold else None,
        requires_review=True,
    )


def summarize(view, prediction, observed):
    category = outcome(view)
    if observed["unassigned_signals"] and category != "supported_conversions":
        category = "ambiguous_post"
    elif category in ("attempt_unresolved", "cancelled_pending_recovery") and any(
        d["decision"] == "abandon" and d["at"] >= view["orders"][-1]["charge_bounds"][1]
        for d in observed["desk_decisions"]
        if view["orders"]
    ):
        category = "abandoned"
    totals = view["totals"] if category == "settled" else None
    return dict(
        schema="execution-performance/v1",
        attempt_id=view["attempt_id"],
        category=category,
        decision=prediction,
        supported_result=_supported_result(view, prediction),
        observed_gross=view.get("observed_charges"),
        observed_credits=view.get("observed_credits"),
        **observed,
        actual=economics(prediction, view["orders"], totals) if totals else None,
        interrupted=economics(prediction, view["orders"], view["exchange_only"])
        if category == "interrupted_receipts"
        else None,
    )


def _earnings(view, performance):
    """One signed result per attempt after dispute resolution. Never a wallet posting."""
    from execution_lifecycle import review_evidence

    if not performance or view.get("confidence") == "conflict" or view.get("earnings_withheld"):
        return None
    decision = performance["decision"]
    actual = performance.get("actual")
    if actual:
        basis = "settled"
        value, gold = actual["marked_div"], actual["net_gold"]
        delta = actual["net"]
    else:
        window = review_evidence(view) or {}
        check = window.get("route_check") or {}
        if window.get("disputed") or check.get("status") != "wallet_corroborated":
            return None
        basis = "corroborated"
        delta, gold = check["wallet_delta"], check["net_gold_spent"]
        value = mark(delta, decision.get("rates") or {})
    return dict(basis=basis, session=(decision.get("gold_read") or {}).get("session"),
                marked_div=value, net_gold=gold, net=delta)


def trading_summary(entries):
    """Aggregate priced outcomes only, disclosing incomplete coverage."""
    priced = [e for e in entries if e["marked_div"] is not None]
    value = math.fsum(e["marked_div"] for e in priced) if priced else None
    gold = sum(e["net_gold"] for e in priced)
    provisional = [e for e in priced if e["basis"] == "corroborated"]
    return dict(marked_div=value, net_gold=gold if priced else None,
                div_per_million=per_million(value, gold), unpriced=len(entries) - len(priced),
                settled_count=len(priced) - len(provisional), corroborated_count=len(provisional),
                corroborated_div=math.fsum(e["marked_div"] for e in provisional))


def cohort(views, *, withheld=()):
    """All opportunities, including censored cases. No rate averaging or hypothetical proceeds."""
    rows = []
    timeline = sorted(views.values(), key=lambda v: v["alert_utc"])
    for i, v in enumerate(timeline):
        p = v.get("performance")
        category = p["category"] if p else "unmeasured"
        blocked = v["attempt_id"] in withheld or v.get("earnings_withheld")
        a = p.get("actual") if p and not blocked else None
        overlaps = []
        for c in p["commitments"] if p else []:
            for later in timeline[i + 1 :]:
                t = later["alert_utc"]
                if t < c["posted"][0]:
                    continue
                if c["available_again"] and t > c["available_again"][1]:
                    break
                required = (later.get("performance") or {}).get("decision", {}).get("required", {})
                certain = (
                    t > c["posted"][1] and t < c["releases"][0]["bounds"][0] if c["releases"] else False
                )
                overlaps.append(
                    dict(
                        order_id=c["order_id"],
                        later=later["attempt_id"],
                        at=t,
                        timing="before_observed_release" if certain else "possible_only",
                        required_same_asset=required.get(c["currency"]),
                    )
                )
        rows.append(
            dict(
                attempt_id=v["attempt_id"],
                scan=v["scan"],
                at=v["alert_utc"],
                category=category,
                status=v["status"],
                disposition=v.get("route", {}).get("disposition"),
                confidence=v["confidence"],
                earnings=None if blocked else _earnings(v, p),
                **({"earnings_withheld": True} if blocked else {}),
                conversion_evidence=(v.get("support") or {}).get("conversions"),
                supported_result=p.get("supported_result") if p else None,
                forecast_div=p["decision"]["portfolio_div"] if p else None,
                marked_div=a["marked_div"] if a else None,
                net_gold=a["net_gold"] if a else None,
                observed_gross=v.get("observed_charges") if v["confidence"] != "conflict" else None,
                credits_seen=v.get("observed_credits") if v["confidence"] != "conflict" else None,
                overlaps=overlaps,
            )
        )
    return aggregate(rows)


def aggregate(rows):
    """Derive both rollups from the same published opportunities."""
    counts = Counter(r["category"] for r in rows)
    settled = [r for r in rows if r["marked_div"] is not None]
    priced = len(settled)
    marked = sum((r["marked_div"] for r in settled), 0.0)
    gold = sum(r["net_gold"] for r in settled)
    return dict(
        schema="execution-cohort/v1",
        opportunities=rows,
        counts=dict(counts),
        trading_earnings=trading_summary([r["earnings"] for r in rows if r["earnings"]]),
        priced_settlements=priced,
        settled_net_gold=gold,
        settled_mark_div=marked if priced else None,
        settled_div_per_million=per_million(marked, gold),
    )
