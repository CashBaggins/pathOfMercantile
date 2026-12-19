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
import wealth
from ascan_settings import PRESETS, PROFILE, ROOT, read_json, expected_pairs, verify_league
from exchange_digits import DigitReader
from ocr_watchdog import transform_and_save_data


def replay(scan_id, source, profile=PROFILE, preset=None):
    captures = sorted(source.glob(f"scan_{scan_id:06d}_*.png"))
    if not captures:
        raise ValueError(f"No PNGs for scan {scan_id} in {source}")
    folder = profile / "replays" / f"scan_{scan_id:06d}"
    folder.mkdir(parents=True, exist_ok=True)
    # Keep the wallet and checklist from the first replay for repeatable results.
    checklist_path = folder / "trade_config.json"
    template = profile / PRESETS[preset or "starter"]
    if checklist_path.exists() and preset and expected_pairs(read_json(checklist_path)) != expected_pairs(read_json(template)):
        raise ValueError("Preset differs from the saved replay checklist")
    if not checklist_path.exists():
        captured = set()
        for image in captures:
            meta = read_json(image.with_suffix(".json"))
            captured.add((meta["currency_have"], meta["currency_want"]))
        if captured != expected_pairs(read_json(template)):
            raise ValueError("Captures do not match the checklist. Check the source and --preset.")
        shutil.copyfile(template, checklist_path)
    for filename in ("my_currency.json", "league.json"):
        if not (folder / filename).exists():
            shutil.copyfile(profile / filename, folder / filename)
    league = read_json(folder / "league.json")["league"]
    config = read_json(folder / "trade_config.json")
    checklist = expected_pairs(config)
    reader = DigitReader()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        scratch = Path(tmp)
        csv = scratch / "market_data.csv"
        timings = {}
        for image in captures:
            meta = read_json(image.with_suffix(".json"))
            if meta["scan_id"] != scan_id or meta["league"] != league:
                raise ValueError(f"Wrong scan or league for {image}")
            tic = time.perf_counter()
            book = reader.read(image)
            timings[image.stem] = round((time.perf_counter() - tic) * 1000, 2)
            transform_and_save_data(book, image.name, meta, csv)
        arb.validated_books(arb.load_and_filter_data(csv, scan_id), checklist)
        # Only override this Python process. No live marker, log or wallet writes.
        with patch.multiple(arb, SETTINGS=SimpleNamespace(profile=None), DATA_FILE=csv,
                            MY_CURRENCY_FILE=folder / "my_currency.json",
                            CURRENCY_GOLD_LOOKUP_FILE=ROOT / "currency_gold_lookup.json",
                            ARBITRAGE_ALERT_FILE=scratch / "result.json",
                            ROBUST_RATES_LOG_FILE=scratch / "rates.csv",
                            OPPORTUNITY_LOG_FILE=scratch / "opportunities.csv"):
            with contextlib.redirect_stdout(io.StringIO()) as log:
                arb.run_analysis(scan_id, replay_limits=config.get("trade_limits"))
        result = read_json(scratch / "result.json")
        result.update(replay=True, reader="digits", read_ms=timings,
                      wallet_source="saved replay balances", execution="modeled only")
        (scratch / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        (scratch / "analysis.log").write_text(log.getvalue(), encoding="utf-8")
        for filename in ("market_data.csv", "rates.csv", "analysis.log", "result.json"):
            (scratch / filename).replace(folder / filename)
        return result


def record_wealth(scan_id, profile=PROFILE):
    """Opt in to one historical estimate using the wallet saved with a completed replay."""
    folder = profile / "replays" / f"scan_{scan_id:06d}"
    verify_league(profile, folder)
    result = read_json(folder / "result.json")
    if result.get("scan_id") != scan_id or result.get("replay") is not True:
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
    parser.add_argument("--preset", choices=PRESETS, help="Checklist to save on first replay")
    parser.add_argument("--record-wealth", action="store_true",
                        help="Log a labeled historical estimate with the saved replay wallet")
    args = parser.parse_args()
    source = args.source or PROFILE / "replays" / f"scan_{args.scan_id:06d}"
    print(json.dumps(replay(args.scan_id, source, preset=args.preset), indent=2))
    if args.record_wealth:
        print("Recorded replay estimate" if record_wealth(args.scan_id) else "Scan already recorded")
