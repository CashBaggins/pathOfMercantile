"""Passive, private quote exposure. Never selects a route, claims a fill or changes a receipt."""
from fractions import Fraction

from execution_evidence import context_seconds, elapsed, utc
from execution_routes import FIELDS
from execution_sources import oriented_book
from market_reliability import inspect_order
from portfolio import fill
from scan_protocol import QUOTE_TTL


def _ladder(rows, unit, reverse=False):
    # Same displayed-ratio normalization as portfolio.levels. A rounded tie
    # is not a claim about priority or the hidden exact price.
    levels = []
    for i, row in enumerate(rows, 1):
        if i > 5 or row["level"] != i or row["unit"] != unit or row["stock"] <= 0:
            raise ValueError("invalid visible level or stock unit")
        rate = Fraction(str(row["rate"]))
        rate = (1 / rate if reverse else rate).limit_denominator(10**7)
        if rate <= 0 or (levels and rate > Fraction(*levels[-1][:2])):
            raise ValueError("unordered or invalid depth")
        levels.append((rate.numerator, rate.denominator, row["stock"]))
    return levels


def depth(order, reading):
    """One directed, visible book against an exact order. No extrapolation beyond observed levels."""
    give, take = order["give"], order["take"]
    offered, requested = order["offered"], order["requested"]
    limit = Fraction(requested, offered)
    book = oriented_book(reading, give, take)
    bids = _ladder(book["available"], take)
    asks = _ladder(book["competing"], give, reverse=True)
    result = dict(
        eligible_take=None,
        whole_limit_cover=None,
        better_give=None,
        tied_give=None,
        better_over_offered=None,
        tied_over_offered=None,
        spread_take_per_give=book["spread"],
        levels=[len(bids), len(asks)],
        status="both_sides" if bids and asks else "one_sided",
    )
    if not bids and not asks:
        raise ValueError("empty book")
    if bids:
        qualifying = [r for r in bids if Fraction(*r[:2]) >= limit]
        # Summed stock may overstate executable size with whole units on multiple levels.
        paid, got = fill(qualifying, offered, target=requested)
        result.update(
            eligible_take=sum(s for _, _, s in qualifying),
            limit_spend=paid,
            limit_take=got,
            whole_limit_cover=got == requested,
        )
    if asks:
        better = sum(s for n, d, s in asks if d * offered < n * requested)
        tied = sum(s for n, d, s in asks if d * offered == n * requested)
        result.update(
            better_give=better,
            tied_give=tied,
            better_over_offered=better / offered,
            tied_over_offered=tied / offered,
        )
    if bids and asks:
        # Reuse the desk's rounding envelope and whole-size sweep, including its crossed-book check.
        stress = inspect_order(order, {(give, take): bids, (take, give): asks})
        result.update(
            best_take_per_give=stress["best"],
            best_competing_take_per_give=stress["ask"],
            rounding_range_take=stress["qualifying_shown"],
            better_give_under_rounding=stress["cheaper_shown"],
            sweep_take=stress["sweep"],
        )
    return result


