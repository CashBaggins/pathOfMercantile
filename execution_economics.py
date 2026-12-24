"""Offline, conditional execution comparisons. No live selection or probability model."""
from collections import Counter
from dataclasses import dataclass
from heapq import heappop, heappush
from math import fsum, gcd, isfinite, isqrt

import execution_options as options
import market_reliability
import portfolio
from execution_costs import settlement
from execution_evidence import elapsed, units, utc


def _whole_order(order, fees):
    units(order["offered"], 1)
    quantity = units(order["requested"], 1)
    if order["give"] == order["take"] or units(order["fee"], 1) != quantity * units(
        fees[order["take"]], 1
    ):
        raise ValueError("Check order or output fee")


def capacity(wallet, gold, orders, fees, *, reserve_gold=0):
    """Use already-free units. Earlier proceeds must be collected before later steps."""
    orders = list(orders)
    if not orders:
        raise ValueError("Missing orders")
    for order in orders:
        _whole_order(order, fees)
    required = portfolio.external(orders)
    short = Counter(required) - Counter({k: units(v) for k, v in wallet.items()})
    gross = sum(o["fee"] for o in orders)
    after = units(gold) - units(reserve_gold) - gross
    return dict(
        required=required,
        missing=dict(short),
        gross=gross,
        gold_after=after,
        affordable=not short and after >= 0,
    )


