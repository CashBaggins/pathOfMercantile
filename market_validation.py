"""Score frozen discovery drafts against subsequent scans without submitting orders."""
import argparse
import io
import json
import math
from collections import Counter
from contextlib import redirect_stdout

import pandas as pd

import market_evidence
import market_reliability
import portfolio
import trade_log
from archive_wire import digest, encode, read
from ascan_settings import PROFILE, get_settings, read_json, verify_league
from market_discovery import ALCH, CORE, VAAL, VERSION, basket, research, seconds
from market_evidence import ANCHORS, books, evaluate, evidence, history, plan_files, timestamp
from market_signals import HUBS
from market_store import HOUR, series, stamp


def before(folder, config, previous, start):
    """One pre-bind forecast per scan. Never pick the best suggestion after observing the outcome."""
    forecasts = []
    for path in folder.glob(f"{previous}-*.json"):
        record = read_json(path)
        if path.stem != f"{previous}-{digest(encode(record))[:16]}":
            raise ValueError("Altered recommendation snapshot")
        if any(record[k] != config[k] for k in ("league", "start_utc")):
            continue
        if record["previous"] != previous or record["version"] != VERSION or not record["forecast"]:
            continue
        at = timestamp(record["generated"])
        through = timestamp(record["data_through"])
        if through <= timestamp(record["forecast"]) <= at < start < through + 2 * HOUR:
            forecasts.append((at, path.stem, record))
    return max(forecasts)[2] if forecasts else None


def compare(snapshot, sample, inputs, graph, captured):
    """Subset scores are independent replays. Removing a funding book changes the feasible set."""
    full = books(sample["pairs"])
    controls = {
        "core": CORE,
        "alchemy": basket([ALCH]),
        "vaal": basket([ALCH, VAAL]),
        "broad": basket([ALCH, VAAL]) | books([(ALCH, VAAL)]),
    }
    choices = [("captured", full)] + list(controls.items())
    choices += [("draft-" + d["kind"], books(d["pairs"])) for d in snapshot["suggestions"]]
    cache = {}
    rows = []

    def metric(entry):
        return (entry.get("largest") or {}).get("div", 0)

    for label, scope in choices:
        missing = scope - full
        row = dict(
            choice=label,
            books=len(scope),
            estimated_seconds=seconds(scope),
            missing=sorted(missing),
            exact=scope == full,
        )
        if not missing:
            identity = tuple(sorted(scope))
            if identity not in cache:
                with redirect_stdout(io.StringIO()):
                    cache[identity] = evaluate(sample, inputs, graph, captured, scope)
            outcome = cache[identity]
            if not outcome:
                raise ValueError("Incomplete valuation dependencies")
            row.update(outcome)
            # A wider scope can change search coverage. Retain signed differences.
            row["additional_div_in_full"] = metric(rows[0]) - metric(row) if rows else 0
            delta = seconds(full) - seconds(scope)
            if delta > 0:
                row["additional_div_per_second"] = row["additional_div_in_full"] / delta
        rows.append(row)
    return rows


def followup(plan, folder, journal):
    """A later discovery is not a refresh. A refresh is not a fill."""
    scan = plan["scan_id"] + 1
    session = plan["session"]
    next_plan = folder / f"{session}-{scan}.json"
    request = read(next_plan).get("request", {})
    if not market_evidence.direct_refresh(request) or request.get("previous") != scan - 1:
        return None
    target = request.get("selected")
    discovery = read(folder / f"{session}-{scan-1}.result.json")
    if not target or target not in discovery.get("plan", {}).get("candidates", []):
        return None
    answer = dict(scan=scan, selected=target["route"], survived=None)
    result = read(next_plan.with_suffix(".result.json"))
    if (
        (result.get("session"), result.get("scan_id"), result.get("plan", {}).get("mode"))
        != (session, scan, "refresh")
        or result.get("problem")
        or result["plan"].get("selected") != target
    ):
        return answer
    winner = result.get("best_loop")
    answer.update(survived=market_evidence.confirmation(result), div=winner["profit_benchmark"] if winner else None)
    trades = [r for r in journal if r.get("Session") == session and r["ScanID"] == str(scan)]
    answer["journal"] = [
        dict(status=r["Status"], net=r["ActualNet"], gold=r["ActualGold"], marked_div=r["MarkDiv"])
        for r in trades
    ]
    return answer


