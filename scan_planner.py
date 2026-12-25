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
LEGACY_BASKET = "Legacy Alchemy + Vaal"
# Explicit fixed presets only. Broad comes from Market Intelligence's pooled choice.
OPTIONS = {LEGACY_BASKET: len(CROSSES), "Vaal": 5, "Alchemy": 3, "Starter": 1}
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


def discovery(request):
    """Only manual portfolio discovery can retain a quarantined market."""
    return bool(request and request.get("policy") == POLICY
                and request.get("mode") == "discovery" and not request.get("selected"))


def book(a, b):
    if a == b:
        raise ValueError("Unsupported market")
    if DIV in (a, b):
        return (DIV, b if a == DIV else a)
    if a not in SHORT or b not in SHORT:
        for anchor in (EX, CHAOS):
            if anchor in (a, b):
                return (anchor, b if a == anchor else a)
        # One orientation for any crafting cross, independent of ownership.
        return tuple(sorted((a, b)))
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
    legs.update(book(*pair) for pair in candidate.get("comparisons", ()))
    return legs | {(DIV, k) for pair in legs for k in pair if k != DIV}


def _keep_comparisons(candidate, scanned):
    """Keep direct-sale alternatives even when a different size changes the residuals."""
    prep = candidate["legs"][:candidate["funding"]]
    sources = {candidate["route"][0]} | {x for x, _ in prep}
    outputs = set(candidate["route"]) | {y for _, y in prep}
    comparisons = {book(x, y) for x in sources for y in outputs if x != y}
    extra = (comparisons & scanned) - dependencies(candidate)
    if extra:
        candidate["comparisons"] = [list(pair) for pair in sorted(extra | normalize(candidate.get("comparisons", [])))]


def ordered_groups(pairs, pinned=(), exit_pair=None):
    """Group early picks first. Orient from the end so Want never blocks the next Have."""
    pairs = set(pairs)
    order = []
    if exit_pair:
        pairs.remove(exit_pair)
    for batch in (pairs.intersection(pinned), pairs.difference(pinned)):
        while batch:
            # Deterministic even when draft pairs arrive in arbitrary order.
            counts = {}
            for a, b in batch:
                counts[a] = counts.get(a, 0) + 1
            base = min(counts, key=lambda c: (-counts[c], c))
            group = sorted(p for p in batch if p[0] == base)
            order.extend(group)
            batch.difference_update(group)
    # Rates require Divine in Have. Keep those books together and choose
    # a safe last Want rather than reversing a benchmark to satisfy a pin.
    marks = [p for p in order if p[0] == DIV]
    order = [p for p in order if p[0] != DIV]
    following = exit_pair[0] if exit_pair else None
    oriented = [exit_pair] if exit_pair else []
    for a, b in reversed(order):
        if b == following:
            a, b = b, a
        oriented.append((a, b))
        following = a
    if marks:
        if marks[-1][1] == following:
            if len(marks) < 2:
                # Divine triangle with a Divine exit. Reverse the single
                # cross so its Have isn't the only opening benchmark's Want.
                if len(order) != 1 or not exit_pair or exit_pair[0] != DIV:
                    raise ValueError("No safe benchmark ordering")
                oriented[-1] = oriented[-1][::-1]
            else:
                marks[-1], marks[-2] = marks[-2], marks[-1]
        oriented.extend(reversed(marks))
    groups = []
    for a, b in reversed(oriented):
        if not groups or groups[-1]["base_currency"] != a:
            groups.append(dict(base_currency=a, target_currencies=[]))
        groups[-1]["target_currencies"].append(b)
    return groups


def sessions(pairs, exit_pair=None):
    """Group by Have. Avoid selecting the previous Want as the next Have.

    For a refresh put the final order's market last, splitting its group
    only if needed. No swaps, reversed screenshots or extra game shortcuts.
    """
    if any(a not in SHORT for a, _ in pairs):
        return ordered_groups(pairs, exit_pair=exit_pair)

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


