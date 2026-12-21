"""One manual hotkey, one desktop request. The shared preset stays untouched."""
from itertools import permutations
from pathlib import Path

import scan_protocol as protocol
from ascan_settings import ROOT, expected_pairs, matches_run, read_json


DIV, EX, CHAOS, ALCH, VAAL = (
    "Divine Orb", "Exalted Orb", "Chaos Orb", "Orb of Alchemy", "Vaal Orb")
SHORT = {DIV: "Div", EX: "Ex", CHAOS: "Chaos", ALCH: "Alch", VAAL: "Vaal"}
# A market has one physical orientation and supplies both sides. Match the
# existing Vaal preset, plus the missing Alchemy/Vaal cross.
CROSSES = ((CHAOS, EX), (EX, ALCH), (CHAOS, ALCH),
           (CHAOS, VAAL), (EX, VAAL), (ALCH, VAAL))
OPTIONS = {"Broad": 6, "Vaal": 5, "Alchemy": 3, "Starter": 1}
ANCHORS = (DIV, EX, CHAOS)
POLICY = "portfolio-v1"


def coverage():
    selectors = read_json(ROOT / "game_config.json")["currency_name_templates"]
    fees = read_json(ROOT / "currency_gold_lookup.json")
    return ({name for name, file in selectors.items() if (ROOT / file).is_file()},
            {name for name, fee in fees.items() if type(fee) is int and fee > 0})


def supported():
    selectors, fees = coverage()
    return selectors & fees


def label(name):
    return SHORT.get(name, name.removeprefix("Orb of ").removesuffix(" Orb"))


def planned(session):
    return isinstance(session, str) and session.startswith("desk-") and session[5:].isalnum()


def book(a, b):
    if a == b:
        raise ValueError("Unsupported market")
    if DIV in (a, b):
        return (DIV, b if a == DIV else a)
    if a not in SHORT or b not in SHORT:
        for anchor in (EX, CHAOS):
            if anchor in (a, b):
                return (anchor, b if a == anchor else a)
        raise ValueError("Unsupported cross")
    return (a, b) if (a, b) in CROSSES else (b, a)


def markets(crosses):
    """Each cross needs both direct Divine marks, even for a non-Divine start."""
    pairs = set(map(tuple, crosses))
    if not pairs or not pairs.issubset(CROSSES):
        raise ValueError("Select at least one supported cross.")
    return pairs | {(DIV, c) for pair in pairs for c in pair}


def dependencies(candidate):
    legs = {book(*edge) for edge in candidate["legs"]}
    route = candidate["route"]
    legs.update(book(a, b) for a, b in zip(route, route[1:] + route[:1]))
    return legs | {(DIV, k) for pair in legs for k in pair if k != DIV}


def sessions(pairs, exit_pair=None):
    """Group by Have. Avoid selecting the previous Want as the next Have.

    For a refresh put the final order's market last, splitting its group
    only if needed. No swaps, reversed screenshots or extra game shortcuts.
    """
    def grouped(remaining, final):
        bases = [c for c in SHORT if any(a == c for a, _ in remaining)]
        # Prefer Divine first for discovery. Merge the last order into its
        # Have group on refresh when that is a safe picker transition.
        orders = permutations(bases)
        if final in bases:
            orders = sorted(orders, key=lambda x: x[-1] != final)
        for order in orders:
            result = []
            for base, following in zip(order, (*order[1:], final)):
                wants = [b for b in SHORT if (base, b) in remaining]
                wants.extend(sorted(b for a,b in remaining if a == base and b not in SHORT))
                if wants[-1] == following:
                    if len(wants) == 1:
                        break
                    wants.reverse()
                result.append(dict(base_currency=base, target_currencies=wants))
            else:
                return result
        raise ValueError("No safe market ordering")

    if exit_pair is None:
        return grouped(pairs, None)
    base, target = exit_pair
    result = grouped(pairs - {exit_pair}, base)
    if result and result[-1]["base_currency"] == base:
        result[-1]["target_currencies"].append(target)
    else:
        result.append(dict(base_currency=base, target_currencies=[target]))
    return result