def _leg(leg, books, alert):
    terms = leg["terms"]
    give, take = terms["give"], terms["take"]
    matches = {}
    row = dict(
        leg_id=leg["leg_id"],
        planned_post_id=leg["post_id"],
        give=give,
        take=take,
        offered=terms["offered"],
        requested=terms["requested"],
        fee=terms["fee"],
        limit_take_per_give=str(Fraction(terms["requested"], terms["offered"])),
    )
    for b in books:
        f = b["facts"]
        if (
            b["source"] != "scanner"
            or b["kind"] != "book"
            or f["session"] != alert["session"]
            or f["scan_id"] != alert["scan_id"]
            or {f["have"], f["want"]} != {give, take}
        ):
            continue
        if matches.setdefault(b["id"], b) != b:
            return dict(row, status="conflict")
    if len(matches) != 1:
        return dict(row, status="ambiguous" if matches else "missing")
    (b,) = matches.values()
    f = b["facts"]
    at = utc(b["at"])
    # Scanner timestamp_utc truncates fractional seconds. The decision, not
    # a delayed cache import, supplies the availability bound for this book.
    row.update(
        evidence_id=b["id"],
        source=b["source"],
        lot_id=f["metadata"]["lot_id"],
        orientation="direct" if f["have"] == give else "inverse",
        captured_utc=at,
        precision=b["precision"],
        age_at_alert_s=elapsed(at, utc(alert["timestamp"])),
    )
    if b["precision"] != "second" or not alert.get("oldest_utc"):
        return dict(row, status="unknown_clock")
    if not utc(alert["oldest_utc"]) <= at <= utc(alert.get("scan_timestamp", alert["timestamp"])):
        return dict(row, status="outside_scan")
    try:
        row.update(depth(terms, b))
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError) as exc:
        row.update(status="invalid", reason=str(exc))
    return row


def _timing(captured, bounds, resolution=0):
    # Age is signed. A capture overlapping the earliest possible post is never a predictor.
    low, high = bounds
    age = [round(elapsed(captured, low) - resolution, 6), elapsed(captured, high)]
    phase = "before" if age[0] > 0 else "after" if age[1] < 0 else "overlap"
    return phase, age


def _coverage(row, leg, alert_at, repeated):
    status = leg["status"]
    if not leg.get("captured_utc") or not row["posted_bounds"]:
        return status if status != "both_sides" else "uncertain_clock"
    if row["posted_bounds"][0] > row["posted_bounds"][1]:
        return "uncertain_clock"
    phase, age = _timing(leg["captured_utc"], row["posted_bounds"], 1)
    row.update(book_phase=phase, age_at_post_s=age)
    if phase != "before":
        return phase
    row["freshness"] = (
        "stale" if age[0] >= QUOTE_TTL else "age_uncertain" if age[1] >= QUOTE_TTL else "within_ttl"
    )
    if status != "both_sides":
        return status
    if alert_at >= row["posted_bounds"][0]:
        return "uncertain_clock"
    if repeated:
        return "repeat_market"
    if not row["matches_intent"]:
        return "changed_terms"
    if row["freshness"] != "within_ttl":
        return row["freshness"]
    row["predictor_evidence_id"] = leg["evidence_id"]
    return "pre_post"


def _posts(view):
    """Use existing identities, including card-only conversions with incomplete fee evidence."""
    support = view.get("support") or {}
    if support.get("conversions") == "supported_conversions":
        cards = {c["first_id"]: c for c in support["personal_orders"]}
        for order in (view.get("collection") or {}).get("orders", []):
            card = cards[order["posted_proof"]]
            leg = order["leg"]
            yield (
                order,
                view["route"]["legs"][leg - 1]["terms"],
                card["appearance_bounds"],
                "panel_transition",
            )
        return
    for order in view["orders"]:
        yield order, order, order["charge_bounds"], "posting_charge"


def _observed_windows(order, bounds, view, contexts):
    """Observed intervals only. An open card is censored, cancellation isn't a fill."""
    terminal = order.get("first_terminal") or order.get("terminal")
    observed_end = terminal or order.get("last_seen")
    windows = {}
    end = order.get("terminal_bounds")
    wait = order.get("market_wait_s")
    if not wait and bounds and end and end[1]:
        wait = [max(0, elapsed(bounds[1], end[0])), max(0, elapsed(bounds[0], end[1]))]

    def interval(name, start, end):
        if start and end and start < end:
            relevant = (
                r for r in contexts if r["facts"]["stop"] > start and r["facts"]["start"] < end
            )
            windows[name] = context_seconds(relevant, start, end)

    interval("posted_to_terminal_or_last_seen", bounds and bounds[1], observed_end)
    pickups = (view.get("collection") or {}).get("withdrawals", [])
    intervals = [p["bounds"] for p in pickups if p["order_id"] == order["order_id"]]
    delay = None
    if intervals and terminal and end:
        first = [min(b[i] for b in intervals) for i in (0, 1)]
        interval("terminal_to_first_withdrawal", terminal, first[1])
        delay = [max(0, elapsed(terminal, first[0])), max(0, elapsed(end[0], first[1]))]
    return dict(
        card=order.get("state") or order.get("card"),
        terminal_bounds=end,
        market_wait_s=wait,
        first_withdrawal_delay_s=delay,
        focus_s=windows,
    )