def decision(request, ranked, *, compare_sales=True, review_only=False):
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
    if matches and not review_only:
        winner = matches[0]
        if selected.get("preference") == "profit":
            winner = max(matches, key=lambda r: (r["profit_benchmark"], -r["gold_cost"]))
            winner = dict(winner, preference="profit")
    if winner:
        ideas = [summarize(winner)]
    if compare_sales and ideas and ranked and "portfolio_change" in ranked[0]:
        scanned = normalize(request["pairs"])
        for candidate in ideas:
            _keep_comparisons(candidate, scanned)
    details = dict(mode=request["mode"], count=len(request["pairs"]), candidates=ideas,
                   previous=request["previous"], selected=selected)
    if "recheck" in request:
        details["recheck"] = request["recheck"]
    if "option" in request:
        details["option"] = request["option"]
    if "preview_ref" in request:
        details["preview_ref"] = request["preview_ref"]
    if "discovery_ref" in request:
        details["discovery_ref"] = request["discovery_ref"]
    if not winner and previews:
        details["previews"] = previews
    return winner, details


def normalize(pairs):
    result = set()
    for pair in pairs:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2 or
                any(not isinstance(c, str) or not c.strip() or c.strip() != c for c in pair)):
            raise ValueError("A market needs two full currency names.")
        result.add(book(*pair))
    return result


def draft_pairs(draft):
    chosen = normalize(draft["pairs"])
    if not chosen:
        raise ValueError("Add a market first.")
    pinned = normalize(draft.get("pinned", []))
    if not pinned <= chosen:
        raise ValueError("A pinned market is missing.")
    marks = {(DIV, c) for pair in chosen for c in pair if c != DIV}
    return chosen, marks - chosen, pinned


def prepare(shared_config, previous, crosses, selected=None, *, source=None, target=None, legacy=False,
            draft=None, recheck=None, discovery_ref=None, preview_ref=None, option=None):
    if target and (not source or target not in ANCHORS or target == source or selected):
        raise ValueError("Choose a different liquidation target")
    if draft is not None:
        if legacy or selected or target:
            raise ValueError("A draft can only prepare discovery.")
        chosen, marks, pinned = draft_pairs(draft)
        pairs = chosen | marks
        if source:
            pairs |= {book(a, b) for a, b in permutations((*ANCHORS, source), 2) if a != b}
    elif source and not selected:
        pairs = {book(a, b) for a, b in permutations((*ANCHORS, source), 2) if a != b}
        if not target:
            pairs |= markets(crosses)
    else:
        pairs = dependencies(selected) if selected else markets(crosses)
    groups = (ordered_groups(pairs, pinned) if draft is not None else
              sessions(pairs, book(*selected["legs"][-1]) if selected else None))
    request = dict(previous=previous, baseline=shared_config, selected=selected,
                   mode="consolidate" if target else "refresh" if selected else "discovery",
                   pairs=protocol.pairs({"trade_sessions": groups}))
    if not legacy:
        request.update(policy=POLICY, source=source, target=target)
    if recheck is not None:
        if (not selected or source or legacy or not isinstance(recheck, dict)
                or set(recheck) != {"session", "scan_id", "timestamp", "attempt_id", "plan_id"}
                or not planned(recheck["session"]) or type(recheck["scan_id"]) is not int
                or not 0 <= recheck["scan_id"] <= previous
                or not all(isinstance(recheck[k], str) and recheck[k] for k in ("timestamp", "attempt_id", "plan_id"))):
            raise ValueError("Invalid saved plan identity.")
        request["recheck"] = recheck
    if option is not None:
        if (not selected or source or legacy or recheck or discovery_ref or preview_ref
                or set(option) != {"kind", "source", "revision", "terms"}
                or option["kind"] not in ("backup", "same") or not option["revision"]
                or not option["terms"] or [[o["give"], o["take"]] for o in option["terms"]] != selected["legs"]):
            raise ValueError("Invalid focused alternative.")
        request["option"] = option
    if preview_ref is not None:
        if (not selected or source or legacy or recheck or discovery_ref
                or set(preview_ref) != {"scan_id", "capture_id", "revision", "index", "digest"}
                or preview_ref["scan_id"] != previous):
            raise ValueError("Invalid preliminary reference.")
        request["preview_ref"] = dict(preview_ref)
    if discovery_ref is not None:
        ref = discovery_ref
        if (not selected or source or legacy or recheck or not isinstance(ref, dict)
                or set(ref) != {"session", "scan_id", "timestamp", "index"} or not planned(ref["session"])
                or type(ref["scan_id"]) is not int or not 0 <= ref["scan_id"] < previous
                or type(ref["index"]) is not int or ref["index"] < 0
                or not isinstance(ref["timestamp"], str) or not ref["timestamp"]):
            raise ValueError("Invalid discovery shortlist reference.")
        request["discovery_ref"] = dict(ref)
    if draft is not None:
        request["draft"] = dict(pairs=[list(p) for p in sorted(chosen)],
                                pinned=[list(p) for p in sorted(pinned)])
        if "title" in draft:
            title = draft["title"]
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 96:
                raise ValueError("Invalid search title.")
            request["draft"]["title"] = title.strip()
    return request


