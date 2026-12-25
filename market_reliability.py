"""Offline quote exposure. Compare frozen terms, never resize or submit an order."""
from collections import Counter
from fractions import Fraction
from math import isfinite, prod

import portfolio


def _bounds(row):
    """Exchange displays the larger side per unit, including on reciprocal books."""
    n, d, _ = row
    price = Fraction(n, d)
    half_tick = Fraction(1, 200)
    if price == 1:
        return 1 / (1 + half_tick), 1 + half_tick
    if price > 1:
        return price - half_tick, price + half_tick
    return 1 / (1 / price + half_tick), 1 / (1 / price - half_tick)


def depth_sensitivity(route, depth):
    """Discovery-only best-rate product, removing one distinct top price at a time.

    Continuous loop margins exclude funding, size, charges and settlement.
    A missing second level is unknown, never a zero or an inferred loss.
    """
    if len(route) < 3 or len(set(route)) != len(route):
        return {"unknown": "not a simple cycle"}
    rates, shocks, missing = [], [], []
    for edge in zip(route, route[1:] + route[:1]):
        levels = depth.get(edge)
        if not levels:
            return {"unknown": "missing leg", "edge": edge}
        prices = [Fraction(n, d) for n, d, _ in levels]
        best = prices[0]
        worse = next((price for price in prices if price < best), None)
        rates.append(best)
        if worse is None:
            missing.append(edge)
        else:
            shocks.append((worse / best, edge))
    product = prod(rates)
    result = dict(top_margin=float(product - 1))
    if missing:
        return dict(result, unknown="missing next distinct price", missing=missing)
    ratio, edge = min(shocks)
    stressed = product * ratio
    return dict(
        result,
        worst_margin=float(stressed - 1),
        sensitive_leg=edge,
        loses_edge=product > 1 and stressed <= 1,
    )


def inspect_order(order, depth):
    """Absolute stock uses take units. Cheaper competing offers use give units.

    A sweep can average through prices worse than the requested ratio. Compare
    it with strict limit coverage, preserving uncertainty around a displayed tie.
    """
    edge = order["give"], order["take"]
    offered, requested = order["offered"], order["requested"]
    if any(not isinstance(q, int) or isinstance(q, bool) or q <= 0 for q in (offered, requested)):
        raise ValueError("Expected positive whole quantities")
    bids, reverse = depth[edge], depth[edge[::-1]]
    for ladder in (bids, reverse):
        if not ladder or any(n <= 0 or d <= 0 or s <= 0 for n, d, s in ladder):
            raise ValueError("Missing or invalid level")
        if any(a * d < b * c for (a, b, _), (c, d, _) in zip(ladder, ladder[1:])):
            raise ValueError("Unordered depth")
    limit = Fraction(requested, offered)
    best = Fraction(*bids[0][:2])
    ask = 1 / Fraction(*reverse[0][:2])
    if best > ask:
        raise ValueError("Crossed book")
    qualified = [sum(r[2] for r in bids if _bounds(r)[i] >= limit) for i in (0, 1)]
    cheaper = sum(r[2] for r in reverse if _bounds(r)[0] > 1 / limit)
    tail = [r for r in bids if Fraction(*r[:2]) < best]
    _, shown = portfolio.fill(bids, offered)
    _, stressed = portfolio.fill(tail, offered)
    if shown < requested:
        assessment = "sweep_short"
    elif qualified[1] < requested:
        assessment = "below_limit_needed"
    elif qualified[0] < requested:
        assessment = "rounding_sensitive"
    else:
        assessment = "visible_cover"
    return dict(
        best=float(best),
        ask=float(ask),
        spread=float(2 * (ask - best) / (ask + best)),
        qualifying_shown=qualified,
        cheaper_shown=cheaper,
        sweep=shown,
        sweep_without_best=stressed,
        top_stock=sum(s for _, _, s in bids) - sum(s for _, _, s in tail),
        next_rate=tail[0][0] / tail[0][1] if tail else None,
        shortfall_without_best=max(0, requested - stressed),
        assessment=assessment,
    )


def review(orders, depth, captured_at, decision_at):
    """A per-leg inspection list. Times are UTC epoch seconds keyed by directed edge.

    Missing evidence and repeated pools stay unknown. Never credit identical
    depth to two separate postings or infer the feasibility of the whole route.
    """
    counts = Counter((o["give"], o["take"]) for o in orders)
    rows = []
    for i, order in enumerate(orders):
        edge = order["give"], order["take"]
        row = dict(
            index=i, give=edge[0], take=edge[1], offered=order["offered"], requested=order["requested"]
        )
        rows.append(row)
        if counts[edge] > 1:
            row["unknown"] = "shared pool"
            continue
        if edge not in captured_at or edge not in depth or edge[::-1] not in depth:
            row["unknown"] = "missing book or time"
            continue
        age = decision_at - captured_at[edge]
        if not isfinite(age) or age < 0:
            raise ValueError("Invalid observation time")
        row.update(age_s=age, **inspect_order(order, depth))

    def priority(row):
        if "unknown" in row:
            return 0, 0, 0
        # Among covered legs, check single-level dependencies first, then
        # prefer the smallest stock cushion. This is a research ordering only.
        tier = {"sweep_short": 1, "below_limit_needed": 2, "rounding_sensitive": 3, "visible_cover": 3}[
            row["assessment"]
        ]
        if tier == 3 and not row["shortfall_without_best"]:
            tier += 1
        return tier, row["qualifying_shown"][1] / row["requested"], -row["age_s"]

    return dict(legs=rows, inspect_first=[r["index"] for r in sorted(rows, key=priority)])
