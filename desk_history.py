"""Local, read-only discovery ideas. Only market names can leave this view for a new scan."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
import math

import desk_assessment
import desk_completion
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
    stamp: str = ""
    prep: int | None = None


@dataclass(frozen=True)
class Idea:
    identity: tuple
    scan: int
    at: datetime
    route: tuple
    markets: frozenset
    quote: float | None
    gold: int | None
    size: int | None = None
    verified: int = 0
    requested: int = 0
    check: Check | None = None
    mark: float | None = None
    net: tuple = ()
    refunded: int = 0
    fills: str = ""
    basis: str = "Verified"
    quoted_gold: int | None = None
    prep: int | None = None
    earlier: tuple = ()
    confirmed: str = ""
    outcome: str = ""
    declaration: str = ""

    @property
    def winner(self):
        """An unknown return can accompany a player confirmation. A known non-gain cannot."""
        if self.basis == "Disputed" or self.outcome not in ("", "profit"):
            return False
        if self.mark is not None:
            return _positive(self.mark)
        return bool(self.confirmed or self.basis == "Reported")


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
    if _time(saved["timestamp"]) < original.at:
        return
    outcome = Check(scan, "Unknown", stamp=saved["timestamp"])
    if (plan["selected"] == selected and original.markets <= usable and len(usable) == plan["count"]):
        status = (desk_assessment.read(saved) or {}).get("status")
        if status == "selection_unavailable" and saved["profitable"] is False and not plan["candidates"]:
            outcome = Check(scan, "Gone", stamp=saved["timestamp"])
        elif desk_assessment.official(saved) and plan["candidates"]:
            bid = plan["candidates"][0]
            if bid["route"] == selected["route"] and _supported(bid, usable):
                outcome = Check(scan, "Rechecked", bid["profit"], bid["investment"], bid["gold"],
                                saved["timestamp"], _amount(bid, "funding_gold"))
    earlier = original.earlier + ((original.check,) if original.check else ())
    choices[key] = index, replace(original, check=outcome, earlier=earlier)


def _amount(item, key):
    value = item.get(key)
    if type(value) in (int, float) and math.isfinite(value) and value >= 0 and int(value) == value:
        return int(value)


def opportunities(profile, *, coverage=None):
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
            if coverage is not None:
                coverage[session, scan] = frozenset(usable)
            for index, item in enumerate(saved["plan"]["candidates"]):
                try:
                    books = _supported(item, usable)
                    key = session, scan, _terms(item)
                    idea = Idea((session, scan, stamp, key[2]), scan, when, tuple(item["route"]), books,
                                item["profit"], item["gold"], item["investment"], len(usable), len(req["pairs"]),
                                quoted_gold=item["gold"], prep=_amount(item, "funding_gold"))
                    choices.setdefault(key, (index, idea))
                except INVALID:
                    skipped += 1
        except INVALID:
            skipped += 1
    rows = sorted((idea for _, idea in choices.values()), key=lambda row: row.at, reverse=True)
    return rows, skipped


def _financial_alert(row):
    alert = json.loads(row["Prediction"])
    key = trade_log.key(row)
    if (key != (str(alert["scan_id"]), alert["session"], alert["timestamp"]) or not alert["session"]
            or alert.get("replay") or alert.get("profitable") is not True):
        raise ValueError("Wrong alert")
    return alert


def _confirmed_result(row, state):
    """Confirmed wallet totals apply to a completed attempt, never to individual fills."""
    alert = _financial_alert(row)
    evidence = json.loads(row["Evidence"])
    net, fees = evidence["net"], evidence["fees"]
    if (not evidence.get("clean") or evidence.get("unobserved") or not net
            or not isinstance(fees, list) or not fees or not all(_integer(v) for v in fees)
            or not all(_integer(v) for v in net.values())):
        raise ValueError("Incomplete confirmed totals")
    charged, refunded = -sum(v for v in fees if v < 0), sum(v for v in fees if v > 0)
    # Use the ledger's frozen-rate calculation. This pure formatter never stores a row.
    expected = trade_log.result(row, "Confirmed", net, charged, refunded)
    if (json.loads(row["ActualNet"]) != net or any(row[k] != expected[k] for k in
            ("Charged", "Refunded", "ActualGold", "MarkDiv"))):
        raise ValueError("Conflicting confirmed totals")
    mark = float(expected["MarkDiv"]) if expected["MarkDiv"] else None
    if mark is not None and not math.isfinite(mark):
        raise ValueError("Invalid confirmed valuation")
    outcome = ""
    if mark is None and max(net.values()) <= 0:
        outcome = "loss" if any(net.values()) else "break_even"
    return replace(_from_plan(alert, state), basis="Confirmed", mark=mark, outcome=outcome,
                   gold=charged-refunded, refunded=refunded, net=tuple((n, v) for n, v in net.items() if v))


def _verified_result(row):
    alert = _financial_alert(row)
    loop = alert["best_loop"]
    key = trade_log.key(row)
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
        label = "Partial · replaced" if len(orders) > len(plan) else "Partial fill accounted"
    elif any(o["status"] == "Cancelled" for o in orders):
        label = "Includes cancellation"
    return Idea(key + (row.get("UpdatedUTC"),), int(row["ScanID"]), when, route, frozenset(pairs),
                quote, debits-credits, mark=value, net=tuple((n, v) for n, v in net.items() if v),
                refunded=credits, fills=label, size=_amount(loop, "investment"),
                quoted_gold=_amount(loop, "gold_cost"), prep=_amount(loop, "funding_gold"))


def _reviewed(profile, row):
    """Private discovery annotations never certify settlement or supply executable terms."""
    scan, session, stamp = row["scan"], row["session"], row["alert_utc"]
    if not row["source"].strip() or row["basis"] not in ("Reported", "Reconstructed", "Completed"):
        raise ValueError("Unknown source")
    saved = files.read(planner.path(profile, session, scan).with_suffix(".result.json"))
    if ((saved["session"], saved["scan_id"], saved["timestamp"]) != (session, scan, stamp)
            or saved.get("replay") or saved.get("problem") or saved["plan"]["mode"] != "refresh"):
        raise ValueError("Mismatched historical alert")
    # The reviewed record gives the observed circuit. Link only to its actual historical search.
    # A price or quantity from this quote never substitutes for the player's result.
    route = tuple(row["route"])
    item, = [i for i in saved["plan"]["candidates"] if tuple(i["route"]) == route]
    req = planner.snapshot(profile, session, scan)
    if req["mode"] != "refresh" or req.get("target") or saved["plan"]["selected"] != req["selected"]:
        raise ValueError("Unrelated focused search")
    books = _supported(item, planner.normalize(req["pairs"]))
    changes = row.get("net", {})
    currencies = set().union(*books)
    if any(not _integer(qty) or name not in currencies for name, qty in changes.items()):
        raise ValueError("Invalid historical movement")
    gold = row.get("gold")
    if gold is not None and (not _integer(gold) or gold < 0):
        raise ValueError("Invalid historical cost")
    if row["basis"] == "Reconstructed":
        if not changes or not all(_positive(saved["rates"][name]) for name in changes):
            raise ValueError("Missing rates or signed quantities")
        mark = math.fsum(saved["rates"][name]*qty for name, qty in changes.items())
        if not _positive(mark):
            raise ValueError("No reconstructed gain")
    elif row["basis"] == "Reported":
        mark = row.get("estimate_div")
        if mark is not None and not _positive(mark):
            raise ValueError("Invalid reported estimate")
    else:
        mark = None
    key = str(scan), session, stamp, row["source"]
    return Idea(key, scan, _time(stamp), route, books, item["profit"], gold, mark=mark, basis=row["basis"],
                net=tuple((n, v) for n, v in changes.items() if v), size=item["investment"],
                quoted_gold=item["gold"], prep=_amount(item, "funding_gold"))


def _additional(profile, ledger, counts):
    """One current statement per attempt. Ledger verification supersedes a historical statement."""
    data = files.read(profile / "live" / "discovery-outcomes.json", {})
    if not data:
        return []
    meta = files.read(profile / "league.json")
    if (data["version"] != 1 or data["league"] != meta["league"] or data["start_utc"] != meta["start_utc"]
            or not isinstance(data["rows"], list)):
        raise ValueError("Wrong discovery history")
    unique = {}
    conflicts = set()
    for entry in data["rows"]:
        try:
            key = str(entry["scan"]), entry["session"], entry["alert_utc"]
            if unique.setdefault(key, entry) != entry:
                conflicts.add(key)
        except INVALID:
            counts["Missing"] += 1
    rows = []
    settled = desk_completion.alert_index(k for k, r in ledger.items() if r.get("Status") in ("Verified", "Confirmed"))
    for key, row in unique.items():
        if key in conflicts:
            counts["Missing"] += 1
            continue
        try:
            if (key[0], key[1], desk_completion.utc(key[2])) not in settled:
                rows.append(_reviewed(profile, row))
        except INVALID:
            counts["Missing"] += 1
    return rows


def _from_plan(record, state):
    """Recover only the route and its dependencies, never a payout, from a quote."""
    loop = record["best_loop"]
    route = tuple(edge["have"] for edge in loop["path"])
    if (len(route) < 2 or len(set(route)) != len(route) or record.get("replay")
            or (record.get("plan") or {}).get("mode", "refresh") != "refresh"):
        raise ValueError("Unidentified route")
    legs = [(o["give"], o["take"]) for o in loop["orders"]]
    if not set(zip(route, route[1:] + route[:1])) <= set(legs):
        raise ValueError("Mismatched path")
    pairs = planner.dependencies(dict(route=route, legs=legs))
    for item in record.get("plan", {}).get("candidates", ()):
        if tuple(item["route"]) == route:
            pairs.update(planner.dependencies(item))
    return Idea(desk_completion.identity(record) + (state["id"],), record["scan_id"],
                _time(record["timestamp"]), route, frozenset(pairs), loop.get("profit_benchmark"),
                None, size=_amount(loop, "investment"), basis="Completed",
                quoted_gold=_amount(loop, "gold_cost"), prep=_amount(loop, "funding_gold"))


def _user_results(rows, entries, ledger, counts, disputed):
    indexed = {row.identity[:3]: row for row in rows}
    for key, (record, state) in entries.items():
        prior = indexed.get(key)
        # A targeted correction also supersedes the corresponding legacy assertion.
        if prior and prior.basis == "Reported" and any(r["source"] == "reviewed" for r in state.get("reports", ())):
            if not any(f["source"] == "reviewed" and f["field"] == "completed" for f in state["facts"]):
                del indexed[key]
                prior = None
            elif not any(f["source"] == "reviewed" and f["field"] == "profit" for f in state["facts"]):
                prior = indexed[key] = replace(prior, mark=None)
        # A reviewed historical estimate never overrides a more specific player report
        # or a measured result. Keep its route, without recycling its gain or costs.
        direct = dict(state, facts=[f for f in state.get("facts", ()) if f.get("source") != "reviewed"])
        stated = desk_completion.result(direct)
        measured = prior and prior.basis in ("Verified", "Confirmed")
        if not state["complete"] and not (measured and stated):
            continue
        confirmed = desk_completion.source(state) if state["complete"] else ""
        counts["User"] += bool(confirmed)
        reports = direct if measured or stated else state
        outcome = desk_completion.result(reports) or ""
        try:
            if "best_loop" not in record and key in ledger and ledger[key].get("Prediction"):
                candidate = json.loads(ledger[key]["Prediction"])
                if desk_completion.identity(candidate) == key and desk_completion.compatible(state, candidate):
                    record = candidate
            if measured:
                actual = json.loads(ledger[key]["Prediction"])
                if not desk_completion.compatible(state, actual):
                    if not confirmed:
                        continue
                    counts["Review"] += 1
                    prior = None  # Never attribute economics from incompatible plans.
                    del indexed[key]
            elif prior and stated in ("loss", "break_even", "disputed"):
                prior = replace(prior, basis="Completed", mark=None, net=(), gold=None)
            idea = prior or _from_plan(record, state)
            if key in disputed:
                idea = replace(idea, mark=None, net=(), gold=None, basis="Disputed")
            elif prior and (prior.mark is not None or prior.outcome):
                observed = prior.outcome or ("profit" if prior.mark > 0 else "loss" if prior.mark < 0 else "break_even")
                if outcome and outcome != observed:
                    # Keep both sources in Trade history. A disputed result cannot enter a pool.
                    counts["Review"] += 1
                    idea = replace(idea, mark=None, net=(), gold=None, basis="Disputed")
                else:
                    outcome = observed
            indexed[key] = replace(idea, confirmed=confirmed, outcome=outcome,
                                   declaration=desk_completion.reported_amount(reports))
        except INVALID:
            # Keep the attempt visible, without manufacturing a currency path.
            counts["No route"] += 1
            indexed[key] = Idea(key + (state["id"],), int(key[0]), _time(key[2]),
                                (), frozenset(), None, None, basis="Disputed" if key in disputed else "Completed",
                                confirmed=confirmed, outcome=outcome,
                                declaration=desk_completion.reported_amount(reports))
    return list(indexed.values())


def outcomes(profile, *, only_winners=False):
    """Keep all completed evidence for history, even when a result is ineligible for Winners."""
    attempts = {}
    disputed = set()
    receipts = defaultdict(set)
    counts = Counter()
    try:
        records = trade_log.history(profile)
    except INVALID:
        counts["Ledger unavailable"] += 1
        records = []
    for row in records:
        key = trade_log.key(row)
        if attempts.setdefault(key, row) != row:
            disputed.add(key)
        try:
            for receipt in trade_log._receipts(row):
                receipts[receipt].add(key)
        except INVALID:
            disputed.add(key)
    try:
        entries = desk_completion.entries(profile, attempts)
        if any(s.get("read_issues") for _, s in entries.values()):
            counts["Reports unavailable"] += 1
    except INVALID:
        entries = {}
        counts["Reports unavailable"] += 1
    for owners in receipts.values():
        if len(owners) > 1:
            disputed.update(owners)
    rows = []
    for key, row in attempts.items():
        if key in disputed:
            counts["Review"] += 1
            continue
        status = row.get("Status")
        try:
            if status == "Verified":
                rows.append(_verified_result(row))
            elif status == "Confirmed" and key in entries and entries[key][1]["complete"]:
                rows.append(_confirmed_result(row, entries[key][1]))
            else:
                counts["Matched" if status == "Matched" else "Review"] += 1
        except INVALID:
            disputed.add(key)
            counts["Review"] += 1
    try:
        rows.extend(_additional(profile, attempts, counts))
    except INVALID:
        counts["Missing"] += 1
    rows = _user_results(rows, entries, attempts, counts, disputed)
    if only_winners:
        rows = [row for row in rows if row.winner]
        counts["User"] = sum(bool(row.confirmed) for row in rows)
        counts["No route"] = sum(not row.route for row in rows)
    counts.update(row.basis for row in rows)
    return sorted(rows, key=lambda row: row.at, reverse=True), counts


def winners(profile):
    """Winner-only consumers use the very same eligibility rule as the route browser."""
    return outcomes(profile, only_winners=True)
