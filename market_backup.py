"""Optional discovery evidence only. No capture, refresh, alert or order authority."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite

import execution_planning as execution
import market_reliability
import scan_planner as planner
from scan_preview import choice_key


def _circuit(route):
    # A different stake, funding plan or starting vertex is still the same loop.
    return min(tuple(route[i:] + route[:i]) for i in range(len(route)))


def _roles(candidate):
    legs, n = candidate["legs"], candidate["funding"]
    required = planner.dependencies(candidate)
    groups = {
        "order": planner.normalize(legs[n:]),
        "funding": planner.normalize(legs[:n]),
        "valuation": {p for p in required if p[0] == planner.DIV},
        "comparison": planner.normalize(candidate.get("comparisons", [])),
    }
    return {p: [name for name, pairs in groups.items() if p in pairs] for p in required}


def _exposure(plan, depth):
    """Largest measured next-price drop on a shared order, in A's direction."""
    shared = set.intersection(*(planner.normalize(c["legs"]) for c in plan["candidates"]))
    terms = plan["previews"][0]
    counts = Counter((o["give"], o["take"]) for o in terms)
    risks = []
    for i, order in enumerate(terms):
        edge = order["give"], order["take"]
        pair = planner.book(*edge)
        if pair not in shared or counts[edge] != 1:
            continue
        check = market_reliability.inspect_order(order, depth)
        if check["next_rate"] is None:
            continue  # A missing level cannot measure price deterioration.
        risks.append(
            dict(
                pair=list(pair),
                leader_leg=i,
                best=check["best"],
                next_rate=check["next_rate"],
                drop=1 - check["next_rate"] / check["best"],
                shortfall=check["shortfall_without_best"],
                unit=edge[1],
            )
        )
    return max(risks, key=lambda r: r["drop"], default=None)


def _alternative(ranked, plan, requested, present, avoid):
    """Keep engine order within each overlap count, including the original size."""
    occupied = {_circuit(c["route"]) for c in plan["candidates"]}
    leader = planner.normalize(plan["candidates"][0]["legs"])
    selected, least = None, len(leader) + 1
    for row in ranked:
        if _circuit([leg["have"] for leg in row["path"]]) in occupied:
            continue
        orders = {planner.book(o["give"], o["take"]) for o in row["orders"]}
        count = len(orders & leader)
        if avoid in orders or count >= least:
            continue
        candidate = planner.summarize(row)
        candidate["preference"] = "efficiency"
        planner._keep_comparisons(candidate, requested)
        needed = planner.dependencies(candidate)
        if avoid in needed or not needed <= present:
            continue
        selected, least = (candidate, row), count
        if not count:
            break
    return selected


