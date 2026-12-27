"""Evidence for conversions when a complete economic receipt cannot be built.

Only interprets the first independently paired wallet. A separate debit receipt
cannot create strict orders, collected units, or inputs to the realized cohort.
"""
from collections import Counter

from execution_evidence import elapsed, utc
from execution_routes import FIELDS, IMPLICIT_LINK_SECONDS, decisions


def _matches(card, terms):
    return all(card.get(k) == terms[k] for k in FIELDS)


def _readable(f):
    # Some frames have a tooltip over the counters only. Require explicit
    # per-field visibility before using even the original terms in that case.
    fields = (*FIELDS, "label")
    visible = f.get("field_visibility") or {}
    if f.get("occluded") and not visible:
        return False
    if visible and any(visible.get(k) != "visible" for k in fields):
        return False
    reasons = set(f.get("reasons") or ())
    return (not f.get("ambiguous") or bool(reasons)) and reasons <= {
        "buy_badge",
        "sell_badge",
        "incomplete_view",
        "terminal_counters",
    }


def _card_chain(rows, legs, session, problems):
    """Require ordered, distinct, newly visible personal cards. Never bridge a relist."""
    groups = [[] for _ in legs]
    empty = None
    anchors = {}
    current = -1
    for r in rows:
        if r["source"] != "order_cards" or r["kind"] not in ("panel", "card"):
            continue
        f = r["facts"]
        if f.get("session") != session:
            problems.add("other recorder session")
            continue
        if r["kind"] == "panel":
            if f.get("visible_count") == 0 and f.get("empty_counter") is True and f.get("cards") == []:
                empty = r
            elif f.get("visible_count", 1) != 1 or len(f.get("cards", [])) != 1:
                problems.add("uncertain or multiple personal orders")
            continue
        hits = [i for i, leg in enumerate(legs) if _matches(f, leg)]
        if len(hits) != 1:
            # A partial tooltip is never a new anchor or a terminal proof.
            if not (
                current >= 0
                and not empty
                and f.get("occluded")
                and f.get("label") in ("listed", "completed")
                and all(f.get(k) in (None, legs[current][k]) for k in FIELDS)
                and "counter_conflict" not in (f.get("reasons") or ())
            ):
                problems.add("unresolved card identity")
            continue
        i = hits[0]
        if i != current:
            if i != current + 1 or not empty or not 0 < elapsed(empty["at"], r["at"]) <= 3:
                problems.add("missing ordered empty-panel transition")
            else:
                anchors[i] = empty
            current = i
        elif empty:
            problems.add("possible repost")
        empty = None
        if f.get("label") not in ("listed", "completed") or not _readable(f):
            problems.add("cancelled or uncertain card")
            continue
        if groups[i]:
            prior = groups[i][-1]
            if (
                prior["facts"].get("slot") != f.get("slot")
                or not 0 < elapsed(prior["at"], r["at"]) <= 3
                or (prior["facts"]["label"] == "completed" and f["label"] != "completed")
            ):
                problems.add("card continuity conflict")
        groups[i].append(r)
    observations = []
    for i, group in enumerate(groups):
        if not group:
            continue
        terminal = [r for r in group if r["facts"]["label"] == "completed"]
        if not any(not r["facts"].get("occluded") for r in group):
            problems.add("no clear order identity")
        first = terminal[0] if terminal else None
        listed = [r for r in group if r["facts"]["label"] == "listed"]
        anchor = anchors.get(i)
        lower = anchor and anchor["at"]
        full = None
        previous = None
        residual = None
        remaining = None
        for r in terminal:
            f = r["facts"]
            buy, sell = f.get("buy_badge"), f.get("sell_badge")
            if sell is not None:
                if (
                    not isinstance(sell, int)
                    or isinstance(sell, bool)
                    or not 0 <= sell < legs[i]["offered"]
                    or (remaining is not None and sell > remaining)
                ):
                    problems.add("residual or inconsistent terminal counters")
                elif sell and remaining is None:
                    residual = dict(quantity=sell, first=r["id"], cleared=None)
                elif sell == 0 and residual and not residual["cleared"]:
                    residual["cleared"] = r["id"]
                remaining = sell
            if (
                buy is not None
                and (
                    buy < 0
                    or (previous is None and buy != legs[i]["requested"])
                    or (previous is not None and buy > previous)
                )
            ):
                problems.add("residual or inconsistent terminal counters")
            if buy is not None:
                previous = buy
            if buy == legs[i]["requested"] and sell == 0 and not f.get("occluded"):
                full = full or r["id"]
        observations.append(
            dict(
                leg=i + 1,
                empty=anchor and anchor["id"],
                appearance_bounds=[lower, group[0]["at"]] if lower else None,
                terminal_bounds=[listed[-1]["at"] if listed else lower, first["at"]]
                if first and (listed or lower) and (not listed or listed[-1]["at"] < first["at"])
                else None,
                terminal_counters={k: first["facts"].get(k) for k in ("buy_badge", "sell_badge")}
                if first
                else None,
                first=group[0]["at"],
                first_id=group[0]["id"],
                terminal=first and first["at"],
                terminal_id=first and first["id"],
                full_badges_id=full,
                **({"residual_display": residual} if residual else {}),
                card_ids=[r["id"] for r in group],
            )
        )
    return observations


