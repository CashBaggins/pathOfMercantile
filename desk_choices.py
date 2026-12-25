"""Optional settled desk choices. Neither a comparison nor a saved order is authority."""
from hashlib import sha256
import json

import discovery_coverage as coverage
import execution_options
import portfolio
import scan_planner as planner
import scan_protocol as protocol


def _revision(*values):
    return sha256(json.dumps(values, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def attach(books, inputs, record, evidence, pool):
    """Once per final calculation, outside the ranking and progressive paths."""
    request = inputs["request"]
    if not evidence or not evidence.get("ocr") or record.get("execution_model") != 2:
        return
    if pool:
        try:
            import market_backup
            value = market_backup.retain(request, record, pool["ranked"], pool["market"], evidence)
            if value.get("status") == "retained":
                record["market_backup"] = value
        except Exception as exc:
            print(f"[DESK] Backup unavailable: {exc}")
    if not (planner.discovery(request) or record.get("best_loop")):
        return
    try:
        import route_alternative
        for index in range(len(record["plan"]["candidates"])):
            pair = route_alternative.compare(books, inputs, record, index)
            if pair:
                revision = _revision(request, record["plan"], record["rates"], evidence, pair)
                record.setdefault("route_options", []).append(dict(pair, revision=revision))
    except Exception as exc:
        print(f"[DESK] Same-route comparison unavailable: {exc}")


def _entry(profile, session, number, current=None):
    base = planner.path(profile, session, number)
    record = current or protocol.read(base.with_suffix(".result.json"))
    report = protocol.read(base.with_suffix(".coverage.json"))
    request = planner.snapshot(profile, session, number)
    plan = record["plan"]
    signal = report["ocr"]
    if (record["session"] != session or record["scan_id"] != number or not record["timestamp"]
            or report["scan_id"] != number or report["session"] != session
            or record.get("execution_model") != 2 or record.get("policy") != planner.POLICY
            or plan["previous"] != number - 1 or request["mode"] != plan["mode"]
            or plan["mode"] not in ("discovery", "refresh")
            or any(record.get(k) for k in ("problem", "waiting_balance", "replay", "handoff"))
            or any(request.get(k) != plan.get(k) for k in ("selected", "option", "discovery_ref",
                                                          "preview_ref", "recheck"))
            or [m["pair"] for m in report["markets"]] != request["pairs"]
            or not report["capture_id"] or signal["service"] != report["service"]
            or signal["session"] != session or signal["latest_complete_scan"] != number
            or (report["status"] == "partial" and
                (not planner.discovery(request) or record.get("coverage") != report
                 or signal["status"] not in ("complete", "incomplete")))
            or report["usable"] != len(coverage.usable_pairs(report))
            or (report["status"] == "complete" and
                (signal["status"] != "complete" or report["usable"] != len(request["pairs"])))
            or report["status"] not in ("partial", "complete")):
        raise ValueError("Different assessment or incomplete evidence.")
    return request, record, report


def _choice(kind, ref, revision, value, **context):
    return dict(candidate=value["candidate"], option=dict(kind=kind, source=ref, revision=revision,
                terms=value["terms"]), **context)


def _same(entry):
    import route_alternative
    request, record, report = entry
    for raw in record.get("route_options", []):
        pair = dict(raw)
        revision = pair.pop("revision")
        source = pair["source_ref"]
        i = source["index"]
        original = pair["original"]
        value = pair["alternative"]
        plan = record["plan"]
        terms = record["best_loop"]["orders"] if record["best_loop"] else plan["previews"][i]
        if (type(i) is int and 0 <= i < len(plan["candidates"])
                and source == dict(session=record["session"], scan_id=record["scan_id"],
                                   timestamp=record["timestamp"], index=i)
                and original["candidate"] == plan["candidates"][i] and original["terms"] == terms
                and original["candidate"]["route"] == value["candidate"]["route"]
                and route_alternative.same_terms(value, value["candidate"], value["terms"])
                and planner.dependencies(value["candidate"]) <= planner.normalize(coverage.usable_pairs(report))
                and revision == _revision(request, plan, record["rates"], report, pair)):
            yield i, _choice("same", source, revision, value, pair=pair, oldest=record.get("oldest_utc"))


def _backup(entry):
    import market_backup
    request, record, report = entry
    value = record.get("market_backup")
    if value and market_backup.original_choice(request, record, report):
        return _choice("backup", value["source"], value["revision"], value, avoided=value["avoided"],
                       oldest=record.get("oldest_utc"))


def _original(profile, entry):
    """Walk actual preceding requests only. A new discovery starts a new chain."""
    session = entry[1]["session"]
    prior_backups = []
    while entry[0]["mode"] == "refresh":
        request = entry[0]
        if request.get("recheck") or request.get("preview_ref"):
            return
        prev = request["previous"]
        prior = _entry(profile, session, prev)
        if request.get("discovery_ref"):
            if request["discovery_ref"]["scan_id"] >= prev:
                return
            planner._verify_shortlist(profile, session, request, prior[1])
            entry = _entry(profile, session, request["discovery_ref"]["scan_id"])
            break
        if request.get("option"):
            opt = request["option"]
            if opt["kind"] == "backup":
                prior_backups.append((opt, request["selected"]))
            else:
                choice = dict(_same(prior))[opt["source"]["index"]]
                if choice["candidate"] != request["selected"] or choice["option"] != opt:
                    return
        elif request["selected"] not in prior[1]["plan"]["candidates"]:
            return
        entry = prior
    if prior_backups:
        original = _backup(entry)
        if not original or any(x != (original["option"], original["candidate"]) for x in prior_backups):
            return
    return entry


def options(profile, record, *, restore=None):
    """On a result change only. Missing local evidence disables only the affected option."""
    if not record or not record.get("plan") or record["plan"].get("mode") not in ("discovery", "refresh"):
        return {}
    try:
        entry = _entry(profile, record["session"], record["scan_id"], record)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {}
    found = {}
    try:
        found.update(_same(entry))
    except (ImportError, OSError, ValueError, KeyError, IndexError, AttributeError, TypeError):
        pass
    try:
        origin = _original(profile, entry)
        if restore is not None and origin and entry[0].get("option"):
            restore.update(origin[1])
        backup = origin and _backup(origin)
        if backup:
            found["backup"] = backup
    except (ImportError, OSError, ValueError, KeyError, IndexError, AttributeError, TypeError):
        pass
    return found


def shortlist_source(profile, session, current):
    """Prove the source without attributing the alternative to a ranked row."""
    entry = _entry(profile, session, current["scan_id"])
    if entry[1] == current and entry[0].get("option"):
        origin = _original(profile, entry)
        if origin:
            return origin[1]


def validate(profile, session, request, current=None, state=None):
    """Read independently at bind and revalidation. No synthetic shortlist positions."""
    prior = request["previous"]
    path = planner.path(profile, session, prior)
    saved = protocol.read(path.with_suffix(".result.json"))
    if state is not None:
        evidence = protocol.read(path.with_suffix(".coverage.json"))
        if any(evidence[k] != state.get(k) for k in ("league", "service", "capture_id")):
            raise ValueError("Alternative belongs to another capture.")
    option = request["option"]
    key = "backup" if option["kind"] == "backup" else option["source"]["index"]
    match = options(profile, saved).get(key)
    if (not match or (current is not None and saved != current) or saved["session"] != session
            or saved["scan_id"] != prior or match["option"] != option
            or match["candidate"] != request["selected"]
            or planner.dependencies(match["candidate"]) != planner.normalize(request["pairs"])):
        raise ValueError("Alternative changed. Review the latest result.")


def check_exact(market, request):
    """Reprice the requested integer orders with the fresh order books, including any concessions."""
    try:
        import route_alternative
    except ImportError as exc:
        raise ValueError("Exact comparison unavailable. Review a new discovery.") from exc
    candidate, option = request["selected"], request["option"]
    terms = option["terms"]
    f = candidate["funding"]
    size = candidate["investment"]
    paths = market._refresh_paths([], candidate["route"])
    if not paths:
        return None, "The selected route no longer has a positive spread."
    path, = paths
    edges = [(e["have"], e["want"]) for e in path]
    current = [market.order(o["give"], o["take"], (o["offered"], o["requested"])) for o in terms]
    for i, (old, new) in enumerate(zip(terms, current), 1):
        if old["fee"] != new["fee"]:
            return None, f"Step {i} fee changed from {old['fee']:,} to {new['fee']:,} gold."
    for i, (o, room) in enumerate(zip(current, execution_options.support(market.depth, current)), 1):
        if room["margin"] < 0 or room["sweep_output"] < o["requested"]:
            return None, f"Step {i} needs {o['requested']:,} {planner.label(o['take'])}. Only {room['stock']:,} at that rate."
    for name, needed in portfolio.external(current).items():
        if needed > market.wallet.get(name, 0):
            return None, f"Need {needed:,} {planner.label(name)}. Available {market.wallet.get(name, 0):,}."
    cost = sum(o["fee"] for o in current)
    if cost > market.gold:
        return None, f"Need {cost:,} gold. Available {market.gold:,}."
    clean = market.cycle(edges, size, {})
    standalone = current[f:]
    if len(standalone) == len(edges) - 1:
        edge = edges[-1]
        sale = market.fill(market.depth[edge], standalone[-1]["requested"])
        if not sale[1]:
            return None, "The final conversion has no supported price."
        standalone = standalone + [market.order(*edge, sale)]
    gross = min(portfolio.mark(portfolio.net(o), market.rates) for o in (clean, standalone))
    row = market.evaluate(path, edges, size, current[:f], current[f:], gross) if gross > 0 else None
    if not row:
        return None, "The selected orders no longer show a supported gain."
    row["preference"] = candidate["preference"]
    fresh = planner.summarize(row)
    planner._keep_comparisons(fresh, planner.normalize(request["pairs"]))
    if not route_alternative.same_terms(dict(candidate=candidate, terms=terms), fresh, row["orders"]):
        return None, "Funding or order terms changed."
    return row, None
