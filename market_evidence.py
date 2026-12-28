"""Read-only scan evidence for market selection. Never publish a trade or an alert."""
import csv
import math
import os
from copy import deepcopy
from datetime import datetime
from functools import cache, lru_cache
from hashlib import sha256
from typing import NamedTuple

import portfolio
import stash_coverage
from ascan_settings import read_json

DIV, EX, CHAOS = ANCHORS = ("Divine Orb", "Exalted Orb", "Chaos Orb")


def edges(route):
    return list(zip(route, route[1:] + route[:1]))


def books(pairs):
    pairs = {tuple(sorted(pair)) for pair in pairs}
    if any(len(pair) != 2 or pair[0] == pair[1] or not all(pair) for pair in pairs):
        raise ValueError("Use two different currency names per market")
    return pairs


def key(route):
    """Same physical circuit for all rotations and either direction."""
    return tuple(sorted(books(edges(route))))


def circuits(depth):
    """Enumerate sparse three- and four-leg paths once per physical circuit."""
    neighbors = {}
    for x, y in depth:
        neighbors.setdefault(x, set()).add(y)

    def walk(route):
        start, last = route[0], route[-1]
        if len(route) >= 3 and (last, start) in depth and route[1] < last:
            yield route
        if len(route) < 4:
            for node in sorted(neighbors.get(last, ())):
                if node > start and node not in route:
                    yield from walk(route + [node])

    for name in sorted(neighbors):
        yield from walk([name])