def _fee_receipt(rows, session, chain, charges, unassigned):
    """Match observed balance steps to unique personal appearances, never to a quote alone.

    A confirmed opening inside the paired window can be newer than the scan.
    Require the whole direct debit sequence. This deliberately excludes recovery
    and refund cases, which need the strict order interpreter.
    """
    if not charges or len(charges) != len(chain):
        return None
    # A changed amount is visible before its third confirming sample. Tighten
    # the upper bound with that first print whenever the recorder retained it.
    confirmations = {}
    for row in rows:
        if row["kind"] == "gold_sighting":
            if row["at"] in confirmations:
                return None
            confirmations[row["at"]] = row
    matched = []
    for order, charge in zip(chain, charges):
        lower, upper = order["appearance_bounds"]
        stamp = charge["at"]
        sighting = confirmations.get(stamp)
        first = sighting["facts"].get("first") if sighting else stamp
        if not isinstance(first, str) or first > stamp:
            return None
        overlap = [max(lower, charge["since"]), min(upper, first)]
        if overlap[0] >= overlap[1]:
            return None
        matched.append(dict(**charge, overlap=overlap, sighting=sighting and sighting["id"]))
    by_id = {d["proof"]: d for d in matched}
    if unassigned:
        # The first confirmed balance on return can include earlier gameplay.
        # Its *change* stays unassigned. Use only the separately confirmed
        # endpoint, before an empty panel and strictly before the first debit.
        prior = next(r for r in rows if r["id"] == unassigned[0])
        if (
            len(unassigned) != 1
            or prior["source"] != "wallet"
            or prior["at"] >= min(chain[0]["appearance_bounds"][0], charges[0]["since"])
            or not any(
                r["kind"] == "gold_sighting"
                and r["at"] == prior["at"]
                and r["facts"].get("value") == prior["facts"].get("balance")
                for r in rows
            )
        ):
            return None
    opening = balance = last = None
    steps = []
    for row in rows:
        kind, f, at = row["kind"], row["facts"], row["at"]
        if kind == "gap":
            # Panel outages are independent of the balance reader. A spool
            # event is stamped at *return*, so check the entire missing span.
            if row["source"] == "order_cards" and f.get("reason") == "partial_card":
                continue
            if row["source"] == "exchange_spool" and f.get("start") and f.get("stop"):
                lo, hi = utc(f["start"]), utc(f["stop"])
                if hi != at or lo > hi:
                    return None
            elif row["source"] == "order_cards":
                lo = hi = at
            else:
                return None
            if any(lo <= c["at"] and hi >= c["since"] for c in charges):
                return None
        if kind == "gold_sighting":
            if row["source"] != "gold_v1" or f.get("session") != session:
                return None
            amount = f.get("value")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                return None
            if not isinstance(f.get("n"), int) or f["n"] < 3:
                return None
            # Confirmation and wallet change may have the very same timestamp.
            if any(c["at"] == at for c in charges):
                if not any(
                    r["id"] in by_id and r["at"] == at and r["facts"].get("balance") == amount
                    for r in rows
                ):
                    return None
                continue
        elif kind == "gold":
            if row["id"] in unassigned:
                continue
            if (
                row["source"] != "wallet"
                or f.get("segment") != session
                or f.get("context") != "hideout"
                or f.get("crossed_areas") != []
            ):
                return None
            amount = f.get("balance")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                return None
            if row["id"] in by_id:
                charge = by_id[row["id"]]
                if balance is None or last > charge["since"] or balance - amount != charge["amount"]:
                    return None
                steps.append(dict(**charge, before=balance, after=amount))
                balance = amount
            elif f.get("net") is None:
                if f.get("visibility") != "initial" or steps or f.get("previous_utc"):
                    return None
            elif f["net"] != 0 or f.get("visibility") not in ("visible", "gap"):
                return None
        else:
            continue
        if balance is not None and amount != balance:
            return None
        if not steps:
            opening = dict(proof=row["id"], at=at, balance=amount)
        balance, last = amount, at
    if not opening or len(steps) != len(chain):
        return None
    return dict(
        opening=opening, debits=steps, closing_balance=balance, net_gold=opening["balance"] - balance
    )