def study(profile, share):
    config = verify_league(profile, share)
    live = profile / "live"
    latest = read(live / "last_processed.json").get("last_processed_id", -1)
    journal = trade_log.history(profile)
    frame = None
    for path in reversed(plan_files(profile, latest)):
        plan = read_json(path)
        if plan["request"]["mode"] != "discovery" or not plan["request"].get("policy"):
            continue
        try:
            forecast = before(
                live / "discovery" / "forecasts", config, plan["scan_id"] - 1, path.stat().st_mtime
            )
            if not forecast:
                continue
            if frame is None:
                frame = pd.read_csv(share / "market_data.csv")
            sample, inputs, graph, captured = evidence(share, path, frame, config, {}, {})
            if timestamp(forecast["generated"]) >= sample["first"]:
                raise ValueError("Forecast postdates first capture")
            # The engine stamps its result before sizing. Only the original
            # file timestamps can also include the time spent in the solver.
            bound = path.stat().st_mtime
            published = path.with_suffix(".result.json").stat().st_mtime
            ordered = bound <= sample["first"] <= sample["completed"] <= published
            yield dict(
                scan=sample["scan"],
                generated=forecast["generated"],
                book_to_analysis=sample["completed"] - sample["first"],
                book_to_result=published - sample["first"] if ordered else None,
                bind_to_result=published - bound if ordered else None,
                results=compare(forecast, sample, inputs, graph, captured),
                refresh=followup(plan, path.parent, journal),
            )
        except (ValueError, OSError, TypeError, KeyError) as error:
            yield dict(scan=plan["scan_id"], skipped=str(error))


def exposure(result, captured, rows, *, original=None):
    """Use the saved orders exactly as proposed, with each book's own clock."""
    decision = result["plan"]
    winner = result.get("best_loop")
    if original is not None:
        proposals = [original]
        candidates = [decision["selected"]]
    elif winner:
        proposals = [winner["orders"]]
        candidates = decision["candidates"]
    else:
        proposals = decision.get("previews", [])
        candidates = decision["candidates"]
    if proposals and len(proposals) != len(candidates):
        raise ValueError("Unpaired order proposals")
    for candidate, orders in zip(candidates, proposals):
        if candidate["legs"] != [[o["give"], o["take"]] for o in orders]:
            raise ValueError("Order sequence mismatch")
    times = {}
    columns = ["currency_have", "currency_want", "timestamp_utc"]
    for x, y, at in rows[columns].drop_duplicates().itertuples(index=False, name=None):
        if (x, y) in times:
            raise ValueError("Conflicting book timestamps")
        times[x, y] = times[y, x] = pd.to_datetime(at, utc=True).timestamp()
    depth = portfolio.levels(captured)
    result_at = timestamp(result["timestamp"])
    return [market_reliability.review(orders, depth, times, result_at) for orders in proposals]


def original_preview(discovery, refresh):
    """Only compare an exact same-session selection with its original, unchanged orders."""
    selected = refresh["plan"].get("selected")
    prior = discovery.get("plan", {})
    if (not selected or prior.get("mode") != "discovery"
            or discovery.get("session") != refresh["session"]
            or discovery.get("scan_id") != refresh["scan_id"] - 1
            or discovery.get("problem")):
        return None
    candidates, previews = prior.get("candidates", []), prior.get("previews", [])
    if len(candidates) != len(previews) or candidates.count(selected) != 1:
        return None
    return previews[candidates.index(selected)]