def _editor_rates(edits, order, terms, session, start, bounds):
    """Closest stable, exact editor echoes per phase. No stock, identity or fill inference."""
    samples = {}
    stop = order.get("first_terminal") or order.get("terminal") or order.get("last_seen")
    if not bounds or not session or not stop:
        return samples
    for edit in edits:
        f = edit["facts"]
        if (
            edit["source"] != "editor_feed"
            or f.get("session") != session
            or not start <= edit["at"] <= stop
            or not all(f["observed"].get(k) == terms[k] for k in (*FIELDS, "fee"))
        ):
            continue
        phase, age = _timing(edit["at"], bounds)
        if phase in samples:
            prior = samples[phase]["at"]
            if (phase == "before" and prior >= edit["at"]) or (
                phase != "before" and prior <= edit["at"]
            ):
                continue
        samples[phase] = dict(
            evidence_id=edit["id"], at=edit["at"], age_s=age, displayed_rate=f.get("displayed_rate")
        )
    return samples


def measure(view, alert, books, contexts=(), readings=()):
    """Attach only joins to outcomes. Raw readings and lifecycle projections remain authoritative."""
    route = view["route"]
    plan = alert.get("plan") or {}
    result = dict(
        schema="post-competition/v1",
        attempt_id=view["attempt_id"],
        plan_id=route["plan_id"],
        session=alert["session"],
        scan_id=alert["scan_id"],
        alert_utc=view["alert_utc"],
        oldest_utc=alert.get("oldest_utc"),
        mode=plan.get("mode"),
        previous=plan.get("previous"),
        discovery_ref=plan.get("discovery_ref"),
        recheck=plan.get("recheck"),
        quote_ttl_s=QUOTE_TTL,
        legs=[],
        posts=[],
        disputed=view["confidence"] in ("conflict", "uncertain"),
    )
    for leg in route["legs"]:
        try:
            row = _leg(leg, books, alert)
        except (KeyError, IndexError, TypeError, ValueError, ArithmeticError) as exc:
            row = dict(leg_id=leg["leg_id"], status="invalid", reason=str(exc))
        result["legs"].append(row)
    if result["disputed"]:
        return result
    edits = [r for r in readings if r["kind"] == "editor"]
    sessions = (
        {r["id"]: r["facts"].get("session") for r in readings if r["kind"] == "card"} if edits else {}
    )
    seen = set()
    for order, terms, bounds, source in _posts(view):
        n = order["leg"]
        planned = route["legs"][n - 1]
        market = (terms["give"], terms["take"])
        row = dict(
            leg=n,
            leg_id=planned["leg_id"],
            planned_post_id=planned["post_id"],
            order_id=order["order_id"],
            post_ordinal=len(result["posts"]) + 1,
            posted_proof=order["posted_proof"]
            if source == "panel_transition"
            else order["posting_proofs"][1],
            posted_bounds=bounds,
            clock=source,
            matches_intent=all(terms[k] == planned["terms"][k] for k in (*FIELDS, "fee")),
            predictor_evidence_id=None,
        )
        row["observations"] = _observed_windows(order, bounds, view, contexts)
        row["editor_samples"] = _editor_rates(
            edits, order, terms, sessions.get(row["posted_proof"]), view["alert_utc"], bounds
        )
        row["coverage"] = _coverage(row, result["legs"][n - 1], view["alert_utc"], market in seen)
        seen.add(market)
        result["posts"].append(row)
    return result