def _returned_difference(chain, view, bounds, charges):
    """Compare to a visible principal reduction, never backsolve a hidden badge.

    This explains a wallet difference only. It cannot certify the pickup,
    fill rate, or any unobserved counter and is not a gold credit.
    """
    returns = [c for c in chain if c.get("residual_display")]
    if not returns:
        return None
    orders = view["orders"]
    if (
        len(returns) != 1
        or len(orders) != len(chain)
        or len(charges) != len(chain)
        or view.get("unlinked_debits")
        or view.get("confidence") in ("uncertain", "conflict")
    ):
        return None
    for c, order, fee in zip(chain, orders, charges):
        if (
            order["state"] != "completed"
            or order["leg"] != c["leg"]
            or order["partials"]
            or order["posting_proofs"][0] != fee["proof"]
            or order["posting_proofs"][1] != c["first_id"]
        ):
            return None
    card = returns[0]
    display = card["residual_display"]
    if not display["cleared"] or card["terminal_counters"]["sell_badge"] != display["quantity"]:
        return None
    name = orders[card["leg"] - 1]["give"]
    expected = view["prediction"]["net"].copy()
    expected[name] += display["quantity"]
    if expected == bounds["delta"]:
        return dict(currency=name, leg=card["leg"], **display)
    return None