def audit(profile, share):
    """Keep the denominator, including manual plans, lost quotes and unknown outcomes."""
    config = verify_league(profile, share)
    live = profile / "live"
    folder = live / "discovery" / "forecasts"
    frame = pd.read_csv(share / "market_data.csv")
    journal = trade_log.history(profile)
    latest = read(live / "last_processed.json").get("last_processed_id", -1)
    for path in reversed(plan_files(profile, math.inf)):
        row = dict(plan=path.stem)
        try:
            saved = read_json(path)
            scan, session, request = saved["scan_id"], saved["session"], saved["request"]
            row.update(scan=scan, session=session, mode=request["mode"], pairs=request["pairs"])
            result = read(path.with_suffix(".result.json"))
            report = read(path.with_suffix(".coverage.json")) or result.get("coverage") or {}
            if report:
                row["coverage"] = {k: report[k] for k in ("status", "requested", "verified", "usable")}
            if scan > latest:
                row["unobserved"] = "No processed result yet"
            elif report.get("status") == "partial":
                row["unobserved"] = "Partial discovery excluded from complete samples"
                row["gaps"] = [m for m in report["markets"] if m["status"] != "verified"]
                row["independent_candidates"] = result.get("plan", {}).get("candidates", [])
            elif not result or result.get("problem"):
                row["unobserved"] = result.get("problem") or "No saved decision"
            else:
                sample, _, _, captured = evidence(share, path, frame, config, {}, {})
                selected = request.get("selected")
                if result["plan"].get("selected") != selected:
                    raise ValueError("Different selection in result")
                observed = frame[(frame.scan_id == scan) & frame.row_num.between(1, 5)]
                row.update(
                    result_utc=result["timestamp"],
                    first_to_result_s=sample["completed"] - sample["first"],
                    candidates=sample["candidates"],
                    selected=selected,
                    alert=bool(result.get("best_loop")),
                    exposure=exposure(result, captured, observed),
                )
                if "discovery_ref" in request:
                    row["discovery_ref"] = request["discovery_ref"]
                if request["mode"] == "discovery":
                    row["execution_model"] = result.get("execution_model")
                    # Freeze discovery features before linking any subsequent decision.
                    depth = portfolio.levels(captured)
                    row["depth_sensitivity"] = [
                        dict(rank=rank, route=c["route"], investment=c.get("investment"),
                             **market_reliability.depth_sensitivity(c["route"], depth))
                        for rank, c in enumerate(sample["candidates"], 1)
                    ]
                    bound = path.stat().st_mtime
                    snapshot = before(folder, config, scan - 1, bound) if bound <= sample["first"] else None
                    row["forecast"] = snapshot["generated"] if snapshot else None
                    row["drafts"] = [
                        dict(kind=d["kind"], pairs=d["pairs"], missing=sorted(books(d["pairs"]) - books(sample["pairs"])))
                        for d in snapshot["suggestions"]
                    ] if snapshot else []
                elif market_evidence.direct_refresh(request):
                    prior = read(path.parent / f"{session}-{scan - 1}.result.json")
                    previous = original_preview(prior, result)
                    if previous:
                        row["original_at_refresh"] = exposure(result, captured, observed, original=previous)[0]
                if row["alert"]:
                    skip = read(path.with_suffix(".decision.json"))
                    row["explicit_skip"] = (
                        skip.get("decision") == "skip" and skip.get("scan_id") == scan
                        and skip.get("alert") == result["timestamp"]
                    )
                    row["journal_status"] = [
                        t["Status"] for t in journal
                        if t.get("Session") == session and t.get("ScanID") == str(scan)
                        and t.get("AlertUTC") == result["timestamp"]
                    ]
        except (ValueError, OSError, TypeError, KeyError) as error:
            row = dict(plan=path.stem, unobserved=str(error))
        yield row


