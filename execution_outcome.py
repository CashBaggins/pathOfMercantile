"""Route-level consistency in a validated serial review. Never a settlement.

Compare independent observations with a *conditional* reconstruction. First
readable counters may already be reduced. Even an exact match cannot rule out
offsetting activity or identify every pickup. Only wallet-corroborated results can inform
reported trading earnings. Never change reservations, order creation or the ledger.
"""
from collections import Counter

from execution_evidence import units, utc
from execution_replay import _audit, _read_accounts, require
from execution_routes import association


def _count(point):
    values = [n for _, n in point["stacks"]]
    if values and None not in values:
        return sum(units(n, 1) for n in values)


def _minimum(point):
    # Each occupied but unreadable slot still contains at least one unit.
    return sum(units(n, 1) if n is not None else 1 for _, n in point["stacks"])


def _return(card, step, retry, following, credit, payout, remainder):
    """A declining return badge, a timed stack, a distinct credit and a smaller post."""
    require(
        0 < remainder < card["offered"]
        and step["badges"]["sell_badge"][-1]["value"] == 0
        and retry["offered"] == remainder
        and following.get("possible_relist_of") == card["first_id"]
        and following.get("compatible_credit_id") == credit["id"] == retry["preceding_credit_id"]
        and card["terminal"][1] <= credit["previous"] <= credit["at"] < retry["appearance"][1],
        "uncorroborated replacement",
    )
    points = [
        p
        for p in step["observations"]
        if p["asset"] == card["give"] and credit["previous"] <= p["at"] <= credit["at"]
    ]
    require(points and all(_count(p) == remainder for p in points), "unconfirmed return stack")
    return dict(
        card_id=card["first_id"],
        retry_id=retry["first_id"],
        residual=remainder,
        displayed=payout,
        credit_id=credit["id"],
        stack_id=points[0]["id"],
    )


def _transit(cards, i, observations, opening, closing):
    """Bound one uncounted transit by its sole consumer. No fabricated receipt."""
    card, sale = cards[i], cards[i + 1]
    asset = card["take"]
    require(
        observations
        and sale["give"] == asset
        and sale["offered"] == card["requested"]
        and opening[asset] == closing[asset] == 0
        and sum(asset in (c["give"], c["take"]) for c in cards) == 2
        and all(_count(p) in (None, sale["offered"]) for p in observations),
        "unbounded intermediate",
    )
    return dict(
        asset=asset,
        required=sale["offered"],
        sighting_id=observations[0]["id"],
        card_id=card["first_id"],
        next_id=sale["first_id"],
    )