def assess(report, view, bounds, direct_change):
    """Return bounded evidence, never lift the strict replay's accounting gates."""
    forecast = report["forecast"]
    legs = forecast["best_loop"]["orders"]
    session = (forecast.get("gold_read") or {}).get("session")
    start, end = bounds["start"], bounds["end"]
    rows = [r for r in report["evidence"] if start <= r["at"] <= end]
    exact = bounds["delta"] == view["prediction"]["net"]
    problems = set()
    areas = {r["facts"]["area"] for r in rows if r["kind"] == "context" and r["facts"].get("area")}
    if len(areas) > 1 or any(str(area).startswith("Map") for area in areas):
        problems.add("other gameplay in wallet window")
    if not session:
        problems.add("unknown gameplay session")
    if view["confidence"] == "conflict" or any(
        r["facts"]["decision"] in ("skip", "pass", "abandon") for r in decisions(forecast, rows)
    ):
        problems.add("disputed or closed route")
    if any(
        r["kind"] == "card" and r["at"] < start and any(_matches(r["facts"], p) for p in legs)
        for r in report["evidence"]
    ):
        problems.add("matching card before alert")
    chain = _card_chain(rows, legs, session, problems)
    by_leg = {c["leg"]: c for c in chain}
    first = chain[0]["first"] if chain else end
    # Evidence freshness is for this weaker inference only. It cannot end a route.
    anchor = max(
        [start]
        + [
            e["at"]
            for e in decisions(forecast, rows)
            if e["facts"]["decision"] in ("select", "resume") and e["at"] < first
        ]
    )
    if elapsed(anchor if chain else start, first) > IMPLICIT_LINK_SECONDS:
        problems.add("outside immediate evidence window")
    charges, other = [], []
    fees = Counter(p["fee"] for p in legs)
    for r in rows:
        f = r["facts"]
        if r["kind"] == "gap" and f.get("reason") == "expired":
            problems.add("expired capture")
        if r["kind"] == "context" and (
            f.get("session") != session
            or f.get("panel") not in (None, "exchange", "stash")
            or (f.get("panel") == "stash" and chain and first <= r["at"] < chain[-1]["first"])
        ):
            problems.add("other activity")
        if r["kind"] != "gold" or not f.get("net"):
            continue
        matches = []
        if (
            r["source"] == "wallet"
            and f.get("segment") == session
            and f.get("context") == "hideout"
            and direct_change(r)
            and utc(f["previous_utc"]) >= start
        ):
            for i, leg in enumerate(legs, 1):
                if f["net"] != -leg["fee"]:
                    continue
                if i in by_leg:
                    if -1 <= elapsed(r["at"], by_leg[i]["first"]) <= 3:
                        matches.append(i)
                elif not chain and fees[leg["fee"]] == 1:
                    matches.append(i)
        if len(matches) == 1:
            charges.append(
                dict(
                    leg=matches[0],
                    proof=r["id"],
                    at=r["at"],
                    since=utc(f["previous_utc"]),
                    amount=-f["net"],
                )
            )
        else:
            other.append(r["id"])
            # A first interrupted reading spanning the opening boundary
            # cannot separate prior gameplay from any of these charges.
            # Exclude it entirely, even if its net happens to match a fee.
            if not (
                f.get("segment") == session
                and f.get("previous_utc")
                and utc(f["previous_utc"]) < start
                and f.get("visibility") == "interrupted"
                and f["net"] < 0
                and len(other) == 1
                and not charges
            ):
                problems.add("other gold movement")
    if not chain and not exact:
        return None
    ordered = [c["leg"] for c in charges]
    if ordered != sorted(set(ordered)):
        problems.add("duplicate or unordered debit")
    full = len(chain) == len(legs) and all(o["terminal"] for o in chain)
    adjustment = _returned_difference(chain, view, bounds, charges) if full else None
    if not adjustment and any(c.get("residual_display") for c in chain):
        problems.add("residual or inconsistent terminal counters")
    if (not exact and not adjustment) or sum(bool(n) for n in bounds["delta"].values()) < 2:
        problems.add("no distinctive wallet match")
    level = "unresolved"
    if not problems and full:
        level = "supported_conversions"
    elif not problems and not chain and len(charges) >= 2:
        level = "consistent_unconfirmed"
    receipt = None
    if level == "supported_conversions":
        receipt = _fee_receipt(rows, session, chain, charges, other)
    # Preserve individual observations even in a conflict. Never sum duplicate candidates.
    return dict(
        schema="execution-support/v1",
        conversions=level,
        wallet_exact=exact,
        **({"residual_consistent": adjustment} if adjustment and not problems else {}),
        wallet=bounds,
        personal_orders=chain,
        fee_candidates=charges,
        unassigned_gold_ids=other,
        candidate_debits=sum(c["amount"] for c in charges)
        if len(set(ordered)) == len(ordered)
        else None,
        missing_fees=[i for i in range(1, len(legs) + 1) if i not in ordered],
        fee_receipt=receipt,
        verified_net_gold=receipt and receipt["net_gold"],
        realized_profit=None,
        forecast_gold=view["prediction"]["gold"],
        issues=sorted(problems),
        claims=[r["id"] for r in rows if r["kind"] == "card"] + [c["proof"] for c in charges]
        if level == "supported_conversions"
        else [],
    )