def estimate(groups):
    # Scan Lab medians, seconds to the result. No allowance for OCR fallback.
    count = sum(len(s["target_currencies"]) for s in groups)
    return round(28 + 6.9 * (count - 1) + 3.04 * (len(groups) - 1))


def summarize(loop):
    """Carry route identity and comparison figures, never old order instructions."""
    summary = dict(route=[e["have"] for e in loop["path"]],
                legs=[[o["give"], o["take"]] for o in loop["orders"]],
                investment=loop["investment"], gold=int(loop["gold_cost"]),
                profit=loop["profit_benchmark"], efficiency=loop["efficiency"],
                funding=loop.get("funding_orders", 0), preference=loop.get("preference", "efficiency"))
    for key in ("funding_gold", "funding_change", "portfolio_change", "sale_premium",
                "composition_change", "trading_surplus", "surplus"):
        if key in loop:
            summary[key] = loop[key]
    return summary


def marginal(ideas, index):
    """Compare the selected quote with the nearest less costly alternative."""
    if index is None:
        return None
    current = ideas[index]
    alternatives = [(c["gold"], c["profit"], i) for i, c in enumerate(ideas)
                    if c["gold"] < current["gold"] and c["profit"] < current["profit"]]
    if not alternatives:
        return None
    gold, profit, i = max(alternatives)
    extra = current["gold"] - gold
    return i, extra, (current["profit"] - profit)*1e6/extra


def decision(request, ranked):
    """Only the selected directed route and funding legs can clear refresh."""
    selected = request.get("selected")
    distinct = {}
    winner = None
    matches = []
    for loop in ranked:
        candidate = summarize(loop)
        if request["mode"] == "refresh" and selected and all(
                candidate[k] == selected[k] for k in ("route", "legs")) and (
                candidate["funding"] == selected.get("funding", 0)):
            matches.append(loop)
        # Prefer different opportunities to displaying three rotations of one loop.
        route = candidate["route"]
        cycle = min(tuple(route[i:] + route[:i]) for i in range(len(route)))
        distinct.setdefault(cycle, candidate)
    ideas = list(distinct.values())[:3]
    previews = []
    if ranked and "portfolio_change" in ranked[0]:
        # Surface the efficiency leader, then useful alternatives. Never silently
        # substitute a different sequence of orders for the chosen one.
        ideas = []
        def earnings(r):
            return r["profit_benchmark"], -r["gold_cost"], -len(r["orders"])

        simple = [r for r in ranked if not r["funding_orders"]]
        options = [(ranked[0], "efficiency"), (max(ranked, key=earnings), "profit")]
        if simple:
            options.append((max(simple, key=earnings), "profit"))
        options.append((min(ranked, key=lambda r: (len(r["orders"]), -r["efficiency"])), "efficiency"))
        # Each objective must reproduce the displayed size on identical books.
        # Don't label a second size of the same order sequence as its efficiency leader.
        leaders = set()
        for r in ranked:
            key = (r["path_string"], r["funding_orders"],
                   tuple((o["give"], o["take"]) for o in r["orders"]))
            if key not in leaders:
                leaders.add(key)
                options.append((r, "efficiency"))
        for row, objective in options:
            c = summarize(row)
            c["preference"] = objective
            if any((old["gold"] == c["gold"] and abs(old["profit"]-c["profit"]) < 1e-12)
                   or (old["route"] == c["route"] and old["legs"] == c["legs"]
                       and old["preference"] == objective) for old in ideas):
                continue
            if any(old["gold"] <= c["gold"] and old["profit"] >= c["profit"]
                   and len(old["legs"]) <= len(c["legs"]) for old in ideas):
                continue
            ideas.append(c)
            previews.append(row["orders"])
            if len(ideas) == 3:
                break
    if matches:
        winner = matches[0]
        if selected.get("preference") == "profit":
            winner = max(matches, key=lambda r: (r["profit_benchmark"], -r["gold_cost"]))
            winner = dict(winner, preference="profit")
    if winner:
        ideas = [summarize(winner)]
    details = dict(mode=request["mode"], count=len(request["pairs"]), candidates=ideas,
                   previous=request["previous"], selected=selected)
    if not winner and previews:
        details["previews"] = previews
    return winner, details