def compare(report, view, window):
    """Only for execution_window.review's complete, undisputed sequence."""
    historical = window["wallet"].get("display_only", False)
    progress = window["progress"]
    cards, steps = window["cards"], progress["orders"]
    alert = report["forecast"]
    require(
        not window["disputed"]
        and not window["unobserved"]
        and not window.get("unpaired")
        and not set(window["issues"]) - {"possible replacement"}
        and progress["session"] == alert["gold_read"]["session"]
        and len(steps) == len(cards) >= 2
        and view["confidence"] not in ("uncertain", "conflict")
        and not view.get("totals")
        and not view.get("exchange_only"),
        "incomplete or conflicting window",
    )
    # The display-only path already required a valid first appearance and fee
    # association. Its older wallet may be compared, never used as a fresh join.
    assets = {c[k] for c in cards for k in ("give", "take")}
    bounds = window["wallet"]
    if historical:
        bounds = _read_accounts(report, assets, snapshots_only=True, compare_aged=True)
        require(
            bounds["closing_id"] == window["wallet"]["closing_id"]
            and bounds["scan_id"] == window["wallet"]["sizing_id"],
            "different interval",
        )
    elif view["orders"]:
        require(
            view["orders"][0]["posting_proofs"][:2] == [cards[0]["gold_id"], cards[0]["first_id"]],
            "different first post",
        )
    else:
        # A panel-wide occlusion flag can coexist with visible, unambiguous
        # terms. Preserve the original association checks even for review.
        debit = next((r for r in report["evidence"] if r["id"] == cards[0]["gold_id"]), None)
        require(debit and not association(report, debit), "unlinked first post")
    require(not bounds.get("partial_checks") and set(bounds["delta"]) == assets, "partial accounts")
    audits = {
        r["id"]: _audit(r["facts"]["row"])
        for r in report["evidence"]
        if r["kind"] == "inventory" and r["id"] in (bounds["closing_id"], bounds["prior_id"])
    }
    after = audits[bounds["closing_id"]]
    require(
        not after.get("partial_edit") and not (after.get("coverage") or {}).get("corrections"),
        "corrected balances",
    )
    coverage = after.get("coverage") or {}
    require(
        not any(assets.intersection(coverage.get(k) or ()) for k in ("manual", "unresolved")),
        "unverified coverage",
    )
    closing = {k: units(after["bag"][k]) + units(after["stash"][k]) for k in assets}
    opening = {k: closing[k] - bounds["delta"][k] for k in assets}
    for k in assets:
        require(
            after["before"].get(k) == opening[k]
            or (k not in after["before"] and k in bounds["sparse_paired_zeros"] and not opening[k]),
            "missing opening amount",
        )
    prior = audits.get(bounds["prior_id"])
    gold = window["gold"]
    debits, credits = [g for g in gold if g["net"] < 0], {g["id"]: g for g in gold if g["net"] > 0}
    require(
        len({g["id"] for g in gold}) == len(gold)
        and all(g["direct"] for g in gold)
        and [g["id"] for g in debits] == [c["gold_id"] for c in cards],
        "ambiguous costs",
    )
    basket = Counter(opening)
    returns, indirect = [], []
    for i, (card, step, fee) in enumerate(zip(cards, steps, debits)):
        give, take = card["give"], card["take"]
        offer, request = units(card["offered"], 1), units(card["requested"], 1)
        require(
            step["card_id"] == card["first_id"]
            and not step["counter_conflict"]
            and basket[give] >= offer
            and card["fee_units"] == request
            and card["appearance"][0] <= fee["at"]
            and fee["previous"] <= card["appearance"][1],
            "ambiguous terms or funding",
        )
        residual = units(card["counters"]["sell_badge"]["value"])
        points = [p for p in step["observations"] if p["asset"] == take]
        require(points, "missing proceeds sighting")
        if "buy_badge" in card["counters"]:
            payout = units(card["counters"]["buy_badge"]["value"], 1)
        else:
            require(not residual and i + 1 < len(cards) and not indirect, "unknown payout")
            indirect.append(_transit(cards, i, points, opening, closing))
            payout = indirect[-1]["required"]
        require(
            payout <= request and payout * offer >= (offer - residual) * request, "inconsistent with limit"
        )
        if i + 1 < len(cards) and cards[i + 1]["leg"] == card["leg"]:
            retry = cards[i + 1]
            credit = credits.pop(retry["preceding_credit_id"])
            require(credit["net"] * request == -fee["net"] * (request - payout), "unexplained credit")
            returns.append(_return(card, step, retry, steps[i + 1], credit, payout, residual))
        else:
            require(residual == 0, "unresolved residual")
        basket[give] -= offer - residual
        basket[take] += payout
        require(all(_minimum(p) <= basket[take] for p in points), "contrary stack")
    require(not credits and dict(basket) == closing, "different route balance")
    # A matching pre-existing stack alone is insufficient. Require a measured
    # rise, or a counter decline followed by the corresponding two stack totals.
    badges = step["badges"]["buy_badge"]
    progress_seen = any(m["role"] == "take" and m["increase"] > 0 for m in step["movements"])
    split = len(badges) > 1 and any(
        _count(p) == payout - badges[-1]["value"] and p["at"] < points[-1]["at"] for p in points
    )
    require(
        (progress_seen or split)
        and _count(points[-1]) == payout
        and (historical or after["bag"][take] >= payout),
        "final pickup not corroborated",
    )
    return dict(
        status="historical_comparison" if historical else "wallet_corroborated",
        settled=False,
        checked=bounds["checked"],
        prior_at=utc(prior["at"]) if prior else None,
        wallet_delta=bounds["delta"],
        net_gold_spent=-sum(g["net"] for g in gold),
        replacements=returns,
        indirect=indirect,
        final_stack_id=points[-1]["id"],
        stack_keys=sorted({p["source_key"] for s in steps for p in s["observations"]}),
    )
