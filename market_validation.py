"""Score frozen discovery drafts against subsequent scans without submitting orders."""
import argparse
import io
import json
from contextlib import redirect_stdout

import pandas as pd

import trade_log
from archive_wire import digest, encode, read
from ascan_settings import PROFILE, get_settings, read_json, verify_league
from market_discovery import ALCH, CORE, VAAL, VERSION, basket, seconds
from market_evidence import books, evaluate, evidence, plan_files, timestamp
from market_store import HOUR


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
    if request.get("mode") != "refresh" or request.get("previous") != scan - 1:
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
    answer.update(survived=bool(winner), div=winner["profit_benchmark"] if winner else None)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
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
