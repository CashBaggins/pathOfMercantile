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


def planned(session):
    return isinstance(session, str) and session.startswith("desk-") and session[5:].isalnum()


def book(a, b):
    if a == b or a not in SHORT or b not in SHORT:
        raise ValueError("Unsupported market")
    if DIV in (a, b):
        return (DIV, b if a == DIV else a)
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
    return markets(legs.intersection(CROSSES)) | legs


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
    return dict(route=[e["have"] for e in loop["path"]],
                legs=[[o["give"], o["take"]] for o in loop["orders"]],
                investment=loop["investment"], gold=int(loop["gold_cost"]),
                profit=loop["profit_benchmark"], efficiency=loop["efficiency"])


def decision(request, ranked):
    """Only the selected directed route and funding legs can clear refresh."""
    selected = request.get("selected")
    distinct = {}
    winner = None
    for loop in ranked:
        candidate = summarize(loop)
        if request["mode"] == "refresh" and selected and all(
                candidate[k] == selected[k] for k in ("route", "legs")):
            winner = loop
            break
        # Prefer different opportunities to displaying three rotations of one loop.
        route = candidate["route"]
        cycle = min(tuple(route[i:] + route[:i]) for i in range(len(route)))
        distinct.setdefault(cycle, candidate)
    ideas = list(distinct.values())[:3]
    if winner:
        ideas = [summarize(winner)]
    details = dict(mode=request["mode"], count=len(request["pairs"]), candidates=ideas,
                   previous=request["previous"], selected=selected)
    return winner, details


def prepare(shared_config, previous, crosses, selected=None):
    pairs = dependencies(selected) if selected else markets(crosses)
    groups = sessions(pairs, book(*selected["legs"][-1]) if selected else None)
    return dict(previous=previous, baseline=shared_config, selected=selected,
                mode="refresh" if selected else "discovery",
                pairs=protocol.pairs({"trade_sessions": groups}))


def effective(request, baseline):
    """Recompile at capture and analysis. Never trust supplied ordering or caps."""
    if request["baseline"] != baseline:
        raise ValueError("Checklist or limits changed. Review the next scan.")
    crosses = [p for p in request["pairs"] if p[0] != DIV]
    selected = request["selected"]
    if prepare(baseline, request["previous"], crosses, selected) != request:
        raise ValueError("Scan plan changed. Prepare another scan.")
    pairs = set(map(tuple, request["pairs"]))
    exit_pair = book(*selected["legs"][-1]) if selected else None
    config = dict(baseline, number_of_cycles=1, trade_sessions=sessions(pairs, exit_pair))
    if expected_pairs(config) != pairs:
        raise ValueError("Inconsistent market set")
    return config


def path(profile, session, scan):
    if not planned(session) or type(scan) is not int or scan < 0:
        raise ValueError("Invalid desktop scan identity")
    return Path(profile) / "live" / "plans" / f"{session}-{scan}.json"


def bind(profile, shared, session, scan, request):
    """Last gate before capture. Pin a single scanner session and counter."""
    baseline = read_json(shared / "trade_config.json")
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
    selectors = read_json(ROOT / "game_config.json")["currency_name_templates"]
    fees = read_json(ROOT / "currency_gold_lookup.json")
    for name in {c for pair in request["pairs"] for c in pair}:
        if name not in selectors or not (ROOT / selectors[name]).is_file() or not fees.get(name):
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
