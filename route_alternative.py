"""Optional comparison for one finalized desk choice, outside capture and ranking.

Pass the same verified books, sizing input and stamped result used together
by portfolio_result. No polling, persistence, scan requests or order authority.

The caller owns book provenance and discards superseded snapshots. source_ref
identifies the original row of this result. discovery_ref, when present,
belongs to the original desk choice. Neither authorizes the alternative.
Each side carries the planner candidate, full integer terms and describe()
detail. exposed_posts counts requests that lose coverage if all best-price
stock disappears. It estimates neither fill probability nor queue position.
A new explicit focus needs its own binding and verified books. A changed
choice or size needs review, even when the route itself still wins.
"""
from collections import Counter
from copy import deepcopy

import discovery_coverage as coverage
import execution_options
import execution_planning as planning
import portfolio
import scan_planner as planner
from execution_evidence import units
from scan_preview import choice_key
from stash_coverage import funding_counts
from trade_log import wallet_id


def same_terms(option, candidate, terms):
    """After an explicit check, flag even a resize within the same choice_key.

    Compare order identity only. Prices, dependencies, provenance and execution
    permission still belong to the fresh check and the desk's normal gates.
    """
    try:
        expected = option["candidate"]
        return (
            choice_key(expected) == choice_key(candidate)
            and planner.dependencies(expected) <= planner.dependencies(candidate)
            and expected["investment"] == units(candidate["investment"], 1)
            and option["terms"] == terms
            and all(units(o[k], 1) for o in terms for k in ("offered", "requested", "fee"))
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _market(books, inputs, result):
    request, plan = inputs["request"], result["plan"]
    partial = coverage.partial(inputs)
    if (
        not planner.planned(result["session"])
        or not result["timestamp"]
        or units(result["scan_id"]) != request["previous"] + 1
        or plan["previous"] != request["previous"]
        or plan["mode"] != request["mode"]
        or plan["mode"] not in ("discovery", "refresh")
        or request.get("selected") != plan.get("selected")
        or request.get("discovery_ref") != plan.get("discovery_ref")
        or request.get("recheck") != plan.get("recheck")
        or request["policy"] != planner.POLICY
        or result["policy"] != planner.POLICY
        or any(result.get(k) for k in ("problem", "waiting_balance", "replay"))
        or result.get("coverage") != inputs.get("coverage")
        or result["gold_cap"] != inputs["gold"]["balance"]
        or ("sizing_wallet_id" in result and result["sizing_wallet_id"] != wallet_id(inputs["wallet"]))
    ):
        raise ValueError("Mismatched result")
    cash = portfolio.available(funding_counts(inputs["wallet"], inputs), inputs["pending"])
    market = planning.PostedExchange(books, result["rates"], inputs["fees"], cash, result["gold_cap"])
    if partial:
        report = inputs["coverage"]
        if (
            not planner.discovery(request)
            or report["session"] != result["session"]
            or report["scan_id"] != result["scan_id"]
            or [m["pair"] for m in report["markets"]] != request["pairs"]
            or coverage.usable_pairs(report) != market.buy_edges
        ):
            raise ValueError("Unverified partial discovery")
    planning.validate(market, request, partial)
    return market


def _sizes(market, original):
    """Nearby first-leg whole quantities and the self-funded boundary."""
    first = original["orders"][original["funding_orders"]]
    x, y = first["give"], first["take"]
    depth = market.depth[x, y]
    q = original["investment"]
    own = market.wallet.get(x, 0)
    upper = own + market.gold // market.fees[x]
    sizes = {q, market.fill(depth, min(q, own))[0]}
    for target in (first["requested"] - 1, first["requested"] + 1):
        if target > 0:
            cost, got = market.fill(depth, upper, target=target)
            if got == target:
                sizes.add(cost)
    return sorted(sizes - {0})


def _without_best(market, edge, offered, prior=0):
    rows = market.depth[edge]
    n, d, _ = rows[0]
    top = sum(s for a, b, s in rows if a * d == b * n)
    return market.fill(rows, offered, max(prior, top))[1]


def _depth(market, orders):
    """Stress the loss of the best price, including ties and prior use."""
    points = execution_options.support(market.depth, orders)
    used = Counter()
    for order, point in zip(orders, points):
        edge = order["give"], order["take"]
        point["whole_without_best"] = _without_best(market, edge, order["offered"], used[edge])
        used[edge] += order["requested"]
    return points


def _exposed(terms, points):
    return sum(p["whole_without_best"] < o["requested"] for o, p in zip(terms, points))


def _funding(market, start, missing, preferred):
    """Include a direct bridge at the next price if it still covers the gap."""
    if not preferred and missing:
        return  # Adding preparation cannot remove a post on this construction.
    for prep, used in market.funding(start, missing, preferred):
        if len(prep) > len(preferred):
            continue
        yield prep, used
        if len(prep) == 1:
            (first,) = prep
            edge = first["give"], start
            offered = first["offered"]
            amount = _without_best(market, edge, offered)
            if missing <= amount < first["requested"]:
                yield [market.order(*edge, (offered, amount))], {edge: amount}


def _variants(market, original, edges, points):
    """Keep the same directed cycle and settlement endpoint, including netted exits."""
    path = original["path"]
    start = edges[0][0]
    orders = original["orders"]
    f = original["funding_orders"]
    preferred = tuple((o["give"], o["take"]) for o in orders[:f])
    open_end = len(orders) - f == len(edges) - 1
    for stake in _sizes(market, original):
        clean = market.cycle(edges, stake, {})
        if not clean:
            continue
        gross = portfolio.mark(portfolio.net(clean), market.rates)
        if gross <= 0:
            continue
        missing = max(0, stake - market.wallet.get(start, 0))
        for prep, used in _funding(market, start, missing, preferred):
            core = market.cycle(edges, stake, used, stake if open_end else 0)
            if core and prep + core != orders:
                yield market.evaluate(path, edges, stake, prep, core, gross)

    # Price the first meaningful concession on each exposed surplus. Do not
    # finance a reduced request with additional unsignalled wallet inventory.
    for j, (order, point) in enumerate(zip(orders, points)):
        amount = point["whole_without_best"]
        take = order["take"]
        if not 0 < amount < order["requested"]:
            continue
        if order["requested"] - amount > original["surplus"].get(take, 0):
            continue
        changed = orders.copy()
        changed[j] = market.order(order["give"], take, (order["offered"], amount))
        if portfolio.external(changed) != portfolio.external(orders):
            continue
        gross = original["trading_surplus"]
        if j >= f:
            # Reprice the stand-alone cap too, even if the last conversion
            # is only a benchmark and will never be posted.
            standalone = changed[f:]
            if open_end:
                x, y = edges[-1]
                sale = market.fill(market.depth[x, y], standalone[-1]["requested"])
                if not sale[1]:
                    continue
                standalone.append(market.order(x, y, sale))
            gross = min(gross, portfolio.mark(portfolio.net(standalone), market.rates))
        yield market.evaluate(path, edges, original["investment"], changed[:f], changed[f:], gross)


def _option(market, candidate, row, points):
    detail = planning.describe(market, row)
    for point, stress in zip(detail["depth"], points):
        point["whole_without_best"] = stress["whole_without_best"]
    detail["exposed_posts"] = _exposed(row["orders"], points)
    return dict(candidate=candidate, terms=row["orders"], detail=detail)


def _compare(books, inputs, result, index):
    market = _market(books, inputs, result)
    plan = result["plan"]
    if index >= len(plan["candidates"]):
        return
    candidate = plan["candidates"][index]
    winner = result.get("best_loop")
    if plan["mode"] == "refresh":
        # Failed checks may still carry previews of unrelated routes.
        if not winner or index or choice_key(plan["selected"]) != choice_key(candidate):
            return
    elif winner or plan.get("selected"):
        return
    terms = winner["orders"] if winner else plan["previews"][index]
    scanned = planner.normalize(inputs["request"]["pairs"])
    present = planner.normalize(market.buy_edges)
    base = deepcopy(candidate)
    planner._keep_comparisons(base, scanned)
    if not planner.dependencies(base) <= present or candidate.get("preference") not in (
        "profit",
        "efficiency",
    ):
        return
    (path,) = market._refresh_paths([], candidate["route"])
    edges = [(e["have"], e["want"]) for e in path]
    f, stake = units(candidate["funding"]), units(candidate["investment"], 1)
    if (
        f >= len(terms)
        or terms[f]["offered"] != stake
        or [(o["give"], o["take"]) for o in terms[f:]] not in (edges, edges[:-1])
    ):
        return
    clean = market.cycle(edges, stake, {})
    gross = portfolio.mark(portfolio.net(clean), market.rates)
    row = market.evaluate(path, edges, stake, terms[:f], terms[f:], gross)
    if not row or not planning.matches(row, candidate):
        return
    # Preserve the complete saved summary. Earlier sweep estimates can differ
    # from the whole-order model even if their headline return is identical.
    summary = planner.summarize(dict(row, preference=candidate["preference"]))
    if any(candidate.get(k) != v for k, v in summary.items()):
        return
    points = _depth(market, terms)
    original = _option(market, candidate, row, points)
    before = original["detail"]
    best = None
    for other in _variants(market, row, edges, points):
        if not other or other["gold_cost"] > before["gross_gold"]:
            continue
        option = planner.summarize(other)
        option["preference"] = candidate["preference"]
        planner._keep_comparisons(option, scanned)
        if not planner.dependencies(option) <= present:
            continue
        orders = other["orders"]
        stress = _depth(market, orders)
        exposed = _exposed(orders, stress)
        retained = planning.materials(other["surplus"])
        if any(p["margin"] < 0 or p["sweep_output"] < o["requested"] for o, p in zip(orders, stress)):
            continue
        if exposed > before["exposed_posts"] or Counter(retained) - Counter(before["retained"]):
            continue
        if not (
            len(orders) < len(terms) or exposed < before["exposed_posts"] or retained != before["retained"]
        ):
            continue
        # Pick a single illustrative trade-off. No changes to planner ranking.
        key = (
            len(orders) < len(terms),
            exposed < before["exposed_posts"],
            other["profit_benchmark"],
            other["efficiency"],
        )
        if best is None or key > best[0]:
            best = key, option, other, stress
    if best is None:
        return
    alternative = _option(market, *best[1:])
    source = dict(
        session=result["session"], scan_id=result["scan_id"], timestamp=result["timestamp"], index=index
    )
    return deepcopy(
        dict(
            kind="same_route",
            comparison_only=True,
            requires_focused_check=True,
            source_ref=source,
            discovery_ref=source if plan["mode"] == "discovery" else plan.get("discovery_ref"),
            original=original,
            alternative=alternative,
            change={
                k: alternative["detail"][k] - before[k]
                for k in (
                    "trading_div",
                    "div_per_million",
                    "portfolio_div",
                    "gross_gold",
                    "postings",
                    "exposed_posts",
                    "retained_div",
                    "capital_div",
                )
            },
        )
    )


def compare(books, inputs, result, index=0):
    """Return one optional comparison or None on a frozen, verified snapshot.

    At most four first-leg sizes. Preserve the original settlement endpoint.
    Only illustrate changes that remove a post, reduce best-price dependence
    or reduce leftover materials with no increase in these or in gold. Prefer
    removing a post, then reducing exposure, then retaining quoted profit.
    This policy affects the comparison alone. Never call on the capture path.
    """
    try:
        return _compare(books, inputs, result, units(index))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, ArithmeticError):
        return None
