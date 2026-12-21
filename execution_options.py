"""Price-limit comparisons. All figures are conditional on fills, never signals."""
from collections import Counter
from fractions import Fraction

import portfolio
from portfolio import external


def single_limit(rows, available, used=0, target=None):
    """Max output covered by one posted ratio, then minimum input for it.

    For each possible marginal price p, both floor(input * p) and the
    cumulative output at p or better bound the request. The cheapest offer
    qualifying for that prefix is ceil(request / p). Rows are best first.
    Aggregate stock cannot establish counterparty lots or priority.
    """
    paid = got = 0
    stock = -used
    for num, den, size in rows:
        stock += size
        amount = min(stock, available * num // den)
        if target is not None:
            amount = min(amount, target)
        if amount > got:
            paid, got = (amount * den + num - 1) // num, amount
            if amount == target:
                break
    return paid, got


class LimitExchange(portfolio.Exchange):
    """Rebuild funding, bridge and cycle quantities together under single limits."""

    fill = staticmethod(single_limit)


def support(depth, orders):
    """Output stock, assuming previous requests consumed best stock first."""
    used = Counter()
    result = []
    for order in orders:
        edge = order["give"], order["take"]
        a, b = order["offered"], order["requested"]
        rows = depth[edge]
        top_n, top_d, _ = rows[0]
        eligible = sum(s for n, d, s in rows if a * n >= b * d)
        top = sum(s for n, d, s in rows if n * top_d == d * top_n)
        room = max(0, eligible - used[edge])
        # Shock to this order after prior reservations. Equal-price rows
        # disappear together. Do not subtract earlier consumption twice.
        lower = max(0, eligible - max(used[edge], top))
        result.append(
            dict(
                stock=room,
                margin=room - b,
                without_top=lower,
                sweep_output=portfolio.fill(rows, a, used[edge])[1],
                max_request=single_limit(rows, a, used[edge])[1],
                request_without_top=single_limit(rows, a, max(used[edge], top))[1],
            )
        )
        used[edge] += b
    return result


def frontier(market, paths, selected=None):
    """Best increasing profit at successive gross gold breakpoints, before dedup."""
    if not isinstance(market, LimitExchange):
        raise ValueError("Use single-limit sizing for this comparison")
    if selected:
        # _refresh_paths reconstructs this rotation even outside discovery coverage.
        paths = []
    by_cost = {}
    for row in market.candidates(paths, selected=selected):
        orders = row["orders"]
        if selected and (
            row["funding_orders"] != selected.get("funding", 0)
            or [[o["give"], o["take"]] for o in orders] != selected["legs"]
        ):
            continue
        cost = row["gold_cost"]
        old = by_cost.get(cost)
        if old is None or (row["profit_benchmark"], -len(orders)) > (
            old["profit_benchmark"],
            -len(old["orders"]),
        ):
            by_cost[cost] = row
    curve = []
    for cost in sorted(by_cost):
        row = by_cost[cost]
        if not curve or row["profit_benchmark"] > curve[-1]["profit_benchmark"]:
            curve.append(row)
    return curve


def highlights(curve, market):
    """No thresholds. Balanced maximizes the worse fraction of the two leaders."""
    if not curve:
        return []
    efficient = max(curve, key=lambda r: r["efficiency"])
    largest = curve[-1]
    balanced = max(
        curve,
        key=lambda r: min(
            r["efficiency"] / efficient["efficiency"], r["profit_benchmark"] / largest["profit_benchmark"]
        ),
    )
    result = {}
    for label, row in (("efficiency", efficient), ("balanced", balanced), ("profit", largest)):
        cost = row["gold_cost"]
        if cost not in result:
            orders = row["orders"]
            capital = portfolio.mark(external(orders), market.rates)
            result[cost] = dict(
                objectives=[],
                terms=orders,
                depth=support(market.depth, orders),
                gold=cost,
                profit_div=row["profit_benchmark"],
                div_per_million=row["efficiency"],
                capital_div=capital,
                return_on_capital=row["profit_benchmark"] / capital,
                funding_orders=row["funding_orders"],
                funding_gold=row["funding_gold"],
                funding_change=row["funding_change"],
                delta=row["surplus"],
                portfolio_change=row["portfolio_change"],
            )
        result[cost]["objectives"].append(label)
    return list(result.values())


def price_exposure(market, orders):
    """Remove each best price in turn and reprice that order only.

    Keep later quantities fixed to expose any extra float needed to complete
    them. These are changes to portfolio value, not new arbitrage forecasts.
    """
    initial = Counter(external(orders))
    shocks = []
    for index, order in enumerate(orders):
        edge = order["give"], order["take"]
        depth = market.depth.copy()
        n, d, _ = depth[edge][0]
        depth[edge] = tuple(row for row in depth[edge] if row[0] * d != n * row[1])
        prior = sum(o["requested"] for o in orders[:index] if (o["give"], o["take"]) == edge)
        a, b = order["offered"], order["requested"]
        lower = single_limit(depth[edge], a, prior, b)[1]
        scenario = dict(requested=lower, covered=False)
        shocks.append(scenario)
        if not lower:
            continue
        revised = orders.copy()
        revised[index] = market.order(*edge, (a, lower))
        if any(p["margin"] < 0 for p in support(depth, revised)):
            continue
        required = Counter(external(revised))
        scenario.update(
            extra_units=dict(required - initial),
            available=all(v <= market.wallet.get(k, 0) for k, v in required.items()),
            covered=True,
            gold=sum(o["fee"] for o in revised),
            delta=portfolio.net(revised),
            portfolio_change=portfolio.mark(portfolio.net(revised), market.rates),
        )
    return shocks


def review(market, paths, plan, winner):
    """Advisory data separate from the original plan and actionable refresh."""
    forecasts = [winner["orders"]] if winner else plan.get("previews", [])
    result = dict(
        version=1, modeled_only=True, original_depth=[support(market.depth, o) for o in forecasts]
    )
    if plan["mode"] == "refresh" and winner and plan["selected"]:
        curve = frontier(market, paths, plan["selected"])
        result.update(
            breakpoints=len(curve),
            alternatives=highlights(curve, market),
            price_exposure=price_exposure(market, winner["orders"]),
        )
    return result


def _whole(n):
    return isinstance(n, int) and not isinstance(n, bool)


def editor_check(expected, observed, displayed_rate=None):
    """Compare actual editor terms and a displayed output/input price, if known."""
    fields = ("give", "take", "offered", "requested", "fee")
    changed = [k for k in fields if expected[k] != observed.get(k)]
    price = None
    if (
        displayed_rate is not None
        and not {"give", "take"}.intersection(changed)
        and all(_whole(observed.get(k)) and observed[k] > 0 for k in ("offered", "requested"))
    ):
        price = Fraction(observed["requested"], observed["offered"]) > Fraction(str(displayed_rate))
    return dict(changed=changed, above_display=price)


def exit_options(market, change, sunk_gold, source, target, *, state, sizes, requests=(), close=None):
    """Compare mutually exclusive recovery scenarios at one fresh, collected snapshot.

    market.wallet and market.gold are free balances NOW. change is the signed
    portfolio change since entry, including any funding. No implicit return
    of inventory, gold or unclaimed proceeds. close=(asset, quantity) models
    a final purchase from target, including use of owned float if needed.
    """
    if state == "listed":
        return dict(actions=["wait", "cancel_then_confirm_collection"], scenarios=[])
    if state == "terminal":
        return dict(actions=["collect_then_recheck"], scenarios=[])
    if state != "collected" or not isinstance(market, LimitExchange):
        raise ValueError("Need confirmed free balances and a single-limit snapshot")
    sizes, requests = tuple(sizes), tuple(requests)
    if (
        not _whole(sunk_gold)
        or sunk_gold < 0
        or source == target
        or any(not _whole(n) or n <= 0 for n in (*sizes, *requests))
    ):
        raise ValueError("Check quantities and sunk costs")
    if close and (close[0] == target or not _whole(close[1]) or close[1] <= 0):
        raise ValueError("Invalid closing purchase")

    # Hold residual inventory, sell some/all directly, or use an observed bridge.
    def sales():
        yield []
        for n in sizes:
            if n > market.wallet.get(source, 0):
                continue
            for route in market.conversions(source, target):
                sale = market.convert(route, n, {})
                if sale:
                    yield sale
            if (source, target) in market.depth:
                for amount in requests:
                    yield [market.order(source, target, (n, amount))]

    scenarios, seen = [], set()
    for orders in sales():
        key = tuple((o["give"], o["take"], o["offered"], o["requested"]) for o in orders)
        if key in seen:
            continue
        seen.add(key)
        if close:
            asset, quantity = close
            rows = market.depth.get((target, asset), ())
            # A simple sale route ends at target. It cannot have consumed
            # target -> asset on the way there.
            cash = market.wallet.get(target, 0) + portfolio.net(orders).get(target, 0)
            purchase = single_limit(rows, cash, target=quantity)
            if purchase[1] != quantity:
                continue
            orders.append(market.order(target, asset, purchase))
        future = sum(o["fee"] for o in orders)
        if future > market.gold:
            continue
        delta = Counter(change)
        delta.update(portfolio.net(orders))
        value = portfolio.mark(delta, market.rates)
        stock = support(market.depth, orders)
        scenarios.append(
            dict(
                terms=orders,
                depth=stock,
                covered=all(d["margin"] >= 0 for d in stock),
                required=external(orders),
                delta={k: v for k, v in delta.items() if v},
                additional_gold=future,
                total_gold=sunk_gold + future,
                additional_div=portfolio.mark(portfolio.net(orders), market.rates),
                portfolio_change=value,
                div_per_million=value * 1e6 / (sunk_gold + future) if sunk_gold + future else None,
            )
        )
    return dict(actions=["hold", "compare_exits"], scenarios=scenarios)
