"""Replay a saved scan in an isolated directory, without publishing live signals."""
import argparse
import contextlib
import io
import json
import shutil
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import arbitrage_opportunity as arb
import discovery_coverage
import scan_planner
import wealth
from ascan_settings import PRESETS, PROFILE, ROOT, read_json, expected_pairs, verify_league
from exchange_digits import DigitReader
from ocr_watchdog import transform_and_save_data


def replay(scan_id, source, profile=PROFILE, preset=None):
    discovery_coverage.historical_plan(profile, scan_id)
    captures = sorted(source.glob(f"scan_{scan_id:06d}_*.png"))
    if not captures:
        raise ValueError(f"No PNGs for scan {scan_id} in {source}")
    baseline = profile / "replays" / f"scan_{scan_id:06d}"
    folder = baseline
    saved = baseline / "trade_config.json"
    template = profile / PRESETS[preset or "starter"]
    inputs = baseline if saved.exists() else profile
    session = read_json(captures[0].with_suffix(".json")).get("session")
    evidence = baseline / "portfolio.json"
    model = read_json(evidence) if evidence.exists() else None
    if not saved.exists() and scan_planner.planned(session) and (
            not preset or scan_planner.path(profile, session, scan_id).with_suffix(".input.json").exists()):
        # Custom baskets may not have a named preset. Never infer missing
        # books from the set of files that happened to survive.
        plan = scan_planner.snapshot(profile, session, scan_id)
        config = scan_planner.effective(plan, plan["baseline"])
        if plan.get("policy") == scan_planner.POLICY:
            if preset:
                raise ValueError("Replay without --preset first to preserve the original portfolio inputs")
            model = read_json(scan_planner.path(profile, session, scan_id).with_suffix(".input.json"))
            if model["request"] != plan:
                raise ValueError("Replay portfolio does not match the captured plan")
    else:
        config = read_json(saved if saved.exists() else template)
    checklist = expected_pairs(config)
    if saved.exists() and preset:
        requested = read_json(template)
        if expected_pairs(requested) != checklist:
            raise ValueError("Preset differs from the saved replay checklist")
        if model or requested.get("trade_limits") != config.get("trade_limits"):
            # An explicit preset compares the historical policy using the same wallet.
            folder = baseline / "comparisons" / preset
            config = requested
            model = None

    league = read_json(inputs / "league.json")["league"]
    captured = set()
    for image in captures:
        meta = read_json(image.with_suffix(".json"))
        if meta["scan_id"] != scan_id or meta["league"] != league or image.stem != meta["lot_id"]:
            raise ValueError(f"Wrong scan, league or lot for {image}")
        if meta.get("session") != session:
            raise ValueError("Mixed scanner sessions in replay")
        captured.add((meta["currency_have"], meta["currency_want"]))
    if captured != checklist or len(captures) != len(checklist):
        raise ValueError("Captures do not match the checklist. Check the source and --preset.")
    folder.mkdir(parents=True, exist_ok=True)
    if model:
        if scan_planner.effective(model["request"], model["request"]["baseline"]) != config:
            raise ValueError("Saved portfolio checklist changed")
        if not evidence.exists():
            evidence.write_text(json.dumps(model, indent=2), encoding="utf-8")
    for filename in ("my_currency.json", "league.json"):
        source_file = inputs / filename
        destination = folder / filename
        if model and filename == "my_currency.json":
            if not destination.exists():
                destination.write_text(json.dumps(model["wallet"]), encoding="utf-8")
            if read_json(destination) != model["wallet"]:
                raise ValueError("Saved replay wallet differs from scan-time wallet")
            continue
        if not source_file.is_file():
            raise ValueError(f"Missing replay input {source_file}")
        if not destination.exists():
            shutil.copyfile(source_file, destination)
        elif read_json(destination) != read_json(source_file):
            raise ValueError(f"Conflicting saved replay input {destination}")
    checklist_path = folder / "trade_config.json"
    if not checklist_path.exists():
        checklist_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    if read_json(checklist_path) != config:
        raise ValueError(f"Conflicting saved replay preset at {checklist_path}")
    reader = DigitReader()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        scratch = Path(tmp)
        csv = scratch / "market_data.csv"
        timings = {}
        for image in captures:
            meta = read_json(image.with_suffix(".json"))
            tic = time.perf_counter()
            book = reader.read(image)
            timings[image.stem] = round((time.perf_counter() - tic) * 1000, 2)
            transform_and_save_data(book, image.name, meta, csv)
        frame, oldest = arb.validated_books(arb.load_and_filter_data(csv, scan_id), checklist)
        # Only override this Python process. No live marker, log or wallet writes.
        with patch.multiple(arb, SETTINGS=SimpleNamespace(profile=None), DATA_FILE=csv,
                            MY_CURRENCY_FILE=folder / "my_currency.json",
                            CURRENCY_GOLD_LOOKUP_FILE=ROOT / "currency_gold_lookup.json",
                            ARBITRAGE_ALERT_FILE=scratch / "result.json",
                            ROBUST_RATES_LOG_FILE=scratch / "rates.csv",
                            OPPORTUNITY_LOG_FILE=scratch / "opportunities.csv"):
            with contextlib.redirect_stdout(io.StringIO()) as log:
                if model:
                    graph, books, currencies = arb.build_market_and_graph(frame)
                    rates = arb.build_robust_benchmark_rates(books, currencies, arb.BENCHMARK_CURRENCY)
                    for name, rate in rates.items():
                        arb.append_to_csv(scratch / "rates.csv",
                            ["timestamp","scan_id","currency","value_in_benchmark","benchmark_currency"],
                            [oldest, scan_id, name, rate, arb.BENCHMARK_CURRENCY])
                    # Unversioned portfolio captures used bounded discovery above six.
                    version = model.get("search_version", 1)
                    if version not in (1, arb.SEARCH_VERSION):
                        raise ValueError("Unsupported saved portfolio search version")
                    paths = arb.candidate_paths(graph, currencies, portfolio_scan=True, search_version=version)
                    result = arb.portfolio_result(books, rates, model["fees"], paths,
                                                  dict(model, search_version=version))
                    result.update(scan_id=scan_id, timestamp=oldest)
                    print(result["search"])
                else:
                    arb.run_analysis(scan_id, replay_limits=config.get("trade_limits"))
                    result = read_json(scratch / "result.json")
        result.update(replay=True, reader="digits", read_ms=timings,
                      wallet_source="saved replay balances", execution="modeled only",
                      requested_preset=preset, comparison=folder != baseline,
                      output=str(folder.relative_to(profile)), pairs=sorted(checklist),
                      trade_limits=config.get("trade_limits"))
        (scratch / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        (scratch / "analysis.log").write_text(log.getvalue(), encoding="utf-8")
        for filename in ("market_data.csv", "rates.csv", "analysis.log", "result.json"):
            (scratch / filename).replace(folder / filename)
        return result


def record_wealth(scan_id, profile=PROFILE):
    """Opt in to one historical estimate using the wallet saved with a completed replay."""
    discovery_coverage.historical_plan(profile, scan_id)
    folder = profile / "replays" / f"scan_{scan_id:06d}"
    verify_league(profile, folder)
    result = read_json(folder / "result.json")
    if discovery_coverage.partial(result) or result.get("scan_id") != scan_id or result.get("replay") is not True:
        raise ValueError("Expected a completed offline replay")
    checklist = expected_pairs(read_json(folder / "trade_config.json"))
    df = arb.load_and_filter_data(folder / "market_data.csv", scan_id)
    rows, captured = arb.validated_books(df, checklist)
    rates = wealth.read_rates(folder / "rates.csv", scan_id)
    if set(rates) != set(rows.currency_have) | set(rows.currency_want):
        raise ValueError("Incomplete replay benchmarks")
    market = wealth.Market("Replay", scan_id, captured, rates)
    return wealth.record(profile, read_json(folder / "my_currency.json"), "Replay", market=market)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scan_id", type=int)
    parser.add_argument("--source", type=Path, help="Folder of paired PNG and JSON capture files")
    parser.add_argument("--preset", choices=PRESETS, help="Select pairs and limits. Different limits create a separate comparison")
    parser.add_argument("--record-wealth", action="store_true",
                        help="Log a labeled historical estimate with the saved replay wallet")
    args = parser.parse_args()
    source = args.source or PROFILE / "replays" / f"scan_{args.scan_id:06d}"
    try:
        result = replay(args.scan_id, source, preset=args.preset)
        print(json.dumps(result, indent=2))
        if args.record_wealth:
            if result["comparison"]:
                parser.error("Comparison saved separately. Only the original replay can record wealth.")
            print("Recorded replay estimate" if record_wealth(args.scan_id) else "Scan already recorded")
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
