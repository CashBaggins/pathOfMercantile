"""Local, read-only discovery ideas. Only market names can leave this view for a new scan."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
import math

import desk_assessment
import scan_planner as planner
import scan_protocol as files
import trade_log

INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)


@dataclass(frozen=True)
class Check:
    scan: int
    status: str
    quote: float | None = None
    size: int | None = None
    gold: int | None = None


@dataclass(frozen=True)
class Idea:
    identity: tuple
    scan: int
    at: datetime
    route: tuple
    markets: frozenset
    quote: float
    gold: int
    size: int | None = None
    verified: int = 0
    requested: int = 0
    check: Check | None = None
    mark: float | None = None
    net: tuple = ()
    refunded: int = 0
    fills: str = ""


def _time(stamp):
    when = datetime.fromisoformat(stamp)
    if not when.tzinfo:
        raise ValueError("Missing timestamp offset")
    return when


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _attempt(profile, path, league, session, number):
    req = planner.snapshot(profile, session, number)
    saved = files.read(path)
    plan = saved["plan"]
    coverage = files.read(planner.path(profile, session, number).with_suffix(".coverage.json"))
    pairs = req["pairs"]
    if (saved.get("comparison_only") or saved.get("modeled_only") or saved.get("problem") or saved.get("replay") or saved.get("waiting_balance")
            or saved["session"] != session or saved["scan_id"] != number
            or req["mode"] != plan["mode"] or req["previous"] != plan["previous"]
            or req["policy"] != planner.POLICY or saved.get("policy") != req["policy"]
            or plan["count"] != len(pairs) or not isinstance(plan["candidates"], list)
            or (coverage["session"], coverage["scan_id"], coverage["league"]) != (session, number, league)
            or coverage["status"] not in ("partial", "complete")
            or (("coverage" in saved or coverage["status"] == "partial") and saved.get("coverage") != coverage)
            or [m["pair"] for m in coverage["markets"]] != pairs
            or len(planner.normalize(pairs)) != len(pairs) or coverage["requested"] != len(pairs)):
        raise ValueError("Inconsistent market history")
    usable = {planner.book(*m["pair"]) for m in coverage["markets"] if m["status"] == "verified"}
    if coverage["verified"] != len(usable) or (coverage["status"] == "complete") != (len(usable) == len(pairs)):
        raise ValueError("Inconsistent market coverage")
    return req, saved, usable


def _supported(item, verified):
    route = item["route"]
    if (not isinstance(route, list) or len(route) < 2 or len(set(route)) != len(route)
            or not _positive(item["profit"]) or not _integer(item["gold"]) or item["gold"] < 0
            or not _integer(item["investment"]) or item["investment"] < 1):
        raise ValueError("Incomplete quote")
    planner.normalize(item["legs"])
    if not set(zip(route, route[1:] + route[:1])) <= set(map(tuple, item["legs"])):
        raise ValueError("Missing route leg")
    markets = planner.dependencies(item)
    if not markets <= verified:
        raise ValueError("Missing book")
    return frozenset(markets)


def _terms(item):
    return json.dumps(item, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _link(req, saved, usable, choices):
    """Require the exact selected terms and source. No joining by route resemblance."""
    if any(req.get(key) for key in ("preview_ref", "option", "recheck", "target")):
        return
    ref = req.get("discovery_ref")
    selected = req["selected"]
    session, scan = saved["session"], saved["scan_id"]
    source = ref["scan_id"] if ref else req["previous"]
    key = session, source, _terms(selected)
    if key not in choices:
        return
    index, original = choices[key]
    if ref and ref != dict(session=session, scan_id=source, index=index, timestamp=original.identity[2]):
        return
    plan = saved["plan"]
    outcome = Check(scan, "Unknown")
    if (plan["selected"] == selected and original.markets <= usable and len(usable) == plan["count"]
            and _time(saved["timestamp"]) >= original.at):
        status = (desk_assessment.read(saved) or {}).get("status")
        if status == "selection_unavailable" and saved["profitable"] is False and not plan["candidates"]:
            outcome = Check(scan, "Gone")
        elif desk_assessment.official(saved) and plan["candidates"]:
            bid = plan["candidates"][0]
            if bid["route"] == selected["route"] and _supported(bid, usable):
                outcome = Check(scan, "Rechecked", bid["profit"], bid["investment"], bid["gold"])
    choices[key] = index, replace(original, check=outcome)


def opportunities(profile):
    league = files.read(profile / "league.json")["league"]
    folder = profile / "live" / "plans"
    choices = {}
    skipped = 0
    paths = []
    for path in folder.glob("desk-*-*.result.json"):
        session, _, raw = path.name.removesuffix(".result.json").rpartition("-")
        if planner.planned(session) and raw.isdecimal():
            paths.append((int(raw), session, path))
    # Process in scan order so a later explicit shortlist check can supersede a direct one.
    for scan, session, path in sorted(paths):
        try:
            req, saved, usable = _attempt(profile, path, league, session, scan)
            if req["mode"] == "refresh":
                _link(req, saved, usable, choices)
                continue
            if not planner.discovery(req) or req.get("target"):
                continue
            stamp = saved["timestamp"]
            when = _time(stamp)
            for index, item in enumerate(saved["plan"]["candidates"]):
                try:
                    books = _supported(item, usable)
                    key = session, scan, _terms(item)
                    idea = Idea((session, scan, stamp, key[2]), scan, when, tuple(item["route"]), books,
                                item["profit"], item["gold"], item["investment"], len(usable), len(req["pairs"]))
                    choices.setdefault(key, (index, idea))
                except INVALID:
                    skipped += 1
        except INVALID:
            skipped += 1
    rows = sorted((idea for _, idea in choices.values()), key=lambda row: row.at, reverse=True)
    return rows, skipped


def _winner(row):
    alert = json.loads(row["Prediction"])
    loop = alert["best_loop"]
    key = trade_log.key(row)
    if (key != (str(alert["scan_id"]), alert["session"], alert["timestamp"]) or not alert["session"]
            or alert.get("replay") or alert.get("profitable") is not True):
        raise ValueError("Wrong alert")
    when = _time(alert["timestamp"])
    orders = json.loads(row["ActualOrders"])
    plan = loop["orders"]
    executed = set()
    for o in orders:
        leg = o["leg"]
        if (not _integer(leg) or not 1 <= leg <= len(plan)
                or any(o[k] != plan[leg-1][k] for k in ("give", "take"))):
            raise ValueError("Unrelated order")
        if o["spent"] and o["received"] and o["status"] != "Cancelled":
            executed.add(leg)
        if o["status"] == "Partial" and o["spent"] < o["offered"] and not o["refund"]:
            raise ValueError("Unconfirmed return on partial order")
    if len(executed) != len(plan):
        raise ValueError("Unresolved leg")
    net, debits, credits = trade_log.totals(orders, actual=True)
    actual = json.loads(row["ActualNet"])
    evidence = json.loads(row.get("Evidence") or "{}")
    if (net != actual or any(not _integer(n) for n in actual.values())
            or (debits, credits, debits-credits) != tuple(int(row[k]) for k in ("Charged", "Refunded", "ActualGold"))):
        raise ValueError("Conflicting totals")
    if evidence.get("gold"):
        amounts = [g["net"] for g in evidence["gold"]]
        keys = [(g["segment"], g["observed_utc"]) for g in evidence["gold"] if g["net"]]
        if (len(set(keys)) != len(keys) or any(not _integer(n) for n in amounts)
                or sum(-n for n in amounts if n < 0) != debits or sum(n for n in amounts if n > 0) != credits):
            raise ValueError("Inconsistent gold history")
    rates = alert["rates"]
    if not all(_positive(rates[name]) for name in net):
        raise ValueError("Incomplete valuation")
    value = math.fsum(rates[name] * qty for name, qty in net.items())
    if not math.isfinite(value) or not math.isclose(value, float(row["MarkDiv"])):
        raise ValueError("Conflicting valuation")
    if value <= 0:
        return None
    quote = loop["profit_benchmark"]
    if not _positive(quote) or not math.isclose(quote, float(row["ProfitBenchmark"])):
        raise ValueError("Inconsistent quote")
    route = tuple(edge["have"] for edge in loop["path"])
    directed = {(o["give"], o["take"]) for o in orders}
    if not route or not set(zip(route, route[1:] + route[:1])) <= directed:
        raise ValueError("Invalid route")
    pairs = planner.normalize(directed)
    pairs |= {(planner.DIV, n) for n in net if n != planner.DIV}
    label = "All orders filled"
    if any(o["status"] == "Partial" for o in orders):
        label = "Partial fill and a replacement" if len(orders) > len(plan) else "Partial fill accounted"
    elif any(o["status"] == "Cancelled" for o in orders):
        label = "Includes cancellation"
    return Idea(key + (row.get("UpdatedUTC"),), int(row["ScanID"]), when, route, frozenset(pairs),
                quote, debits-credits, mark=value, net=tuple((n, v) for n, v in net.items() if v),
                refunded=credits, fills=label)


def winners(profile):
    """The local ledger is one reviewed source. Missing history is never a loss."""
    attempts = {}
    disputed = set()
    receipts = defaultdict(set)
    for row in trade_log.history(profile):
        key = trade_log.key(row)
        if attempts.setdefault(key, row) != row:
            disputed.add(key)
        try:
            for receipt in trade_log._receipts(row):
                receipts[receipt].add(key)
        except INVALID:
            disputed.add(key)
    for owners in receipts.values():
        if len(owners) > 1:
            disputed.update(owners)
    counts = Counter()
    rows = []
    for key, row in attempts.items():
        if key in disputed:
            counts["Review"] += 1
        elif row.get("Status") != "Verified":
            counts["Matched" if row.get("Status") == "Matched" else "Review"] += 1
        else:
            try:
                item = _winner(row)
                if item:
                    rows.append(item)
            except INVALID:
                counts["Review"] += 1
    return sorted(rows, key=lambda row: row.at, reverse=True), counts