def _verified(request, record, evidence):
    """Join to one verified snapshot. Upstream owns pixel and depth verification."""
    plan = record["plan"]
    number = record["scan_id"]
    stamp = datetime.fromisoformat(record["timestamp"])
    if (
        not planner.discovery(request)
        or plan["mode"] != "discovery"
        or plan.get("selected")
        or plan["count"] != len(request["pairs"])
        or len(plan["candidates"]) > 3
        or record["execution_model"] != execution.VERSION
        or not planner.planned(record["session"])
        or plan["previous"] != request["previous"]
        or request["previous"] + 1 != number
        or record["session"] != evidence["session"]
        or number != evidence["scan_id"]
        or any(record.get(k) for k in ("problem", "waiting_balance", "replay", "profitable", "best_loop"))
        or stamp.tzinfo is None
        or not all(evidence.get(k) for k in ("service", "capture_id", "league"))
        or evidence["status"] not in ("complete", "partial")
        or [m["pair"] for m in evidence["markets"]] != request["pairs"]
        or len(planner.normalize(request["pairs"])) != len(request["pairs"])
        or len(plan["candidates"]) != len(plan["previews"])
    ):
        raise ValueError("Unrelated discovery")
    receipt = evidence["ocr"]
    if receipt is not None and (
        receipt["session"] != record["session"]
        or receipt["latest_complete_scan"] != number
        or receipt["service"] != evidence["service"]
        or receipt["status"] not in ("complete", "incomplete")
        or not isinstance(receipt["processed"], int)
        or isinstance(receipt["processed"], bool)
        or receipt["processed"] < evidence["usable"]
    ):
        raise ValueError("Unrelated or recovered receipt")
    if evidence["status"] == "partial" or "coverage" in record:
        if record.get("coverage") != evidence:
            raise ValueError("Discovery coverage changed")
    usable = {}
    for i, m in enumerate(evidence["markets"]):
        if m["status"] != "verified":
            continue
        at = datetime.strptime(m["utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if (
            m["lot_id"] != f"scan_{number:06d}_{i:03d}"
            or not m["depth"]
            or not int(evidence["started"]) <= at.timestamp() <= stamp.timestamp()
        ):
            raise ValueError("Invalid discovery book")
        usable[planner.book(*m["pair"])] = m
    if (
        len(usable) != evidence["usable"]
        or (evidence["status"] == "complete" and len(usable) != len(request["pairs"]))
        or any(not planner.dependencies(c) <= usable.keys() for c in plan["candidates"])
    ):
        raise ValueError("Missing discovery books")
    return usable


def _seal(request, record, evidence, value):
    # Same JSON convention as preview_engine, without importing the desktop watcher.
    inputs = [request, record["plan"], record["rates"], record["gold_cap"], evidence, value]
    data = json.dumps(inputs, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


def _unavailable(reason):
    return dict(advisory=True, status="unavailable", reason=reason)


def retain(request, record, ranked, market, evidence):
    """Sidecar from the SAME verified decision pass, never a cached or merged pool.

    Pass the existing discovery result (session, scan_id, timestamp, plan and
    partial coverage when applicable), retained ranked rows and PostedExchange.
    A preview with no terminal receipt can never become a saved choice.
    """
    try:
        plan = record["plan"]
        if len(plan["candidates"]) < 2:
            return _unavailable("no_shared_choices")
        books = _verified(request, record, evidence)
        if (
            not isinstance(market, execution.PostedExchange)
            or market.rates != record["rates"]
            or market.gold != record["gold_cap"]
            or market.buy_edges != {tuple(m["pair"]) for m in books.values()}
        ):
            return _unavailable("different_markets")
        if (
            not ranked
            or plan["previews"][0] != ranked[0]["orders"]
            or not execution.matches(ranked[0], plan["candidates"][0])
        ):
            return _unavailable("different_leader")
        execution.validate(market, request, evidence["status"] == "partial")
        risk = _exposure(plan, market.depth)
        if not risk:
            return _unavailable("no_measured_shared_leg")
        picked = _alternative(
            ranked, plan, planner.normalize(request["pairs"]), books.keys(), tuple(risk["pair"])
        )
        if not picked:
            return _unavailable("no_distinct_route")
        candidate, row = picked
        check = execution.describe(market, row)
        if (
            not all(isfinite(candidate[k]) and candidate[k] > 0 for k in ("profit", "gold", "efficiency"))
            or candidate["profit"] != check["trading_div"]
        ):
            return _unavailable("unsupported_quote")
        roles = _roles(candidate)
        others = [_roles(c) for c in plan["candidates"]]
        exposed = tuple(risk["pair"])
        risk.update(book=books[exposed], roles=[o[exposed] for o in others])
        value = dict(
            advisory=True,
            status="retained" if evidence.get("ocr") else "preview",
            source={k: record[k] for k in ("session", "scan_id", "timestamp")},
            candidate=candidate,
            terms=row["orders"],
            avoided=risk,
            capital=check["required"],
            required=[list(p) for p in sorted(roles)],
            books=[
                dict(books[p], roles=roles[p], shared_with=[o.get(p, []) for o in others])
                for p in sorted(roles)
            ],
        )
        return deepcopy(dict(value, revision=_seal(request, record, evidence, value)))
    except (KeyError, TypeError, ValueError, IndexError, ArithmeticError, AttributeError):
        return _unavailable("invalid_evidence")


def original_choice(request, record, evidence):
    """Resolve a separate saved discovery choice for review, never a live quote."""
    try:
        saved = dict(record["market_backup"])
        revision = saved.pop("revision")
        if (
            not evidence.get("ocr")
            or saved["status"] != "retained"
            or saved["source"] != {k: record[k] for k in ("session", "scan_id", "timestamp")}
            or revision != _seal(request, record, evidence, saved)
        ):
            return None
        books = _verified(request, record, evidence)
        candidate = saved["candidate"]
        if not planner.dependencies(candidate) <= books.keys() or any(
            choice_key(c) == choice_key(candidate) for c in record["plan"]["candidates"]
        ):
            return None
        return deepcopy(candidate)
    except (KeyError, TypeError, ValueError, IndexError, ArithmeticError, AttributeError):
        return None
