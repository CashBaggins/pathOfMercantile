"""Read-only comparisons for the manual desk. Never change a published forecast."""
from datetime import datetime, timezone
from fractions import Fraction

import desk_assessment
import execution_options as options
import market_reliability
import portfolio
import scan_planner
import scan_protocol
import stash_coverage


def stamp(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("Missing observation clock")
    return dt.timestamp()


def snapshot(result, books, rows):
    """Private, local evidence for the exact decision. No additions to the matching payload."""
    times = {}
    for x, y, utc in (
        rows[["currency_have", "currency_want", "timestamp_utc"]]
        .drop_duplicates()
        .itertuples(index=False, name=None)
    ):
        if (x, y) in times or (y, x) in times:
            raise ValueError("Multiple clocks for one market")
        # The OCR CSV labels the column UTC and writes naive timestamps.
        dt = datetime.fromisoformat(str(utc))
        times[x, y] = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()
    return dict(
        session=result["session"],
        scan=result["scan_id"],
        at=result["timestamp"],
        books=[
            dict(
                give=x,
                take=y,
                utc=times[x, y],
                bids=[[float(p), int(n)] for p, n in levels["available_trades"]],
                asks=[[float(p), int(n)] for p, n in levels["competing_trades"]],
            )
            for x, targets in books.items()
            for y, levels in targets.items()
        ],
    )


def market(result, evidence, inputs):
    if (evidence["session"], evidence["scan"], evidence["at"]) != (
        result["session"],
        result["scan_id"],
        result["timestamp"],
    ):
        raise ValueError("Different quote")
    books, clocks = {}, {}
    for row in evidence["books"]:
        x, y = row["give"], row["take"]
        t = stamp(row["utc"])
        if (x, y) in clocks or not stamp(result["oldest_utc"]) <= t <= stamp(result["timestamp"]):
            raise ValueError("Conflicting clock")
        clocks[x, y] = clocks[y, x] = t
        books.setdefault(x, {})[y] = dict(available_trades=row["bids"], competing_trades=row["asks"])
    request = inputs["request"]
    pairs = set(map(tuple, request["pairs"]))
    if result.get("coverage"):
        from discovery_coverage import usable_pairs
        if (request["mode"] != "discovery" or result.get("best_loop") or result.get("profitable")
                or result["coverage"] != inputs.get("coverage")
                or pairs != {tuple(m["pair"]) for m in result["coverage"]["markets"]}):
            raise ValueError("Different discovery coverage")
        pairs = usable_pairs(result["coverage"])
    if (
        pairs != {(b["give"], b["take"]) for b in evidence["books"]}
        or request["selected"] != result["plan"]["selected"]
        or request.get("recheck") != result["plan"].get("recheck")
        or request.get("discovery_ref") != result["plan"].get("discovery_ref")
        or request["previous"] != result["scan_id"] - 1
        or request["mode"] != result["plan"]["mode"]
    ):
        raise ValueError("Different scan inputs")
    cash = portfolio.available(stash_coverage.funding_counts(inputs["wallet"], inputs), inputs["pending"])
    return options.LimitExchange(
        books, result["rates"], inputs["fees"], cash, inputs["gold"]["balance"]
    ), clocks


def previous_terms(prior, result):
    plan = result["plan"]
    source = (plan.get("option") or {}).get("source") or plan.get("recheck") or plan.get("discovery_ref", {})
    selected = plan.get("selected")
    if not (
        selected
        and prior
        and plan["previous"] == result["scan_id"] - 1
        and prior.get("session") == source.get("session", result["session"])
        and prior.get("scan_id") == source.get("scan_id", plan["previous"])
        and (not source or source["timestamp"] == prior.get("timestamp"))
        and not prior.get("problem")
    ):
        return
    if plan.get("option"):
        return plan["option"]["terms"]
    if plan.get("preview_ref"):
        import early_check
        pick = prior.get("preliminary")
        if (pick and early_check.reference(pick) == plan["preview_ref"]
                and pick["item"]["candidate"] == selected):
            return pick["item"]["terms"]
        return
    p = prior.get("plan", {})
    choices = p.get("candidates", [])
    if choices.count(selected) != 1:
        return
    previews = [prior["best_loop"]["orders"]] if prior.get("profitable") else p.get("previews", [])
    if len(previews) == len(choices):
        original = previews[choices.index(selected)]
        if [[o["give"], o["take"]] for o in original] == selected["legs"]:
            return original


def inspect(orders, book, clocks, at):
    risks = market_reliability.review(orders, book.depth, clocks, at)
    if any("unknown" in row for row in risks["legs"]):
        return dict(risks, failed=None)
    return dict(risks, failed=sum(d["margin"] < 0 for d in options.support(book.depth, orders)))


def comparison(result, prior, exchange, clocks):
    original = previous_terms(prior, result)
    if not original:
        return {}
    current = (result.get("best_loop") or {}).get("orders")
    if result.get("execution_model") == 2:
        # This quote's assessment cannot verify different terms from the previous scan.
        failed = 0 if current == original else None
        label = "Terms unchanged" if current == original else "Selection changed"
    else:
        before = inspect(original, exchange, clocks, stamp(result["timestamp"]))
        failed = before["failed"]
        if failed is None:
            label = "Original depth unverified"
        elif not current:
            label = "Route no longer qualifies"
        elif current != original:
            label = "Route remains · terms changed"
        elif failed or any(row["assessment"] != "visible_cover" for row in before["legs"]):
            label = "Terms unchanged · verify depth"
        else:
            label = "Original terms still covered"
    return dict(
        label=label,
        failed=failed,
        count=len(original),
        prior=original,
        profit=result["plan"]["selected"]["profit"],
        gold=result["plan"]["selected"].get("gold"),
        efficiency=result["plan"]["selected"].get("efficiency"),
        scan=prior["scan_id"],
        mode=prior["plan"].get("mode"),
        ex_rate=(prior.get("rates") or {}).get(scan_planner.EX),
    )


def next_price(market, winner, index):
    """At the same stake, test the first lower limit that opens more visible stock."""
    orders = winner["orders"]
    funding = winner["funding_orders"]
    if index < funding:
        return
    orig = orders[index]
    x, y = orig["give"], orig["take"]
    original = options.support(market.depth, orders)[index]
    for n, d, _ in market.depth[x, y]:
        request = orig["offered"] * n // d
        if not 0 < request < orig["requested"]:
            continue
        terms = orders.copy()
        terms[index] = market.order(x, y, (orig["offered"], request))
        depth = options.support(market.depth, terms)
        if depth[index]["stock"] <= original["stock"] or any(r["margin"] < 0 for r in depth):
            continue
        if any(market.wallet.get(c, 0) < q for c, q in portfolio.external(terms).items()):
            continue
        cycle = terms[funding:]
        edges = [(o["give"], o["take"]) for o in cycle]
        row = market.evaluate(
            winner["path"],
            edges,
            winner["investment"],
            terms[:funding],
            cycle,
            portfolio.mark(portfolio.net(cycle), market.rates),
        )
        if row:
            return dict(
                objectives=["More depth"],
                terms=terms,
                depth=depth,
                profit_div=row["profit_benchmark"],
                gold=row["gold_cost"],
                div_per_million=row["efficiency"],
                delta=row["surplus"],
                funding_orders=funding,
                capital_div=portfolio.mark(portfolio.external(terms), market.rates),
            )


def reservation_reason(result, inputs, exchange):
    """Describe only deductions supported by this scan's sizing snapshot."""
    wallet, free = inputs["wallet"], exchange.wallet
    reserved = {k: n-free.get(k, 0) for k, n in wallet.items() if n > free.get(k, 0)}
    if not reserved or reserved != result.get("reserved"):
        return ""
    eligible = stash_coverage.funding_counts(wallet, inputs)
    held = any(k not in eligible for k in reserved)
    pending = any(k in eligible for k in reserved)
    if held and pending:
        return "Wallet holds and pending trade reserves"
    return "Wallet holds excluded from sizing" if held else "Pending trade inputs reserved"


def analyze(result, evidence, inputs, prior=None):
    exchange, clocks = market(result, evidence, inputs)
    reservation = reservation_reason(result, inputs, exchange)
    review = result.get("execution_review") or {}
    if review.get("version") != 1 or review.get("modeled_only") is not True:
        review = {}
    winner = result.get("best_loop")
    assessment = desk_assessment.read(result)
    if assessment is not None:
        if assessment["status"] == "invalid" or inputs.get("execution_model") != 2:
            raise ValueError("Unconfirmed execution assessment")
        return dict(
            reports=desk_assessment.reports(assessment, clocks),
            models=list(review.get("alternatives", [])) if winner else [],
            shocks=[], wallet=inputs["wallet"], change=comparison(result, prior, exchange, clocks),
            market=exchange, clocks=clocks, reservation=reservation,
        )
    groups = [winner["orders"]] if winner else result["plan"].get("previews", [])
    reports = []
    for i, orders in enumerate(groups):
        risk = inspect(orders, exchange, clocks, stamp(result["timestamp"]))
        depth = options.support(exchange.depth, orders)
        if review and review["original_depth"][i] != depth:
            raise ValueError("Quote depth mismatch")
        reports.append(dict(risk, depth=depth, at=[clocks[o["give"], o["take"]] for o in orders]))
    models = list(review.get("alternatives", []))
    if winner and review:
        for i in reports[0]["inspect_first"]:
            offer = next_price(exchange, winner, i)
            if offer and all(o["terms"] != offer["terms"] for o in models):
                models.insert(0, offer)
                break
    return dict(
        reports=reports,
        models=models,
        shocks=review.get("price_exposure", []),
        wallet=inputs["wallet"],
        change=comparison(result, prior, exchange, clocks),
        market=exchange,
        reservation=reservation,
        clocks=clocks,
    )


def load(profile, result):
    if not result.get("plan"):
        return {}
    file = scan_planner.path(profile, result["session"], result["scan_id"])
    evidence = scan_protocol.read(file.with_suffix(".desk.json"), {})
    prior = {}
    if result["plan"].get("selected"):
        source = ((result["plan"].get("option") or {}).get("source") or result["plan"].get("recheck")
                  or result["plan"].get("discovery_ref", {}))
        prior = scan_protocol.read(
            scan_planner.path(profile, source.get("session", result["session"]),
                              source.get("scan_id", result["scan_id"] - 1)).with_suffix(".result.json"),
            {},
        )
    if not evidence:
        assessment = desk_assessment.read(result)
        if assessment and assessment.get("candidates"):
            return dict(reports=desk_assessment.reports(assessment, {}),
                        change=comparison(result, prior, None, None))
        return {}
    return analyze(result, evidence, scan_protocol.read(file.with_suffix(".input.json")), prior)


def verify_model(model, result, context):
    (scan, _), session, terms = model
    plan = result.get("plan") or {}
    if (
        result.get("session") != session
        or plan.get("mode") != "refresh"
        or plan.get("previous") != scan
        or not context
    ):
        return "Comparison needs a fresh route check"
    if desk_assessment.read(result) is not None:
        if desk_assessment.official(result) and result["best_loop"]["orders"] == terms:
            return "Compared terms match the new engine selection"
        return "Comparison not selected. Only the new engine decision applies."
    try:
        market = context["market"]
        if [[o["give"], o["take"]] for o in terms] != plan["selected"]["legs"]:
            return "Route changed · Comparison not verified"
        checks = options.support(market.depth, terms)
        if any(market.order(o["give"], o["take"], (o["offered"], o["requested"])) != o for o in terms):
            return "Fee changed · Comparison not verified"
        if sum(o["fee"] for o in terms) > market.gold or any(
            market.wallet.get(k, 0) < n for k, n in portfolio.external(terms).items()
        ):
            return "Comparison no longer funded"
    except (KeyError, ValueError, IndexError, TypeError, ArithmeticError):
        return "Model has missing books · No change to selection"
    short = sum(d["margin"] < 0 for d in checks)
    if not short and terms == (result.get("best_loop") or {}).get("orders"):
        return "Compared terms match the new engine selection"
    return (
        f"Model short on {short} legs" if short else "Model depth covered"
    ) + " · Only engine terms selected"


def check_entry(expected, observed, displayed=None):
    """Comparison only. No evidence write and never treat an editor value as an order."""
    for key in ("offered", "requested", "fee"):
        if type(observed.get(key)) is not int or observed[key] <= 0:
            raise ValueError("Enter both whole quantities and the displayed gold fee")
    if not all(observed.get(k) for k in ("give", "take")) or observed["give"] == observed["take"]:
        raise ValueError("Check both currencies and direction")
    if displayed and (len(displayed) > 20 or Fraction(displayed) <= 0):
        raise ValueError("Check the optional output per input quote")
    diff = options.editor_check(expected, observed, displayed or None)

    def ratio(o):
        return Fraction(o["requested"], o["offered"])

    return dict(diff, ratio=ratio(observed), expected_ratio=ratio(expected))
