"""Advisory calculations over verified snapshots. No alerts, ledger or order authority."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import time

import arbitrage_opportunity as engine
import discovery_coverage as coverage
import execution_planning
import scan_planner as planner
from scan_preview import choice_key


def digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


def _utc(stamp):
    return datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).isoformat()


def _verified(rows, evidence, inputs):
    request = inputs["request"]
    pairs = [m["pair"] for m in evidence["markets"]]
    if (
        pairs != request["pairs"]
        or len(planner.normalize(pairs)) != len(pairs)
        or request["previous"] + 1 != evidence["scan_id"]
        or request["policy"] != planner.POLICY
    ):
        raise ValueError("Wrong scan request")
    current = {}
    for index, m in enumerate(evidence["markets"]):
        if m["status"] == "verified":
            if m["lot_id"] != f"scan_{evidence['scan_id']:06d}_{index:03d}":
                raise ValueError("Unexpected lot")
            current[planner.book(*m["pair"])] = m
    if len(current) != evidence["usable"]:
        raise ValueError("Changed coverage")
    if not current:
        if rows is not None and not rows.empty:
            raise ValueError("Unexpected depth")
        return current, None
    rows, _ = engine.validated_books(rows, coverage.usable_pairs(evidence))
    if not rows.scan_id.eq(evidence["scan_id"]).all():
        raise ValueError("Foreign scan")
    groups = {lot: book for lot, book in rows.groupby("lot_id")}
    for m in current.values():
        book = groups.get(m["lot_id"])
        if (
            book is None
            or not book.currency_have.eq(m["pair"][0]).all()
            or not book.currency_want.eq(m["pair"][1]).all()
            or not book.timestamp_utc.eq(m["utc"]).all()
            or coverage.depth_id(book) != m["depth"]
        ):
            raise ValueError("Book changed since verification")
    return current, rows


def _calculate(rows, inputs):
    graph, books, currencies = engine.build_market_and_graph(rows)
    rates = engine.build_robust_benchmark_rates(books, currencies, planner.DIV)
    if any(
        not rate > 0 or type(inputs["fees"].get(k)) is not int or inputs["fees"][k] <= 0
        for k, rate in rates.items()
    ):
        raise ValueError("Missing mark or fee")
    paths = engine.candidate_paths(graph, currencies, portfolio_scan=True)
    return engine.portfolio_result(
        books,
        rates,
        inputs["fees"],
        paths,
        dict(inputs, search_version=engine.SEARCH_VERSION, execution_model=execution_planning.VERSION),
    )


def _item(index, current, candidate, terms, *, original=None, original_terms=None, selected=False):
    base = original or candidate
    required = planner.dependencies(base)
    if candidate:
        required |= planner.dependencies(candidate)
    missing = required - current.keys()
    if missing and candidate:
        raise ValueError("Unsupported preview")
    books = [
        dict(pair=m["pair"], lot_id=m["lot_id"], utc=_utc(m["utc"]), depth=m["depth"])
        for key, m in current.items()
        if key in required
    ]
    exit_book = current.get(planner.book(*base["legs"][-1]))
    return dict(
        index=index,
        selected=selected,
        original=original,
        original_terms=original_terms or [],
        candidate=candidate,
        terms=terms,
        required=list(map(list, sorted(required))),
        missing=list(map(list, sorted(missing))),
        books=books,
        status="missing" if missing else "supported" if candidate else "unsupported",
        oldest_utc=min((m["utc"] for m in books), default=None),
        exit_utc=_utc(exit_book["utc"]) if exit_book else None,
    )


def _snapshot(evidence, items, start, inputs, original=None, result=None):
    identity = {k: evidence[k] for k in ("league", "session", "scan_id", "service", "capture_id")}
    revision = digest(
        [
            identity,
            evidence["markets"],
            inputs,
            original and original["timestamp"],
            result and result["timestamp"],
            items,
        ]
    )
    return deepcopy(
        dict(
            **identity,
            version=1,
            advisory=True,
            kind="shelf" if result else "discovery",
            generation=0,
            revision=revision,
            items=items,
            requested=len(evidence["markets"]),
            usable=evidence["usable"],
            source_scan=original["scan_id"] if original else evidence["scan_id"],
            source_timestamp=original["timestamp"] if original else None,
            result_timestamp=result["timestamp"] if result else None,
            as_of_utc=datetime.now(timezone.utc).isoformat(),
            elapsed_ms=round((time.monotonic() - start) * 1000, 2),
        )
    )


def discovery(rows, inputs, evidence):
    """Use partial mode even when the last book beat the terminal signal."""
    start = time.monotonic()
    if not planner.discovery(inputs["request"]):
        raise ValueError("Not a discovery")
    current, rows = _verified(rows, evidence, inputs)
    items = []
    if current:
        result = _calculate(rows, dict(inputs, coverage=dict(evidence, status="partial")))
        if result["profitable"] or result["best_loop"]:
            raise ValueError("Discovery cannot issue a trade")
        for index, candidate in enumerate(result["plan"]["candidates"]):
            items.append(_item(index, current, candidate, result["plan"]["previews"][index]))
    return _snapshot(evidence, items, start, inputs)


def _selection(original, request, evidence):
    selected = request["selected"]
    plan = original["plan"]
    if (
        original["session"] != evidence["session"]
        or plan["mode"] != "discovery"
        or not 0 <= original["scan_id"] <= request["previous"]
        or request["mode"] != "refresh"
        or request.get("recheck")
        or not selected
    ):
        raise ValueError("Unrelated discovery")
    ref = request.get("discovery_ref")
    if ref is not None:
        index = ref["index"]
        if (
            type(index) is not int
            or not 0 <= index < len(plan["candidates"])
            or ref
            != dict(
                session=original["session"],
                scan_id=original["scan_id"],
                timestamp=original["timestamp"],
                index=index,
            )
            or plan["candidates"][index] != selected
        ):
            raise ValueError("Discovery reference changed")
        return index
    found = [j for j, c in enumerate(plan["candidates"]) if choice_key(c) == choice_key(selected)]
    if len(found) != 1:
        raise ValueError("No unique original choice")
    return found[0]


def reassess(original, result, rows, inputs, evidence):
    """Ask the existing focused solver about each original shape and objective.

    A rotation, funding change or different default top three must not silently
    replace a choice. The old quote contributes identity only, never liquidity.
    """
    start = time.monotonic()
    request = inputs["request"]
    if (
        evidence["status"] != "complete"
        or evidence["usable"] != len(evidence["markets"])
        or (result["session"], result["scan_id"]) != (evidence["session"], evidence["scan_id"])
        or result["plan"]["mode"] != "refresh"
        or request["selected"] != result["plan"]["selected"]
        or result["plan"]["previous"] != request["previous"]
        or coverage.partial(inputs)
    ):
        raise ValueError("Incomplete or unrelated refresh")
    selected = _selection(original, request, evidence)
    current, rows = _verified(rows, evidence, inputs)
    items = []
    for index, before in enumerate(original["plan"]["candidates"]):
        candidate, terms = None, []
        if planner.dependencies(before) <= current.keys():
            check = _calculate(rows, dict(inputs, request=dict(request, selected=before)))
            if check["best_loop"]:
                candidate = check["plan"]["candidates"][0]
                terms = check["best_loop"]["orders"]
                if choice_key(candidate) != choice_key(before):
                    raise ValueError("Selection changed during assessment")
        items.append(
            _item(
                index,
                current,
                candidate,
                terms,
                original=before,
                original_terms=original["plan"]["previews"][index],
                selected=index == selected,
            )
        )
    return _snapshot(evidence, items, start, inputs, original, result)