def rotations(board, samples, supported, control):
    """Keep one familiar basket intact. Offer each additional D/E hypothesis separately."""
    if control in ANCHORS or control not in supported or not set(ANCHORS) <= supported:
        raise ValueError("Choose a supported material outside the three anchors")
    base = basket([control])
    div, ex, _ = ANCHORS
    names = Counter(board["network"]["names"].values())
    alternatives = []
    for signal in board["rows"]:
        item = signal["name"]
        if (signal["a"], signal["b"]) != HUBS[:2] or not item or item in (*ANCHORS, control):
            continue
        if names[item] != 1 or board["network"]["names"].get(signal["item"]) != item:
            continue
        triangle = {div, ex, item}
        visits, sized = [], []
        for sample in samples:
            tests = [t for t in sample["signals"] if set(t["route"]) == triangle]
            if tests:
                visits.append(sample["scan"])
                if any(t["witness"] for t in tests):
                    sized.append(sample["scan"])
        scope = base | books([(div, item), (ex, item)])
        item_row = dict(
            item=item, hours=signal["hours"], flow=signal["flow"], priority=signal["priority"],
            unit_mark_div=board["network"]["prices"].get(signal["item"]),
            sized_scans=sized, observed_scans=visits, supported=item in supported,
        )
        if item in supported:
            item_row["draft"] = dict(
                title=f"{control} + {item}", pairs=sorted(scope),
                reason=f"{signal['hours']}/24 active hours · " + (
                    f"{len(sized)}/{len(visits)} recent sized probes" if visits else "No recent probe"
                ),
                estimated_seconds=seconds(scope), extra_seconds=seconds(scope) - seconds(base),
                add_chaos_seconds=seconds(basket([control, item])) - seconds(scope),
            )
        alternatives.append(item_row)
    # Exploration order, not a return estimate. Distinguish untested from measured zero.
    return sorted(alternatives, key=lambda r: (
        len(r["observed_scans"]), -len(r["sized_scans"]), -r["hours"], -r["flow"], r["item"]
    ))


def rotation_report(profile, settings, control):
    import scan_planner
    from archive_wire import now

    config = verify_league(profile, settings.league_share)
    folder = series(settings.archive_share / "automation" / "markets", config)
    board = research(folder, config, now())
    latest = profile / "live" / "last_processed.json"
    previous = read(latest).get("last_processed_id", -1)
    notices = []
    recent = history(profile, settings.league_share, previous, notices)
    alternatives = rotations(board, recent, scan_planner.supported(), control)
    if read(latest).get("last_processed_id", -1) != previous:
        raise ValueError("A scan finished during research. Refresh the comparison.")
    return dict(
        league=config["league"], through=stamp(board["slot"]), published=board["seen"],
        previous=previous, control=control, base_seconds=seconds(basket([control])),
        recent_scans=[s["scan"] for s in recent], notices=notices, alternatives=alternatives,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="Inspect all bound desk plans as JSON")
    mode.add_argument("--rotate", metavar="CONTROL", help="Compare two-book extensions to a control as JSON")
    args = parser.parse_args()
    if args.rotate is not None:
        print(json.dumps(rotation_report(PROFILE, get_settings(), args.rotate), indent=2))
        return
    if args.audit:
        print(json.dumps(list(audit(PROFILE, get_settings().league_share)), indent=2))
        return
    rows = list(study(PROFILE, get_settings().league_share))
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print("Prospective comparison | modeled outcomes at captured depth")
    if not rows:
        print("No eligible discovery scans following a recorded forecast yet.")
    for row in rows:
        print("Scan", row["scan"])
        if "skipped" in row:
            print("  Skipped ·", row["skipped"])
            continue
        print(f'  First book to analysis {row["book_to_analysis"]:.1f}s')
        if row["bind_to_result"] is not None:
            print(f'  Plan to result file {row["bind_to_result"]:.1f}s')
        for entry in row["results"]:
            print(f'  {entry["choice"]:20} {entry["books"]:2} books', end=" | ")
            if entry["missing"]:
                print("unobserved")
            elif entry["leader"]:
                print(
                    f'{entry["largest"]["div"]:.4f} max Div | {entry["leader"]["efficiency"]:.3f} best D/M gold'
                )
            else:
                print("no modeled surplus")
        if row["refresh"]:
            print("  Follow-up", row["refresh"])


if __name__ == "__main__":
    main()
