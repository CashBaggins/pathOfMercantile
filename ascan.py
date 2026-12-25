"""ascan | Arbitrage scanner and league wallet. Capture is opt-in via --live and Ctrl+Shift+F8."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from datetime import datetime, timezone

import requests

import wealth
from market_reference import API, league_clock, overview_rates
from ascan_settings import PRESETS, PROFILE, ROOT, WALLET_CATEGORIES, expected_pairs, get_settings, read_json, verify_league

SHARED = get_settings().league_share


def prices(league):
    rates, sources = {}, {}
    for category in WALLET_CATEGORIES:
        response = requests.get(API, params={"league": league, "type": category}, timeout=10)
        response.raise_for_status()
        data = response.json()
        rates.update(overview_rates(data, category))
        sources[category] = {"url": response.url, "http_date": response.headers.get("Date")}
    return rates, sources


def snapshot(folder):
    config = read_json(folder / "league.json")
    rates, sources = prices(config["league"])
    # Never hold the balance lock across HTTP requests.
    with wealth._writer(folder / "my_currency.json"):
        return save_reference(folder, config, rates, sources)


def save_reference(folder, config, rates, sources):
    wallet = read_json(folder / "my_currency.json")
    gold, gold_utc = wealth.gold_balance(folder)
    if gold is not None and (type(gold) is not int or gold < 0):
        raise ValueError("Use nonnegative whole quantities for balances and gold.")
    now = datetime.now(timezone.utc)
    clock = league_clock(config, now)
    wealth.check_quote_loss(folder, wallet, rates, now)
    mark = wealth.value_wallet(wallet, rates, {})
    rows = {name: div / rates["Exalted Orb"] for name, div in mark["items"].items()}
    result = {**config, **clock, "checked_utc": now.isoformat(), "sources": sources,
              "gold": gold, "gold_observed_utc": gold_utc, "wallet": wallet,
              "divine_per_unit": rates, "exalted_by_item": rows,
              "priced_exalted": mark["TotalEx"], "unpriced": mark["missing"]}
    dest = folder / "snapshots" / (now.strftime("%Y%m%dT%H%M%S_%fZ") + ".json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, allow_nan=False)
    wealth.record(folder, wallet, "Refresh", when=now)
    return dest


def show(path):
    record = json.loads(path.read_text(encoding="utf-8"))
    print(f"{record['league']} | Day {record['league_day']} | {record['checked_utc']}")
    print("poe.ninja reference values, before fees. Gold tracked separately.")
    if "wallet" not in record:
        print(f"{len(record['divine_per_unit'])} market prices collected on the NAS. Wallet at last sync:")
        for line in wealth.display_lines(path.parent.parent):
            print(line)
        return
    print(f"{'Currency':<30} {'Count':>6} {'Ex each':>10} {'Ex total':>10}")
    for name, value in sorted(record["exalted_by_item"].items(), key=lambda pair: -pair[1]):
        count = record["wallet"][name]
        print(f"{name:<30} {count:>6} {value/count:>10.4f} {value:>10.2f}")
    total = record["priced_exalted"]
    gold = f"{record['gold']:,} gold" if record.get("gold") is not None else "gold unknown"
    if total is not None:
        print(f"Reference balance: {total:.2f} Ex | {total*record['divine_per_unit']['Exalted Orb']:.3f} Div | {gold}")
    if record["unpriced"]:
        print("Excluded, no price:", ", ".join(record["unpriced"]))
    print(path)


def _same_script(local, staged):
    """Git can check out the same Python source with Windows or Unix newlines."""
    return local.replace(b"\r\n", b"\n") == staged.replace(b"\r\n", b"\n")


def prepare(shared=SHARED):
    """Stage the laptop OCR entry point and a starter config without resetting state."""
    if not shared.is_absolute() or not shared.parents[1].is_dir():
        raise OSError(f"Connect the laptop processing root before preparing {shared}")
    if (shared / "league.json").exists():
        verify_league(PROFILE, shared)
    elif shared.is_dir() and any(shared.iterdir()):
        raise ValueError(f"Refusing to label a nonempty folder with no league metadata: {shared}")
    for name in ("pending", "completed", "failed"):
        (shared / name).mkdir(parents=True, exist_ok=True)
    for source in (PROFILE / "league.json", PROFILE / "trade_config.json",
                   ROOT / "ocr_watchdog.py", ROOT / "exchange_digits.py", ROOT / "scan_protocol.py",
                   *sorted((ROOT / "templates" / "numbers").glob("template_*_[0-9].png"))):
        dest = shared / (source.relative_to(ROOT) if source.suffix == ".png" else source.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = source.read_bytes()
        if dest.exists():
            if dest.name == "trade_config.json":
                continue
            existing = dest.read_bytes()
            if existing != content and not (source.suffix == ".py" and _same_script(content, existing)):
                raise ValueError(f"Existing file differs, review before replacing {dest}")
            continue
        with dest.open("xb") as out:
            out.write(content)
    print("Laptop OCR and config ready at", shared)


def set_preset(name, profile=PROFILE, shared=SHARED):
    """Switch pairs and preset limits between scans. Keep timing and cycle count."""
    check_live(profile, shared)
    path = shared / "trade_config.json"
    before = path.read_bytes()
    config = json.loads(before)
    preset = read_json(profile / PRESETS[name])
    config["trade_sessions"] = preset["trade_sessions"]
    config.pop("trade_limits", None)
    if "trade_limits" in preset:
        config["trade_limits"] = preset["trade_limits"]
    pairs = expected_pairs(config)
    currencies = {c for pair in pairs for c in pair}
    templates = read_json(ROOT / "game_config.json")["currency_name_templates"]
    fees = read_json(ROOT / "currency_gold_lookup.json")
    for c in currencies:
        if c not in templates or not (ROOT / templates[c]).is_file() or not fees.get(c):
            raise ValueError(f"Missing selector or gold cost for {c}")
        if c != wealth.DIV and (wealth.DIV, c) not in pairs:
            raise ValueError(f"Missing direct Divine book for {c}")
    if len({frozenset(pair) for pair in pairs}) != len(pairs):
        raise ValueError("A single book covers both directions")
    if config == json.loads(before):
        print(f"The shared checklist already matches {name}. The desk selection is unchanged.")
        return
    counter = shared / "run_state.json"
    last = read_json(counter)["last_scan_id"] if counter.exists() else None
    processed = profile / "live" / "last_processed.json"
    if (any((shared / "pending").iterdir()) or
            (last is not None and (not processed.exists() or read_json(processed)["last_processed_id"] != last))):
        raise ValueError("A scan is pending or unprocessed. Leave the checklist alone until it finishes.")
    backup = profile / "live" / datetime.now(timezone.utc).strftime("checklist-%Y%m%dT%H%M%S_%fZ.json")
    backup.parent.mkdir(exist_ok=True)
    backup.write_bytes(before)
    with NamedTemporaryFile(dir=shared, mode="w", encoding="utf-8", delete=False) as out:
        json.dump(config, out, indent=2)
        out.write("\n")
        temp = Path(out.name)
    try:
        if (path.read_bytes() != before or
                (read_json(counter)["last_scan_id"] if counter.exists() else None) != last):
            raise ValueError("Scan or config changed. No preset applied.")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    print(f"Saved {name} with {len(pairs)} pairs to the shared checklist. Backup at {backup}")
    print("To scan these pairs, choose Edit search > Shared checklist in Arbitrage Alert.")


def check_live(profile=PROFILE, shared=SHARED):
    """Read-only preflight. File access cannot establish that OCR is running."""
    config = verify_league(profile, shared)
    clock = league_clock(config, datetime.now(timezone.utc))
    for name in ("pending", "completed", "failed"):
        if not (shared / name).is_dir():
            raise FileNotFoundError(shared / name)
    if not _same_script((ROOT / "ocr_watchdog.py").read_bytes(), (shared / "ocr_watchdog.py").read_bytes()):
        raise ValueError("Staged OCR code differs from desktop. Compare both copies before scanning.")
    wallet = read_json(profile / "my_currency.json")
    if not wallet or any(type(n) is not int or n < 0 for n in wallet.values()):
        raise ValueError("Invalid wallet quantities")
    trade = read_json(shared / "trade_config.json")
    pairs = expected_pairs(trade)
    state = shared / "run_state.json"
    if state.exists():
        last = read_json(state)["last_scan_id"]
        if type(last) is not int or last < 0:
            raise ValueError("Invalid scan counter")
    elif any((shared / f).exists() for f in ("market_data.csv", "ocr_complete.json")):
        raise ValueError("Existing scan data without run_state.json. Recover the counter before capture.")
    if not _same_script((ROOT / "exchange_digits.py").read_bytes(), (shared / "exchange_digits.py").read_bytes()):
        raise ValueError("Staged digit reader differs from desktop. Compare both copies before scanning.")
    if not _same_script((ROOT / "scan_protocol.py").read_bytes(), (shared / "scan_protocol.py").read_bytes()):
        raise ValueError("Staged scan protocol differs from desktop. Update laptop OCR before scanning.")
    if trade["number_of_cycles"] < 1 or trade["cycle_wait_seconds"] < 0:
        raise ValueError("Invalid scan timing")
    print(f"{config['league']} | Day {clock['league_day']} | {shared.resolve()}")
    print("Staged OCR files match desktop.")
    print(f"Shared checklist: {len(pairs)} pairs | {trade['number_of_cycles']} cycle(s)")
    print("Arbitrage Alert uses the displayed search for one cycle, owned balances and current session gold.")
    if trade.get("trade_limits"):
        print("Legacy preset limits are retained for replay only. No live preset ceilings.")
    for base, target in sorted(pairs):
        print(f"  {base} / {target}")


def live():
    """Run the desktop watcher with the overlay. Ctrl+Shift+F8 requests a scan."""
    import win32event
    from session import desktop_stop, signaled

    desktop = desktop_stop()
    while True:
        try:
            check_live()
            break
        except OSError as error:
            if desktop is None or not error.filename or not Path(error.filename).is_relative_to(SHARED):
                raise
            print(f"Waiting for the laptop share. Retrying in 30 seconds. {error}", flush=True)
            if win32event.WaitForSingleObject(desktop, 30000) == win32event.WAIT_OBJECT_0:
                return
    if desktop is not None and signaled(desktop):
        return
    (PROFILE / "live").mkdir(exist_ok=True)
    # Redirected Windows logs otherwise inherit the ANSI code page, which
    # cannot print the route arrows and can abort analysis after capture.
    env = dict(os.environ, POM_PROFILE=str(PROFILE), POM_SHARED=str(SHARED), POM_SESSION="desk-"+uuid4().hex,
               PYTHONIOENCODING="utf-8:backslashreplace", PYTHONUNBUFFERED="1")
    root = PROFILE.parents[1]
    env["POM_ASCAN_STOP"] = "Local\\PathOfMercantileScan-" + env["POM_SESSION"]
    env["POM_ASCAN_OWNER"] = str(os.getpid())
    stop = win32event.CreateEvent(None, True, False, env["POM_ASCAN_STOP"])
    watcher = None
    try:
        try:
            watcher = subprocess.Popen([sys.executable, "arbitrage_opportunity.py"], cwd=root, env=env)
        except OSError as exc:
            print(f"Analysis unavailable. Wallet remains available. {exc}", flush=True)
        env = dict(env, POM_ANALYSIS_PID=str(watcher.pid) if watcher else "unavailable")
        subprocess.run([sys.executable, "gui.py"], cwd=root, env=env, check=True)
    finally:
        win32event.SetEvent(stop)
        try:
            if watcher is not None:
                watcher.wait(timeout=8)
        except subprocess.TimeoutExpired:
            watcher.terminate()
            watcher.wait()
        finally:
            stop.Close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--last", action="store_true", help="Show last saved snapshot offline")
    modes.add_argument("--wealth", action="store_true", help="Show the F7 wallet estimate and history offline")
    modes.add_argument("--trades", action="store_true", help="Compare forecasts and recorded outcomes offline")
    modes.add_argument("--backfill", action="store_true", help="Catch up wallet and watched prices and available scan benchmarks")
    modes.add_argument("--history", metavar="ITEM", help="Read archived daily quotes and scan benchmarks offline")
    parser.add_argument("--legacy-2025", action="store_true", help="Use only the separate 2025 scan archive with --backfill or --history")
    modes.add_argument("--prepare", action="store_true", help="Stage a separate laptop OCR folder")
    modes.add_argument("--preset", choices=PRESETS, help="Update the shared checklist without changing the desk selection")
    modes.add_argument("--check", action="store_true", help="Check staged files and scan settings without starting capture")
    modes.add_argument("--live", action="store_true", help="Start the league overlay and watcher")
    args = parser.parse_args()
    try:
        if args.backfill or args.history is not None:
            import price_history
            folder = PROFILE.with_name("legacy-2025") if args.legacy_2025 else PROFILE
            if args.backfill:
                if not price_history.backfill(folder, SHARED, API, legacy=args.legacy_2025):
                    parser.exit(1, "Partial archive saved. Rerun --backfill to retry missing items.\n")
            else:
                price_history.show(folder, args.history, legacy=args.legacy_2025)
        elif args.legacy_2025:
            parser.error("--legacy-2025 only works with --backfill or --history")
        elif args.prepare:
            prepare()
        elif args.preset:
            set_preset(args.preset)
        elif args.check:
            import scan_protocol
            check_live()
            scan_protocol.ready(SHARED, read_json(PROFILE / "league.json")["league"])
            print("Laptop OCR heartbeat current. Queue clear.")
        elif args.live:
            from session import scanner_lock
            with scanner_lock():
                live()
        elif args.trades:
            import trade_log
            report = "\n".join(trade_log.display_lines(PROFILE))
            try:
                print(report)
            except UnicodeEncodeError:
                # PowerShell pipes can still use an ANSI code page.
                print(report.translate(str.maketrans({"→": "->", "−": "-", "—": "-", "·": "|"})))
        elif args.last:
            latest = max((PROFILE / "snapshots").glob("*.json"), default=None)
            if latest is None:
                parser.error("No saved baseline. Run python ascan.py first.")
            show(latest)
        else:
            if not args.wealth:
                print("Saved reference snapshot", snapshot(PROFILE))
            print("Wallet estimate before fees")
            print("\n".join(wealth.display_lines(PROFILE, details=True)))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        parser.exit(1, f"ascan: {error}\n")