def _lot_limits(offered, ceiling):
    """Highest request at or below the ceiling for each possible exact lot size.

    For d equal lots, both sides must divide by d. A result can simplify
    further. Include those results once, without scoring the denominator.
    """
    for n in range(1, isqrt(offered) + 1):
        if offered % n == 0:
            for d in (n, offered // n):
                if d <= ceiling:
                    yield ceiling // d * d


def neighbors(market, forecast, index, *, offers=(), requests=()):
    """Hold the rest of one forecast fixed. Include each visible price boundary ±1.

    This is a sensitivity grid, including awkward, unprofitable and unsupported
    variants. Never substitute the terms into a live forecast. 'offers' supplies
    any other input quantities to explore. Prices use integer take units.
    """
    original = forecast["orders"]
    funding = units(forecast.get("funding_orders", 0))
    if not funding <= index < len(original):
        raise ValueError("Choose a cycle order after funding")
    for order in original:
        _whole_order(order, market.fees)
    leg = original[index]
    x, y = leg["give"], leg["take"]
    requests = {units(q, 1) for q in requests}
    for a in sorted({leg["offered"], *(units(q, 1) for q in offers)}):
        bounds = {a * n // d for n, d, _ in market.depth[x, y]}
        target = a * leg["requested"] // leg["offered"]
        bounds.add(target)
        grid = requests | {q + offset for q in bounds for offset in (-1, 0, 1) if q + offset > 0}
        grid.update(_lot_limits(a, target))
        for b in sorted(grid, reverse=True):
            orders = [o.copy() for o in original]
            orders[index] = market.order(x, y, (a, b))
            yield _comparison(market, orders, index, funding)


def _comparison(market, orders, index, funding):
    budget = capacity(market.wallet, market.gold, orders, market.fees)
    depth = options.support(market.depth, orders)
    changes = portfolio.net(orders)
    value = portfolio.mark(changes, market.rates)
    prep = portfolio.mark(portfolio.net(orders[:funding]), market.rates)
    cycle = portfolio.mark(portfolio.net(orders[funding:]), market.rates)
    # Preserve negative scenarios and separate favorable conversion marks.
    surplus = min(value - market.direct_premium(changes), cycle + min(0, prep))
    used = Counter()
    profile = []
    for o, stock in zip(orders, depth):
        edge = o["give"], o["take"]
        row = market_reliability.inspect_order(o, market.depth)
        low, high = [max(0, n - used[edge]) for n in row["qualifying_shown"]]
        profile.append(dict(**stock, low=low, high=high))
        used[edge] += o["requested"]
    shown = all(p["margin"] >= 0 for p in profile)
    low_cover = all(p["low"] >= o["requested"] for p, o in zip(profile, orders))
    sweep = all(p["sweep_output"] >= o["requested"] for p, o in zip(profile, orders))
    leg = orders[index]
    a, b = leg["offered"], leg["requested"]
    divisor = gcd(a, b)
    return dict(
        terms=orders,
        offered=a,
        requested=b,
        lot_in=a // divisor,
        lot_out=b // divisor,
        leg=profile[index],
        displayed_cover=shown,
        lower_bound_cover=low_cover,
        sweep_cover=sweep,
        all_legs=profile,
        capacity=budget,
        delta=changes,
        portfolio_div=value,
        funding_div=prep,
        trading_div=surplus,
        visible_trading_div=surplus if budget["affordable"] and shown and sweep else None,
        div_per_million=surplus * 1e6 / budget["gross"],
        capital_div=portfolio.mark(budget["required"], market.rates),
    )


def resource_history(replay, rates, wallet, gold, *, mistakes=()):
    """Retrospective free balances from a corroborated replay, never a decision input.

    Wallet already excludes other commitments. Integrate positive deficits in
    original units until the last economic movement. New assets are separately
    available after pickup. A deficit can represent conversion, not just escrow.
    """
    report = settlement(replay, rates, mistakes=mistakes, include_movements=True)
    cash = Counter({asset: units(n) for asset, n in wallet.items()})
    balance = units(gold)
    last = utc(replay["bounds"]["start"])
    hours = 0.0
    states = []
    for at, movement, asset, quantity in report.pop("movements"):
        hours += elapsed(last, at) * portfolio.mark(Counter(wallet) - cash, rates) / 3600
        balance += movement
        if asset:
            cash[asset] += quantity
        if balance < 0 or (asset and cash[asset] < 0):
            raise ValueError("Settlement requires additional free units or gold")
        last = at
        states.append(dict(at=at, wallet=dict(+cash), gold=balance))
    report.update(
        states=states, capital_hours=hours, capital_div=portfolio.mark(report["outside_units"], rates)
    )
    return report


@dataclass(frozen=True)
class Outcome:
    """One complete outcome or explicit scenario, in a common valuation convention.

    Gold credits are observed receipts. An unresolved attempt has no Outcome.
    An unsuccessful attempt can have a loss and still be fully accounted for.
    """

    div: float
    gross: int
    credits: int = 0
    postings: int | None = None
    active_s: float | None = None
    capital_div: float | None = None
    capital_hours: float | None = None

    def __post_init__(self):
        if not isfinite(self.div) or units(self.credits) > units(self.gross):
            raise ValueError("Invalid result or gold credit")
        if self.postings is not None:
            units(self.postings)
        for n in (self.active_s, self.capital_div, self.capital_hours):
            if n is not None and (not isfinite(n) or n < 0):
                raise ValueError("Invalid exposure")

    @property
    def gold(self):
        return self.gross - self.credits


def series(outcomes, *, weights=None):
    """Totals for repetitions, or scenarios with explicit nonnegative weights.

    Equal counts describe supplied records only. Passing probabilities summing
    to one gives a conditional per-attempt expectation. No missing imputation.
    """
    rows = list(outcomes)
    weights = list(weights) if weights is not None else [1] * len(rows)
    if len(rows) != len(weights) or any(not isfinite(w) or w < 0 for w in weights):
        raise ValueError("Invalid scenario weights")
    pairs = [(o, w) for o, w in zip(rows, weights) if w]
    if not pairs or any(not isinstance(o, Outcome) for o, _ in pairs):
        raise ValueError("Need complete outcomes")

    def total(name):
        if any(getattr(o, name) is None for o, _ in pairs):
            return None
        return fsum(getattr(o, name) * w for o, w in pairs)

    count = fsum(weights)
    profit, gold = total("div"), total("gold")
    hours, active = total("capital_hours"), total("active_s")
    return dict(
        weight=count,
        div=profit,
        div_per_attempt=profit / count,
        gross=total("gross"),
        credits=total("credits"),
        gold=gold,
        div_per_million=profit * 1e6 / gold if gold else None,
        worst_div=min(o.div for o, _ in pairs),
        loss_share=fsum(w for o, w in pairs if o.div < 0) / count,
        downside_div=fsum(min(0, o.div) * w for o, w in pairs),
        postings=total("postings"),
        capital_deployed_div=total("capital_div"),
        active_s=active,
        capital_hours=hours,
        div_per_active_hour=profit * 3600 / active if active else None,
        return_per_capital_hour=profit / hours if hours else None,
    )


def break_even(success, recovery, comparator):
    """Mix rich success and rich recovery against a specified fixed comparator.

    For gold efficiency compare ratios of totals. The condition is linear
    in the success share after multiplying by positive denominators.
    """

    def crossing(fail_gap, win_gap):
        if fail_gap == win_gap:
            return dict(condition="all" if win_gap > 0 else "tie" if win_gap == 0 else "none")
        if min(fail_gap, win_gap) > 0:
            return dict(condition="all")
        if max(fail_gap, win_gap) < 0:
            return dict(condition="none")
        return dict(
            condition="above" if win_gap > fail_gap else "below", share=-fail_gap / (win_gap - fail_gap)
        )

    profit = crossing(recovery.div - comparator.div, success.div - comparator.div)
    efficiency = None
    if min(success.gold, recovery.gold, comparator.gold) > 0:

        def gap(o):
            return o.div * comparator.gold - comparator.div * o.gold

        efficiency = crossing(gap(recovery), gap(success))
    return dict(profit=profit, div_per_million=efficiency)


def paired_cases(cases):
    """Compare two policies facing the same opportunities, including shared misses.

    Each case is (explicit weight, outcome A, outcome B). The weights can be
    counts, stress probabilities or time-matched samples. Never infer them from
    the size of the book. Unresolved attempts require explicit sensitivity cases.
    """
    weights, left, right = zip(*cases)
    a = series(left, weights=weights)
    b = series(right, weights=weights)
    difference = {}
    for key in (
        "div",
        "div_per_attempt",
        "gold",
        "div_per_million",
        "capital_hours",
        "active_s",
        "postings",
        "downside_div",
    ):
        difference[key] = a[key] - b[key] if a[key] is not None and b[key] is not None else None
    return dict(left=a, right=b, difference=difference)


@dataclass(frozen=True)
class Trial:
    """One caller-supplied, independently available scenario, with time in seconds.

    Reserve required start units and gross fees until release. The resulting
    wallet delta includes every recovery. Never schedule two mutually exclusive
    alternatives to the same opportunity together.
    """

    key: str
    start: float
    release: float
    required: dict
    delta: dict
    gross: int
    postings: int
    active_s: float | None = None


def schedule(trials, wallet, gold, rates):
    """Conditional serial/overlapping attempts with no anticipated credit or drops.

    Uses a common frozen valuation and the supplied opportunity order. This
    conservative scenario holds all outside inputs to final collection. Use the
    observed movement history instead when actual partial pickups are known.
    """
    cash = Counter({k: units(v) for k, v in wallet.items()})
    remaining = units(gold)
    if any(not isfinite(rate) or rate <= 0 for rate in rates.values()):
        raise ValueError("Invalid portfolio mark")
    # Unquoted idle holdings remain in the wallet. Do not invent a turnover
    # denominator from an incomplete mark or permit an unpriced trade.
    initial = portfolio.mark(cash, rates) if all(k in rates for k in +cash) else None
    pending, taken, blocked, outcomes = [], [], [], []
    seen = set()
    last = 0

    def collect(at):
        while pending and pending[0][0] <= at:
            _, _, release = heappop(pending)
            cash.update(release)

    for t in trials:
        if (
            not t.key
            or t.key in seen
            or not isfinite(t.start)
            or not isfinite(t.release)
            or not last <= t.start < t.release
            or not t.required
            or (t.active_s is not None and t.active_s > t.release - t.start)
        ):
            raise ValueError("Invalid or out-of-order trial")
        seen.add(t.key)
        last = t.start
        collect(last)
        required = Counter({k: units(v, 1) for k, v in t.required.items()})
        if (required.keys() | t.delta.keys()) - rates.keys():
            raise ValueError("Missing trade mark")
        release = required.copy()
        for k, v in t.delta.items():
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError("Invalid unit change")
            release[k] += v
            units(release[k])
        amount = portfolio.mark(required, rates)
        outcome = Outcome(
            portfolio.mark(t.delta, rates),
            t.gross,
            postings=units(t.postings, 1),
            active_s=t.active_s,
            capital_div=amount,
            capital_hours=amount * (t.release - t.start) / 3600,
        )
        if required - cash or remaining < t.gross:
            blocked.append(
                dict(key=t.key, missing=dict(required - cash), gold_short=max(0, t.gross - remaining))
            )
            continue
        cash.subtract(required)
        remaining -= t.gross
        heappush(pending, (t.release, len(seen), release))
        outcomes.append(outcome)
        taken.append(t.key)
    collect(float("inf"))
    totals = series(outcomes) if outcomes else None
    return dict(
        taken=taken,
        blocked=blocked,
        wallet=dict(+cash),
        gold=remaining,
        totals=totals,
        turnover=totals["capital_deployed_div"] / initial if totals and initial else None,
    )