def prepare(shared_config, previous, crosses, selected=None, *, source=None, target=None, legacy=False):
    if target and (not source or target not in ANCHORS or target == source or selected):
        raise ValueError("Choose a different liquidation target")
    if source and not selected:
        pairs = {book(a, b) for a, b in permutations((*ANCHORS, source), 2) if a != b}
        if not target:
            pairs |= markets(crosses)
    else:
        pairs = dependencies(selected) if selected else markets(crosses)
    groups = sessions(pairs, book(*selected["legs"][-1]) if selected else None)
    request = dict(previous=previous, baseline=shared_config, selected=selected,
                   mode="consolidate" if target else "refresh" if selected else "discovery",
                   pairs=protocol.pairs({"trade_sessions": groups}))
    if not legacy:
        request.update(policy=POLICY, source=source, target=target)
    return request


def effective(request, baseline):
    """Recompile at capture and analysis. Never trust supplied ordering or caps."""
    if request["baseline"] != baseline:
        raise ValueError("Checklist or limits changed. Review the next scan.")
    crosses = [p for p in request["pairs"] if tuple(p) in CROSSES]
    selected = request["selected"]
    legacy = "policy" not in request
    if prepare(baseline, request["previous"], crosses, selected, source=request.get("source"),
               target=request.get("target"), legacy=legacy) != request:
        raise ValueError("Scan plan changed. Prepare another scan.")
    pairs = set(map(tuple, request["pairs"]))
    exit_pair = book(*selected["legs"][-1]) if selected else None
    config = dict(baseline, number_of_cycles=1, trade_sessions=sessions(pairs, exit_pair))
    if not legacy:
        config.pop("trade_limits", None)
    if expected_pairs(config) != pairs:
        raise ValueError("Inconsistent market set")
    return config


def path(profile, session, scan):
    if not planned(session) or type(scan) is not int or scan < 0:
        raise ValueError("Invalid desktop scan identity")
    return Path(profile) / "live" / "plans" / f"{session}-{scan}.json"


def record_skip(profile, record):
    """An explicit skip is evidence of a choice, never an execution or a filter."""
    from datetime import datetime, timezone
    if record.get("profitable") and planned(record.get("session")):
        file = path(profile, record["session"], record["scan_id"])
        protocol.write(file.with_suffix(".decision.json"),
                       dict(decision="skip", at=datetime.now(timezone.utc).isoformat(),
                            alert=record["timestamp"], scan_id=record["scan_id"]))


def bind(profile, shared, session, scan, request):
    """Last gate before capture. Pin a single scanner session and counter."""
    baseline = read_json(shared / "trade_config.json")
    if request.get("policy") != POLICY:
        raise ValueError("Restart the desktop desk to use portfolio sizing")
    config = effective(request, baseline)
    previous = request["previous"]
    state = protocol.read(shared / "run_state.json", {})
    processed = protocol.read(profile / "live" / "last_processed.json", {})
    if (previous != scan - 1 or state.get("last_scan_id", -1) != previous
            or processed.get("last_processed_id", -1) != previous):
        raise ValueError("Wait for the prior result and review the plan.")
    if request["selected"]:
        record = read_json(shared / "arbitrage_alert.json")
        if (not matches_run(record, state, session)
                or request["selected"] not in record["plan"]["candidates"]):
            raise ValueError("Refresh target superseded. Review the current scan.")
    supported_names = supported()
    for name in {c for pair in request["pairs"] for c in pair}:
        if name not in supported_names:
            raise ValueError(f"Missing selector or fee for {name}")
    target = path(profile, session, scan)
    target.parent.mkdir(parents=True, exist_ok=True)
    protocol.write(target, dict(session=session, scan_id=scan, request=request))
    return config


def snapshot(profile, session, scan):
    saved = read_json(path(profile, session, scan))
    request = saved["request"]
    if saved["session"] != session or saved["scan_id"] != scan or request["previous"] != scan - 1:
        raise ValueError("Wrong scan plan")
    return request


def resolve(profile, shared, state):
    baseline = read_json(shared / "trade_config.json")
    if not planned(state.get("session")):
        return baseline, None
    request = snapshot(profile, state["session"], state["last_scan_id"])
    return effective(request, baseline), request
