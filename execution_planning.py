"""Plan whole, visibly supported postings. No order placement or live I/O."""
from collections import Counter
from functools import lru_cache
from math import gcd

import execution_economics as economics
import execution_options as options
import market_reliability
import portfolio
import scan_planner as planner


VERSION = 2


def validate(market, request, partial):
    """A supported order requires an intact two-sided book for each pair."""
    if not partial and market.buy_edges != set(map(tuple, request["pairs"])):
        raise ValueError("Different markets from scan request")
    for x, y in market.buy_edges:
        bids, asks = market.depth.get((x, y)), market.depth.get((y, x))
        if not bids or not asks:
            raise ValueError("Missing two-sided execution evidence")
        if bids[0][0] * asks[0][0] > bids[0][1] * asks[0][1]:
            raise ValueError("Crossed market")
        for side in (bids, asks):
            if any(n * b < a * d for (n, d, _), (a, b, _) in zip(side, side[1:])):
                raise ValueError("Unordered market")
    selected = request.get("selected")
    if request["mode"] == "refresh" and (
        not selected or not planner.dependencies(selected) <= planner.normalize(request["pairs"])
    ):
        raise ValueError("Missing refresh depth or selection")


def postable(rows, available, used=0, target=None):
    """Require both a single qualifying limit and enough whole output by level."""
    cost, amount = options.single_limit(rows, available, used, target)
    if not amount:
        return 0, 0
    # A single prefix can bridge fractional units across counterparties.
    # Recheck per-level rounding, including at the minimum offered amount.
    paid, got = portfolio.fill(rows, available, used, amount)
    if got < amount:
        cost, _ = options.single_limit(rows, available, used, got)
    return max(cost, paid), got


def materials(delta):
    return {k: n for k, n in delta.items() if n > 0 and k not in planner.ANCHORS}


def supported_value(row, market):
    """Separate gains in materials from the supported liquid trading estimate.

    A retained material is still in the unit ledger. Give it no cash credit
    until an exit is actually part of the route. All depleted assets still
    count at their decision marks. Cap income by the existing attribution.
    """
    residue = materials(row["surplus"])
    if not residue:
        return row["profit_benchmark"]
    liquid = {k: n for k, n in row["surplus"].items() if k not in residue}
    return min(
        row["profit_benchmark"], portfolio.mark(liquid, market.rates) - market.direct_premium(liquid)
    )


def matches(row, selected):
    return (
        row["funding_orders"] == selected.get("funding", 0)
        and [e["have"] for e in row["path"]] == selected["route"]
        and [[o["give"], o["take"]] for o in row["orders"]] == selected["legs"]
    )


class PostedExchange(options.LimitExchange):
    """Same wallet and funding search as the planner, with executable size curves."""

    def __init__(self, books, rates, fees, wallet, gold):
        super().__init__(books, rates, fees, wallet, gold)
        # Local to one immutable book. Many funding permutations ask for the
        # same fill. No cached prices survive into another decision.
        self.fill = lru_cache(maxsize=16384)(postable)
        self.focus = {}
        self.inventory_only = {}
        self._clean_cycle = lru_cache(maxsize=128)(self._base_cycle)
        self.stats["inventory_only"] = 0

    def _funding(self, start, missing, preferred=()):
        solutions = super()._funding(start, missing, preferred)
        if start not in planner.ANCHORS or not missing:
            return solutions
        extra = []
        for orders, used in solutions:
            # The last seller may have to give a whole unit for a fraction
            # of its buying power. Compare the full request at the same cost
            # in input units. Reserve its full depth and recompute the loop.
            last = orders[-1]
            edge = last["give"], start
            target = last["requested"]
            paid, got = self.fill(self.depth[edge], last["offered"], used[edge] - target)
            if got > target:
                updated = used.copy()
                updated[edge] += got - target
                extra.append((orders[:-1] + [self.order(*edge, (paid, got))], updated))
        return solutions + extra

    def _base_cycle(self, edges, stake):
        return self._orders(edges, stake, {})

    def cycle(self, edges, stake, used, closing_credit=0):
        # A stake is evaluated against many funding plans. Rebuild only
        # when the funding actually consumed a book on this rotation.
        if not closing_credit and (not used or not any(edge in used for edge in edges)):
            return self._clean_cycle(tuple(edges), stake)
        return self._orders(edges, stake, used, closing_credit)

    def _orders(self, edges, stake, used, closing_credit=0):
        orders = super().cycle(edges, stake, used, closing_credit)
        # If a later whole-unit conversion leaves material behind, also
        # right-size its purchase. First-leg quantities already have their
        # own stake and funding search. Never reduce a downstream input.
        for i in range(len(orders) - 2, 0, -1):
            x, y = edges[i]
            need = orders[i + 1]["offered"]
            if y in planner.ANCHORS or orders[i]["requested"] <= need:
                continue
            revised = self.fill(self.depth[x, y], orders[i]["offered"], used.get((x, y), 0), need)
            if revised[1] == need:
                orders[i] = self.order(x, y, revised)
        return orders

    def evaluate(self, path, edges, stake, funding, cycle, gross):
        row = super().evaluate(path, edges, stake, funding, cycle, gross)
        if row is None:
            return
        value = supported_value(row, self)
        if value <= 1e-12:
            self.stats["inventory_only"] += 1
            # Preserve the strongest marked-only alternative per shape for
            # review. Partial discovery applies its own dependency check.
            key = (tuple(edges), len(funding), tuple((o["give"], o["take"]) for o in row["orders"]))
            old = self.inventory_only.get(key)
            if not old or row["efficiency"] > old["efficiency"]:
                self.inventory_only[key] = row
            return
        row["marked_trading_div"] = row["profit_benchmark"]
        row["profit_benchmark"] = value
        row["efficiency"] = value * 1e6 / row["gold_cost"]
        row["composition_change"] = row["portfolio_change"] - value
        return row

    def candidates(self, paths, progress=lambda *_: None, *, selected=None):
        self.focus.clear()
        self.inventory_only.clear()
        for row in super().candidates(paths, progress, selected=selected):
            if selected and matches(row, selected):
                cost = row["gold_cost"]
                old = self.focus.get(cost)
                if old is None or row["profit_benchmark"] > old["profit_benchmark"]:
                    self.focus[cost] = row
            yield row

    def curve(self):
        curve = []
        for _, row in sorted(self.focus.items()):
            if not curve or row["profit_benchmark"] > curve[-1]["profit_benchmark"]:
                curve.append(row)
        return curve