def probe(depth, route, fees):
    """Find a standalone size worth revisiting, without assuming the stake exists.

    Try the smallest quantity that can cross all legs, powers of two and first
    book boundaries. This is a witness, never a minimum-capital proof.
    """
    legs = edges(route)
    need = 1
    for edge in reversed(legs):
        levels = depth[edge]
        budget = sum((stock * den + num - 1) // num for num, den, stock in levels)
        cost, got = portfolio.fill(levels, budget, target=need)
        if got != need:
            return None
        need = cost
    paid = 0
    sizes = {need}
    for num, den, stock in depth[legs[0]]:
        paid += (stock * den + num - 1) // num
        sizes.add(paid)
    while need < paid:
        sizes.add(need)
        need *= 2
    for size in sorted(sizes):
        amount = size
        residual = False
        gold = 0
        for i, pair in enumerate(legs):
            cost, got = portfolio.fill(depth[pair], amount)
            if i == 0:
                stake = cost
            elif cost < amount:
                residual = True
            gold += fees[pair[1]] * got
            amount = got
            if not got:
                break
        if amount and (amount > stake or (amount == stake and residual)):
            return dict(route=route, units=stake, gold=gold)
    return None


def observe(depth, fees):
    """Keep both marginal quotes and the distinction between paper and sized gaps."""
    for route in circuits(depth):
        for path in (route, route[::-1]):
            legs = edges(path)
            if not all(edge in depth for edge in legs):
                continue
            factor = math.prod(depth[p][0][0] / depth[p][0][1] for p in legs)
            witness = None
            if factor > 1 + 1e-12 and all(fees.get(x) for x in path):
                for i in range(len(path)):
                    trial = probe(depth, path[i:] + path[:i], fees)
                    if trial and (not witness or trial["gold"] < witness["gold"]):
                        witness = trial
            yield dict(route=path, gap=factor - 1, witness=witness)


def timestamp(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError("Missing observation time zone")
    return at.timestamp()


def plan_files(profile, through):
    plans = (profile / "live" / "plans").glob("desk-*-*.json")
    return sorted(
        (p for p in plans if p.stem.split("-")[-1].isdigit() and int(p.stem.split("-")[-1]) <= through),
        key=lambda p: int(p.stem.split("-")[-1]),
        reverse=True,
    )


def direct_refresh(request):
    """Only ordinary next-scan requests have implicit discovery ancestry.

    A tracker recheck or saved reference can point farther back, even when
    terms happen to match. Don't guess the source of a new request shape.
    """
    fields = {"previous", "baseline", "selected", "mode", "pairs", "policy", "source", "target"}
    return (
        request.get("mode") == "refresh" and request.keys() <= fields
        and not request.get("source") and not request.get("target")
    )


def confirmation(result):
    """An absent, interrupted or contradictory decision is not a negative label."""
    if (
        any(result.get(k) for k in ("problem", "cancelled", "aborted", "waiting_balance", "replay"))
        or result.get("phase") in ("cancelled", "aborted") or "best_loop" not in result
        or {"recheck", "discovery_ref"}.intersection(result.get("plan", {}))
    ):
        return None
    if result["best_loop"]:
        return True
    if (
        result["best_loop"] is None and result.get("profitable") is False
        and result.get("plan", {}).get("candidates") == []
    ):
        return False
    return None


def evidence(share, plan, frame, league, legacy, fees, *, reader_factory=None):
    """Require an accepted desktop observation, exact planned coverage and original pixels."""
    import arbitrage_opportunity as engine
    import discovery_coverage as coverage
    import pandas as pd

    saved = read_json(plan)
    coverage.require_complete(plan, saved)
    session, scan, request = saved["session"], saved["scan_id"], saved["request"]
    if plan.stem != f"{session}-{scan}" or request["previous"] != scan - 1:
        raise ValueError("Plan identity mismatch")
    pairs = set(map(tuple, request["pairs"]))
    if len(books(pairs)) != len(request["pairs"]):
        raise ValueError("Duplicate physical books")
    result_file = plan.with_suffix(".result.json")
    inputs = None
    selected = survived = None
    over_budget = False
    if result_file.is_file():
        result = read_json(result_file)
        if coverage.partial(result):
            raise ValueError("Partial discovery excluded from complete samples")
        decision = result["plan"]
        if (
            result.get("problem")
            or result["session"] != session
            or result["scan_id"] != scan
            or decision["mode"] != request["mode"]
            or decision["count"] != len(pairs)
        ):
            raise ValueError("Result identity mismatch")
        if request.get("policy"):
            inputs = read_json(plan.with_suffix(".input.json"))
            if inputs["request"] != request:
                raise ValueError("Funding inputs disagree with the plan")
            fees = inputs["fees"]
        if direct_refresh(request) and request.get("selected") == decision.get("selected"):
            selected = request.get("selected")
            if selected:
                survived = confirmation(result)
                over_budget = bool(result.get("over_budget") or (result.get("search") or {}).get("over_budget"))
        completed = timestamp(result["timestamp"])
    elif not request.get("policy") and scan in legacy:
        # The original desk did not persist every discovery result.
        decision = {}
        completed = timestamp(legacy[scan]["Timestamp"])
    else:
        raise ValueError("No accepted desktop result")
    rows, first = engine.validated_books(frame[frame.scan_id == scan], pairs)
    started = timestamp(first)
    last = pd.to_datetime(rows.timestamp_utc, utc=True).max().timestamp()
    if (
        completed < last
        or (not inputs and completed - started > 120)
        or started < timestamp(league["start_utc"])
    ):
        raise ValueError("Delayed legacy or inconsistent observation")
    reader = reader_factory() if reader_factory else None
    engine.check_captures(rows, scan, share, league["league"], session=session, reader=reader)
    graph, captured, _ = engine.build_market_and_graph(rows)
    depth = portfolio.levels(captured)
    quotes = [{"pair": pair, "rate": top[0] / top[1], "stock": top[2]} for pair, (top, *_) in depth.items()]
    sample = dict(
        scan=scan,
        session=session,
        mode=request["mode"],
        first=started,
        completed=completed,
        pairs=sorted(books(pairs)),
        pinned=(request.get("draft") or {}).get("pinned", []),
        captures=[
            dict(pair=[r.currency_have, r.currency_want], at=pd.to_datetime(r.timestamp_utc, utc=True).timestamp())
            for r in rows.drop_duplicates("lot_id").itertuples()
        ],
        selected=selected,
        survived=survived,
        over_budget=over_budget,
        candidates=decision.get("candidates", []),
        quotes=quotes,
        signals=list(observe(depth, fees)),
    )
    return sample, inputs, graph, captured


def _version(stat):
    return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino


@lru_cache(maxsize=1)
def _observations(path, version):
    """One CSV read per generation. An append leaves older scan identities intact."""
    import pandas as pd

    frame = pd.read_csv(path)
    if "scan_id" not in frame:
        raise ValueError("Missing scan_id in market data")
    versions = {
        scan: sha256(group.to_csv(index=False).encode()).digest()
        for scan, group in frame.groupby("scan_id", sort=False)
    }
    return frame, versions


def _captures(folder):
    """One directory enumeration. Windows returns size and times with the listing."""
    versions = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name.lower()
            if name.startswith("scan_") and name.endswith((".png", ".json")):
                prefix = name.rsplit("_", 1)[0]
                try:
                    version = _version(entry.stat())
                except OSError:
                    # A single inaccessible entry forces that scan through normal
                    # validation without discarding unrelated books or caching the error.
                    version = object()
                versions.setdefault(prefix, {})[entry.name] = version
    return versions


def _local_version(path):
    try:
        return _version(path.stat())
    except FileNotFoundError:
        return None


class _Accepted(NamedTuple):
    version: tuple
    sample: dict
    legacy_fees: dict | None


# One bounded, process-local working set. Replace it as a unit after a pass.
# Admit the newest successes first so a long sequential walk cannot evict
# everything needed at the start of the next walk. Always evaluate the tail.
_CACHE_SIZE = 128
_verified = {}


def history(profile, share, through, notices, count=4):
    """Latest accepted evidence. A rejected or incomplete capture never becomes a negative label."""
    global _verified
    from ascan_settings import ROOT, verify_league

    plans = plan_files(profile, through)
    if count is not None:
        plans = plans[: count * 2]
    if not plans:
        return []
    try:
        league = verify_league(profile, share)
        path = share / "market_data.csv"
        frame, rows = _observations(path, _version(path.stat()))
        captures = _captures(share / "completed")
    except (OSError, ValueError, KeyError, TypeError):
        # A disconnected or mismatched share cannot vouch for a cached scan.
        _observations.cache_clear()
        _verified = {}
        raise
    legacy = {}
    path = profile / "live" / "wealth_log.csv"
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as src:
            legacy = {int(r["ScanID"]): r for r in csv.DictReader(src) if r["Event"] == "Scan"}
    fees = read_json(ROOT / "currency_gold_lookup.json")
    scope = (share, league["league"], league["start_utc"], league.get("end_utc"))
    previous, current = _verified, {}
    visited = set()

    @cache
    def reader():
        # Load the local digit templates once, only if a book needs pixel verification.
        from exchange_digits import DigitReader

        return DigitReader()

    found = []
    for plan in plans:
        visited.add(plan)
        try:
            scan = int(plan.stem.split("-")[-1])
            stamp = legacy.get(scan, {}).get("Timestamp")
            result = _local_version(plan.with_suffix(".result.json"))
            if not result and not stamp:
                if scan == through:
                    notices.append(f"Scan {scan} has no accepted result")
                continue
            version = (
                scope, stamp, result, _local_version(plan),
                _local_version(plan.with_suffix(".input.json")),
                _local_version(plan.with_suffix(".coverage.json")),
                rows.get(scan), captures.get(f"scan_{scan:06d}"),
            )
            accepted = previous.get(plan)
            if not accepted or accepted.version != version or accepted.legacy_fees not in (None, fees):
                sample, inputs = evidence(share, plan, frame, league, legacy, fees, reader_factory=reader)[:2]
                # Only legacy observations use today's fees. Newer plans have frozen inputs.
                accepted = _Accepted(version, sample, fees if inputs is None else None)
            if len(current) < _CACHE_SIZE:
                current[plan] = accepted
        except (OSError, ValueError, KeyError, TypeError) as exc:
            notices.append(f"Skipped {plan.stem.split('-')[-1]} · {exc}")
            continue
        if accepted.sample["mode"] in ("discovery", "refresh"):
            found.append(deepcopy(accepted.sample))
        if len(found) == count:
            break
    if count is not None:
        # A short theme query should not flush the next full comparison.
        for plan, accepted in previous.items():
            if len(current) >= _CACHE_SIZE:
                break
            if plan not in visited:
                current[plan] = accepted
    _verified = current
    return found


def evaluate(sample, inputs, graph, captured, proposed):
    """Rerun the portfolio engine with only the proposed books, including funding."""
    import arbitrage_opportunity as engine

    scope = books(proposed)
    if not scope or not scope.issubset(books(sample["pairs"])):
        return None
    currencies = set().union(*scope)
    if not books([(DIV, x) for x in currencies - {DIV}]) <= scope:
        return None

    def restrict(source):
        return {
            x: {y: v for y, v in targets.items() if tuple(sorted((x, y))) in scope}
            for x, targets in source.items()
            if x in currencies
        }

    sub = restrict(captured)
    rates = engine.build_robust_benchmark_rates(sub, sorted(currencies), DIV)
    if not all(rates.get(k) for k in currencies):
        return None
    wallet = portfolio.available(stash_coverage.funding_counts(inputs["wallet"], inputs), inputs["pending"])
    exchange = portfolio.Exchange(sub, rates, inputs["fees"], wallet, inputs["gold"]["balance"])
    paths = engine.candidate_paths(restrict(graph), sorted(currencies), portfolio_scan=True)
    ranked = exchange.search(paths)

    def brief(row):
        return dict(
            route=[e["have"] for e in row["path"]],
            div=row["profit_benchmark"],
            gold=row["gold_cost"],
            efficiency=row["efficiency"],
            stake=row["investment"],
            funding_orders=row["funding_orders"],
            funding_gold=row["funding_gold"],
        )

    return dict(
        leader=brief(ranked[0]) if ranked else None,
        largest=brief(max(ranked, key=lambda r: r["profit_benchmark"])) if ranked else None,
        opportunities=len({key([e["have"] for e in r["path"]]) for r in ranked}),
        bounded=len(currencies) > 6,
    )