def effective(request, baseline):
    """Recompile at capture and analysis. Never trust supplied ordering or caps."""
    if request["baseline"] != baseline:
        raise ValueError("Checklist or limits changed. Review the next scan.")
    crosses = [p for p in request["pairs"] if tuple(p) in CROSSES]
    selected = request["selected"]
    legacy = "policy" not in request
    if prepare(baseline, request["previous"], crosses, selected, source=request.get("source"),
               target=request.get("target"), legacy=legacy, draft=request.get("draft"),
               recheck=request.get("recheck"), discovery_ref=request.get("discovery_ref"),
               preview_ref=request.get("preview_ref"), option=request.get("option")) != request:
        raise ValueError("Scan plan changed. Prepare another scan.")
    pairs = set(map(tuple, request["pairs"]))
    exit_pair = book(*selected["legs"][-1]) if selected else None
    if "draft" in request:
        groups = ordered_groups(normalize(request["pairs"]), normalize(request["draft"]["pinned"]))
    else:
        # General crafting refreshes may have reversed an edge to close the route.
        groups = sessions(dependencies(selected) if selected else pairs, exit_pair)
    config = dict(baseline, number_of_cycles=1, trade_sessions=groups)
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


def _verify_shortlist(profile, session, request, current):
    """Pin a saved discovery choice, never a preview, comparison or resized estimate."""
    ref = request["discovery_ref"]
    scan, index = ref["scan_id"], ref["index"]
    if ref["session"] != session or current.get("scan_id") != request["previous"]:
        raise ValueError("Shortlist superseded. Review the latest scan.")
    base = path(profile, session, scan)
    saved = protocol.read(base.with_suffix(".result.json"))
    plan = saved["plan"]
    original = snapshot(profile, session, scan)
    coverage = protocol.read(base.with_suffix(".coverage.json"))
    if (not discovery(original) or saved.get("session") != session or saved.get("scan_id") != scan
            or saved.get("timestamp") != ref["timestamp"] or saved.get("problem") or saved.get("replay")
            or saved.get("waiting_balance") or plan.get("mode") != "discovery"
            or index >= len(plan["candidates"]) or request["selected"] != plan["candidates"][index]
            or coverage["session"] != session or coverage["scan_id"] != scan
            or coverage["status"] not in ("complete", "partial")
            or ((coverage["status"] == "partial" or "coverage" in saved) and saved.get("coverage") != coverage)
            or [m["pair"] for m in coverage["markets"]] != original["pairs"]):
        raise ValueError("Discovery shortlist changed. Review the original result.")
    # A second ordinary refresh references the first refresh, whose size
    # may have changed. Follow only the exact saved choices in this chain.
    while current["scan_id"] > scan:
        previous = current["plan"]
        link = previous.get("discovery_ref")
        number = previous["previous"]
        if (current.get("problem") or current.get("waiting_balance") or current.get("replay")
                or previous.get("mode") != "refresh" or previous.get("recheck")
                or number != current["scan_id"] - 1):
            raise ValueError("Shortlist superseded. Review the latest scan.")
        if previous.get("option"):
            import desk_choices
            if desk_choices.shortlist_source(profile, session, current) != saved:
                raise ValueError("Alternative is unrelated to this shortlist.")
            break
        if link:
            pos = link.get("index")
            if (type(pos) is not int or not 0 <= pos < len(plan["candidates"])
                    or link != dict(ref, index=pos) or previous["selected"] != plan["candidates"][pos]):
                raise ValueError("Shortlist reference changed.")
            break
        current = saved if number == scan else protocol.read(path(profile, session, number).with_suffix(".result.json"))
        if (current["session"] != session or current["scan_id"] != number
                or previous["selected"] not in current["plan"]["candidates"]):
            raise ValueError("Unrelated shortlist. Review the latest scan.")
    candidate = dict(request["selected"])
    _keep_comparisons(candidate, normalize(original["pairs"]))
    required = dependencies(candidate)
    usable = {book(*m["pair"]) for m in coverage["markets"] if m["status"] == "verified"}
    if not required <= usable or not required <= normalize(request["pairs"]):
        raise ValueError("Shortlist is missing required markets. Repair discovery.")