def split_sweep(depth, orders):
    """Allocate each sweep to physical levels in sequence, rounding per level.

    Only the exact same total input and output can reuse the sweep's downstream
    calculation. A change to either requires replanning the complete route.
    """
    postings, parents, used = [], [], Counter()
    profile = options.support(depth, orders)
    for index, o in enumerate(orders):
        edge = o["give"], o["take"]
        if profile[index]["margin"] >= 0:
            postings.append(o)
            parents.append(index)
            used[edge] += o["requested"]
            continue
        skip = used[edge]
        money, need = o["offered"], o["requested"]
        for n, d, stock in depth[edge]:
            if skip >= stock:
                skip -= stock
                continue
            amount = min(need, stock - skip, money * n // d)
            skip = 0
            if not amount:
                break
            paid = (amount * d + n - 1) // n
            postings.append(
                dict(o, offered=paid, requested=amount, fee=amount * (o["fee"] // o["requested"]))
            )
            parents.append(index)
            used[edge] += amount
            money -= paid
            need -= amount
            if not need:
                break
        if need or money:
            raise ValueError("Cannot reproduce the modeled sweep")
    return postings, parents


def liquidation(market, orders, residue, gold):
    """One direct exit per material, best supported anchor amount after the plan.

    A diagnostic only. Never use a hypothetical sale to make a plan affordable.
    """
    used = Counter()
    for o in orders:
        used[o["give"], o["take"]] += o["requested"]
    choices = []
    for x, amount in residue.items():
        exits = []
        for y in planner.ANCHORS:
            edge = x, y
            if edge not in market.depth:
                continue
            paid, got = market.fill(market.depth[edge], amount, used[edge], gold // market.fees[y])
            if got:
                exits.append(market.order(x, y, (paid, got)))
        if exits:
            sale = max(exits, key=lambda o: (o["requested"] * market.rates[o["take"]], -o["fee"]))
            choices.append(sale)
            gold -= sale["fee"]
    remaining = {**residue}
    for o in choices:
        remaining[o["give"]] -= o["offered"]
    return dict(
        orders=choices,
        gross_gold=sum(o["fee"] for o in choices),
        proceeds_div=sum(o["requested"] * market.rates[o["take"]] for o in choices),
        unsold=dict(+Counter(remaining)),
    )


def describe(market, row, *, terms=None, parents=None):
    """Independent final check. The caller alone assigns recommendation status."""
    terms = terms or row["orders"]
    budget = economics.capacity(market.wallet, market.gold, terms, market.fees)
    profile = options.support(market.depth, terms)
    if (
        not budget["affordable"]
        or budget["gross"] != row["gold_cost"]
        or portfolio.net(terms) != row["surplus"]
    ):
        raise ValueError("Plan changed during execution assessment")
    used = Counter()
    for order, point in zip(terms, profile):
        a, b = order["offered"], order["requested"]
        edge = order["give"], order["take"]
        if point["margin"] < 0 or point["sweep_output"] < b:
            raise ValueError("Insufficient single-order depth")
        risk = market_reliability.inspect_order(order, market.depth)
        low, high = (max(0, v - used[edge]) for v in risk["qualifying_shown"])
        used[edge] += b
        lot = gcd(a, b)
        point.update(
            lot_in=a // lot,
            lot_out=b // lot,
            low=low,
            high=high,
            rounding_sensitive=low < b,
            needs_best=point["without_top"] < b,
            repost_fee=order["fee"],
        )
    retained = materials(row["surplus"])
    sale = liquidation(market, terms, retained, budget["gold_after"])
    marked = portfolio.mark(retained, market.rates)
    trading = supported_value(row, market)
    capital = portfolio.mark(budget["required"], market.rates)
    return dict(
        terms=terms,
        parent_indices=parents,
        depth=profile,
        postings=len(terms),
        gross_gold=budget["gross"],
        required=budget["required"],
        capital_div=capital,
        funding_orders=row["funding_orders"]
        if parents is None
        else sum(p < row["funding_orders"] for p in parents),
        funding_gold=row["funding_gold"],
        funding_div=row["funding_change"],
        cycle_div=row["trading_surplus"],
        sale_premium_div=row["sale_premium"],
        delta=row["surplus"],
        retained=retained,
        retained_div=marked,
        liquidation=sale,
        liquid_mark_div=row["portfolio_change"] - marked,
        liquid_after_exit_div=row["portfolio_change"] - marked + sale["proceeds_div"],
        portfolio_div=row["portfolio_change"],
        composition_div=row["portfolio_change"] - trading,
        marked_trading_div=row.get("marked_trading_div", row["profit_benchmark"]),
        trading_div=trading,
        div_per_million=trading * 1e6 / budget["gross"],
        return_on_capital=trading / capital,
        supported=True,
        comparison_only=True,
    )


def _split_comparison(sweep, market, candidate):
    """Re-size just this shape on the sweep curve, then expose its actual posts.

    Separate from matching. The old completed sweep must be reproducible
    exactly, including funding and the sequence of depleted book levels.
    """
    best = None
    for row in sweep.candidates([], selected=candidate):
        if not matches(row, candidate):
            continue
        key = "profit_benchmark" if candidate.get("preference") == "profit" else "efficiency"
        if best is None or (row[key], -row["gold_cost"]) > (best[key], -best["gold_cost"]):
            best = row
    if not best:
        return None
    old = best["orders"]
    original = options.support(market.depth, old)
    if all(p["margin"] >= 0 for p in original):
        return None
    terms, parents = split_sweep(market.depth, old)
    return dict(
        source=candidate,
        blended=old,
        blended_depth=original,
        comparison_only=True,
        split=describe(market, best, terms=terms, parents=parents),
    )


def _replan(stressed, selected):
    ranked = stressed.search([], selected=selected)
    choices = [r for r in ranked if matches(r, selected)]
    if not choices:
        return None
    if selected.get("preference") == "profit":
        return max(choices, key=lambda r: (r["profit_benchmark"], -r["gold_cost"]))
    return choices[0]


def _rounding(books, market, candidate, detail):
    """One joint adverse-tick sensitivity. Keep original marks and fees."""
    affected = sorted(
        {
            (order["give"], order["take"])
            for order, point in zip(detail["terms"], detail["depth"])
            if point["rounding_sensitive"]
        }
    )
    if not affected:
        return None
    stressed = PostedExchange(books, market.rates, market.fees, market.wallet, market.gold)
    for edge in affected:
        rows = []
        for row in market.depth[edge]:
            low, _ = market_reliability._bounds(row)
            rows.append((low.numerator, low.denominator, row[2]))
        stressed.depth[edge] = tuple(rows)
    best = _replan(stressed, candidate)
    if best:
        profile = options.support(market.depth, best["orders"])
        if any(
            point["margin"] < 0 or point["sweep_output"] < o["requested"]
            for point, o in zip(profile, best["orders"])
        ):
            best = None
    # Inspect the resulting orders on the original display. Applying the
    # interval to an already shifted price would move the goalposts twice.
    return dict(
        edges=[list(e) for e in affected],
        comparison_only=True,
        alternative=describe(market, best) if best else None,
    )


def _stress(books, market, winner, selected):
    """Re-solve the selected order shape after losing each necessary best price."""
    seen, used = set(), Counter()
    for order in winner["orders"]:
        x, y = order["give"], order["take"]
        if (x, y) in seen:
            continue
        n, d, _ = market.depth[x, y][0]
        rest = tuple(r for r in market.depth[x, y] if r[0] * d != r[1] * n)
        _, got = market.fill(rest, order["offered"], used[x, y], order["requested"])
        if got == order["requested"]:
            used[x, y] += got
            continue
        seen.add((x, y))
        alternative = None
        if rest:
            stressed = PostedExchange(books, market.rates, market.fees, market.wallet, market.gold)
            stressed.depth[x, y] = rest
            best = _replan(stressed, selected)
            if best:
                alternative = describe(stressed, best)
        yield dict(edge=[x, y], comparison_only=True, alternative=alternative)


def retain_resize(request, ranked, plan):
    """Keep a simpler rotation eligible for the desk’s normal recheck gate.

    The desk only accepts choices in the prior candidate list. Preserve the
    efficiency and maximum-profit suggestions, then prefer a new way to fund
    this particular rotation in the last existing slot.
    """
    if request["mode"] != "refresh" or not ranked:
        return
    same_route = min(
        (r for r in ranked if [e["have"] for e in r["path"]] == request["selected"]["route"]),
        key=lambda r: (r["funding_orders"], -r["efficiency"]),
        default=None,
    )
    if not same_route:
        return
    previews = plan["previews"]
    for index, terms in enumerate(previews):
        if terms == same_route["orders"] and matches(same_route, plan["candidates"][index]):
            return index
    candidate = planner.summarize(same_route)
    planner._keep_comparisons(candidate, planner.normalize(request["pairs"]))
    index = min(2, len(previews))
    plan["candidates"][index : index + 1] = [candidate]
    previews[index : index + 1] = [same_route["orders"]]
    return index


def assessment(books, market, ranked, plan, winner, paths, *, partial=False, resize=None):
    """Unambiguous read-only companion to the unchanged manual order protocol."""
    selected = plan.get("selected") if plan["mode"] == "refresh" else None
    group = [winner["orders"]] if winner else plan.get("previews", [])
    ideas = []
    for index, terms in enumerate(group):
        candidate = plan["candidates"][index]
        row = winner or next(r for r in ranked if r["orders"] == terms and matches(r, candidate))
        detail = describe(market, row)
        detail["comparison_only"] = winner is None
        ideas.append(detail)
    state = (
        "manual_review"
        if winner
        else "selection_unavailable"
        if selected
        else "refresh_required"
        if ideas
        else "no_supported_candidate"
    )
    comparisons = []
    sweep = portfolio.Exchange(books, market.rates, market.fees, market.wallet, market.gold)
    choices = [selected] if selected else plan["candidates"]
    if not choices and not partial:
        # If the gain exists only at a blend, keep one auditable comparison
        # without creating an idea that the desk could stage or match.
        theoretical = sweep.search(paths)
        if theoretical:
            choices = [planner.summarize(theoretical[0])]
    for choice in choices:
        split = _split_comparison(sweep, market, choice)
        if split:
            comparisons.append(split)
    inventory = market.inventory_only.values()
    if selected:
        inventory = (r for r in inventory if matches(r, selected))
    marked = max(inventory, key=lambda r: r["efficiency"], default=None)
    change = None
    if winner and all(k in selected for k in ("investment", "gold", "profit", "efficiency")):
        change = dict(
            investment=winner["investment"] - selected["investment"],
            gross_gold=winner["gold_cost"] - selected["gold"],
            trading_div=winner["profit_benchmark"] - selected["profit"],
            div_per_million=winner["efficiency"] - selected["efficiency"],
        )
    return dict(
        change_from_selection=change,
        version=1,
        status=state,
        modeled_only=True,
        liquid_assets=list(planner.ANCHORS),
        candidates=ideas,
        splits=comparisons,
        same_route_index=resize,
        rounding_stress=_rounding(books, market, plan["candidates"][0], ideas[0]) if ideas else None,
        inventory_comparison=describe(market, marked) if marked else None,
        best_price_removed=list(_stress(books, market, winner, selected)) if winner else [],
    )


def review(market, assessment, winner):
    """Stay compatible with the desk's v1 depth check and objective table."""
    result = dict(
        version=1,
        modeled_only=True,
        original_depth=[options.support(market.depth, d["terms"]) for d in assessment["candidates"]],
    )
    if winner:
        # A lost price can change every quantity, including prior funding.
        # Keep the old per-order display fields, sourced from the full replan.
        base = assessment["candidates"][0]
        stress = {tuple(s["edge"]): s["alternative"] for s in assessment["best_price_removed"]}
        shocks = []
        for i, order in enumerate(winner["orders"]):
            model = stress.get((order["give"], order["take"]), base)
            if not model:
                shocks.append(dict(requested=0, covered=False))
                continue
            extra = Counter(model["required"]) - Counter(base["required"])
            shocks.append(
                dict(
                    requested=model["terms"][i]["requested"],
                    covered=True,
                    available=True,
                    gold=model["gross_gold"],
                    extra_units=dict(extra),
                    delta=model["delta"],
                    portfolio_change=model["portfolio_div"],
                )
            )
        curve = market.curve()
        result.update(
            breakpoints=len(curve), alternatives=options.highlights(curve, market), price_exposure=shocks
        )
    return result