def bind(profile, shared, session, scan, request, *, handoff=None):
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
    if "option" in request:
        import desk_choices
        record = read_json(shared / "arbitrage_alert.json")
        if not matches_run(record, state, session) or state.get("phase") != "finished":
            raise ValueError("Alternative superseded. Review the latest result.")
        desk_choices.validate(profile, session, request, record, state)
    elif "preview_ref" in request:
        from early_check import check_source
        if state.get("session") != session:
            raise ValueError("Discovery session changed.")
        check_source(profile, state, request, handoff)
    elif "recheck" in request:
        from desk_routes import verify_recheck
        verify_recheck(profile, request)
    elif "discovery_ref" in request:
        record = read_json(shared / "arbitrage_alert.json")
        if not matches_run(record, state, session) or state.get("phase") != "finished":
            raise ValueError("Shortlist superseded. Review the current scan.")
        _verify_shortlist(profile, session, request, record)
    elif request["selected"]:
        record = read_json(shared / "arbitrage_alert.json")
        if (not matches_run(record, state, session)
                or request["selected"] not in record["plan"]["candidates"]):
            raise ValueError("Refresh target superseded. Review the current scan.")
        prior = path(profile, session, previous)
        coverage = record.get("coverage") or {}
        saved = protocol.read(prior.with_suffix(".coverage.json"), {})
        if coverage.get("status") == "partial" or saved.get("status") == "partial":
            if saved != coverage or record != protocol.read(prior.with_suffix(".result.json")):
                raise ValueError("Partial discovery verification changed. Rescan.")
            original = snapshot(profile, session, previous)
            usable = {book(*m["pair"]) for m in saved["markets"] if m["status"] == "verified"}
            candidate = dict(request["selected"])
            _keep_comparisons(candidate, normalize(original["pairs"]))
            if (original["mode"] != "discovery" or saved["session"] != session or saved["scan_id"] != previous
                    or [m["pair"] for m in saved["markets"]] != original["pairs"]
                    or not dependencies(candidate) <= usable
                    or not dependencies(candidate) <= normalize(request["pairs"])):
                raise ValueError("Incomplete route evidence. Repair missing markets first.")
    supported_names = supported()
    for name in {c for pair in request["pairs"] for c in pair}:
        if name not in supported_names:
            raise ValueError(f"Missing selector or fee for {name}")
    target = path(profile, session, scan)
    target.parent.mkdir(parents=True, exist_ok=True)
    protocol.write(target, dict(session=session, scan_id=scan, request=request, coverage_required=True))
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
    if "option" in request:
        import desk_choices
        desk_choices.validate(profile, state["session"], request)
    return effective(request, baseline), request
