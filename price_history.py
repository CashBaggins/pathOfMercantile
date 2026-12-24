"""Local research archive. Nothing here supplies orders or prices to the live scanner."""
import csv
import json
import math
import sqlite3
import time
from collections import defaultdict
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone, timedelta
from io import StringIO

import requests
from market_reference import daily_rows
from ascan_settings import ROOT, WALLET_CATEGORIES, verify_league


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def initialize(db, league):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK(id=1), league TEXT);
        CREATE TABLE IF NOT EXISTS daily (
            item TEXT, day TEXT, quote TEXT, rate REAL NOT NULL, volume_primary REAL,
            fetched_utc TEXT, PRIMARY KEY(item,day,quote));
        CREATE TABLE IF NOT EXISTS fetches (
            item TEXT PRIMARY KEY, url TEXT, checked_utc TEXT, row_count INTEGER);
        CREATE TABLE IF NOT EXISTS scans (
            scan_id INTEGER, item TEXT, captured_utc TEXT, divine_per_unit REAL NOT NULL,
            PRIMARY KEY(scan_id,item));
        CREATE TABLE IF NOT EXISTS logged (
            scan_id INTEGER, item TEXT, logged_utc TEXT, divine_per_unit REAL NOT NULL,
            PRIMARY KEY(scan_id,item));
        CREATE VIEW IF NOT EXISTS benchmarks AS
            SELECT scan_id,item,captured_utc AS stamp,divine_per_unit,'OCR' AS source FROM scans
            UNION ALL
            SELECT scan_id,item,logged_utc,divine_per_unit,'log' FROM logged
            WHERE NOT EXISTS (SELECT 1 FROM scans s WHERE s.scan_id=logged.scan_id AND s.item=logged.item);
    """)
    with db:
        db.execute("INSERT OR IGNORE INTO profile VALUES (1,?)", (league,))
        if db.execute("SELECT league FROM profile").fetchone()[0] != league:
            raise ValueError("History belongs to a different league")


def import_log(db, path, start, end):
    """Keep the desktop record even for a missing capture. Never use a different scan."""
    with db, path.open(encoding="utf-8-sig", newline="") as raw:
        for row in csv.DictReader(raw):
            if row["benchmark_currency"] != "Divine Orb" or row["currency"] == "Divine Orb":
                continue
            stamp = datetime.fromisoformat(row["timestamp"])
            rate = float(row["value_in_benchmark"])
            if start <= stamp < end and math.isfinite(rate) and rate > 0:
                db.execute("INSERT OR REPLACE INTO logged VALUES (?,?,?,?)",
                           (int(row["scan_id"]), row["currency"], stamp.astimezone(timezone.utc).isoformat(), rate))


def confirmed_rows(path, league, profile=None):
    """Only use complete, pixel-checked books for current-league backfills."""
    import pandas as pd
    import discovery_coverage as coverage
    from arbitrage_opportunity import validated_books, check_captures

    raw = pd.read_csv(path)
    for scan, frame in raw.groupby("scan_id", dropna=False):
        try:
            if not str(scan).isdecimal():
                raise ValueError("Invalid scan id")
            # The selected pairs can change between scans. Each historical
            # book needs both sides, independently of today's active preset.
            history = coverage.historical_plan(profile, int(scan))
            if history:
                saved, report = history
                pairs = set(map(tuple, saved["request"]["pairs"]))
                if report:
                    for outcome in report["markets"]:
                        lot = frame[frame.lot_id == outcome["lot_id"]]
                        if (coverage.depth_id(lot) != outcome["depth"]
                                or not lot.timestamp_utc.eq(outcome["utc"]).all()):
                            raise ValueError("Historical depth changed")
            else:
                pairs = set(zip(frame["currency_have"], frame["currency_want"]))
            rows, _ = validated_books(frame, pairs)
            check_captures(rows, int(scan), path.parent, league,
                           session=saved["session"] if history else None)
        except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
            print(f"Held scan {scan} out of price history: {error}")
            continue
        yield from rows.to_dict("records")


def import_scans(db, path, start, end, *, league=None, profile=None):
    """Rebuild benchmark inputs from saved OCR rows, even if the watcher was offline."""
    from arbitrage_opportunity import BENCHMARK_CURRENCY as base, build_robust_benchmark_rates

    books = defaultdict(lambda: defaultdict(list))
    timestamps = {}
    def legacy_rows():
        with path.open(encoding="utf-8-sig", newline="") as raw:
            yield from csv.DictReader(raw)

    source = legacy_rows() if league is None else confirmed_rows(path, league, profile)
    for row in source:
        if row["currency_have"] != base or row["trade_type"] != "competing_trades":
            continue
        if not 1 <= int(row["row_num"]) <= 5:
            continue
        when = datetime.fromisoformat(row["timestamp_utc"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if not start <= when < end:
            continue
        scan, item = int(row["scan_id"]), row["currency_want"]
        ratio, stock = float(row["ratio"]), int(row["stock"])
        if not (math.isfinite(ratio) and ratio > 0 and stock > 0 and item):
            continue
        books[scan][item].append((ratio, stock))
        timestamps[scan, item] = when.astimezone(timezone.utc).isoformat()

    with db, redirect_stdout(StringIO()):
        for scan, pairs in books.items():
            market = {base: {item: {"competing_trades": sorted(rows)} for item, rows in pairs.items()}}
            rates = build_robust_benchmark_rates(market, [base, *pairs], base)
            db.executemany("INSERT OR REPLACE INTO scans VALUES (?,?,?,?)",
                           [(scan, item, timestamps[scan, item], rates[item]) for item in pairs
                            if math.isfinite(rates[item]) and rates[item] > 0])
    return len(books)


def due(db, item, now):
    """Each fetch covers all available days. Resume immediately for failed or lost data."""
    result = db.execute("""SELECT checked_utc,row_count,(SELECT COUNT(*) FROM daily WHERE item=?)
                           FROM fetches WHERE item=?""", (item, item)).fetchone()
    if not result or not result[1] or result[1] != result[2]:
        return True
    last = datetime.fromisoformat(result[0])
    return last.date() != now.date() or now - last >= timedelta(hours=1)


def save_item(db, name, data, url, start, end, now):
    rows = daily_rows(name, data, start, end, now)
    with db:
        db.executemany("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?)", rows)
        db.execute("""INSERT OR REPLACE INTO fetches SELECT ?,?,?,COUNT(*) FROM daily WHERE item=?""",
                   (name, url, now.isoformat(), name))
    return len(rows)


def fetch(session, url, **params):
    for attempt in range(3):
        response = session.get(url, params=params, timeout=(5, 15))
        if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
            response.raise_for_status()
            return response.json(), response.url
        delay = response.headers.get("Retry-After", "")
        if not delay.isdecimal() and delay:
            response.raise_for_status()
        seconds = int(delay) if delay else 2 ** (attempt + 1)
        if seconds > 30:
            response.raise_for_status()
        time.sleep(seconds)


def catch_up(db, session, api, league, names, start, end, now, categories=WALLET_CATEGORIES):
    pending = {name for name in names if due(db, name, now)}
    print(f"poe.ninja | {len(pending)} of {len(names)} items due", flush=True)
    if not pending:
        return True
    details = api.rsplit("/", 1)[0] + "/details"
    for category in categories:
        if not pending:
            break
        overview, _ = fetch(session, api, league=league, type=category)
        for item in overview["items"]:
            name = item["name"]
            if name not in pending:
                continue
            time.sleep(0.5)
            try:
                data, url = fetch(session, details, league=league, type=category, id=item["detailsId"])
                save_item(db, name, data, url, start, end, now)
                pending.remove(name)
            except (requests.RequestException, KeyError, TypeError, ValueError) as error:
                print(f"{name}: {error}", flush=True)
                if isinstance(error, requests.HTTPError) and error.response.status_code == 429:
                    raise
    if pending:
        print("Missing or failed:", ", ".join(sorted(pending)))
    return not pending


def backfill(folder, shared, api, *, legacy=False):
    now = datetime.now(timezone.utc)
    if legacy:
        league = "Legacy 2025"
        start, end = (datetime(year, 1, 1, tzinfo=timezone.utc) for year in (2025, 2026))
        log = folder.parents[1] / "robust_rates_log.csv"
        source = shared.parents[1] / "market_data.csv"
        folder.mkdir(exist_ok=True)
    else:
        config = read(folder / "league.json")
        league = config["league"]
        start = datetime.fromisoformat(config["start_utc"])
        end = min(now, datetime.fromisoformat(config["end_utc"])) if config.get("end_utc") else now
        log = folder / "live" / "robust_rates_log.csv"
        source = shared / "market_data.csv"
    if start >= end:
        raise ValueError("No elapsed league time")
    path = folder / "history.sqlite3"
    with closing(sqlite3.connect(path)) as db, requests.Session() as session:
        initialize(db, league)
        ok = True
        for file, importer in ((log, import_log), (source, import_scans)):
            try:
                if file.is_file():
                    if file == source and not legacy:
                        verify_league(folder, shared)
                        import_scans(db, file, start, end, league=league, profile=folder)
                    else:
                        importer(db, file, start, end)
                else:
                    print(f"No file available at {file}. Preserving archived rates.")
            except (OSError, KeyError, TypeError, ValueError, csv.Error) as error:
                print(f"Could not import {file}: {error}")
                ok = False
        print("Archived scan benchmarks:", db.execute("SELECT COUNT(*) FROM benchmarks").fetchone()[0])
        if legacy:
            print(path)
            return ok
        # Follow strategy input prices even with no position in the wallet.
        names = set(read(folder / "my_currency.json"))
        extras = read(ROOT / "currency_extras.json")
        for category in WALLET_CATEGORIES:
            names.update(extras.get(category, {}))
        names.difference_update(extras["Unquoted"])
        ok = catch_up(db, session, api, league, names, start, end, now) and ok
        n, count, first, last = db.execute(
            "SELECT COUNT(DISTINCT item),COUNT(*),MIN(day),MAX(day) FROM daily").fetchone()
        print(f"{n} items | {count} daily pair quotes | {first} through {last} UTC")
        expected = ((end - timedelta(microseconds=1)).date() - start.date()).days + 1
        for item, days in db.execute("SELECT item,COUNT(DISTINCT day) FROM daily GROUP BY item"):
            if days < expected:
                print(f"{item}: {days}/{expected} UTC days with prices")
        print(path)
        return ok


def show(folder, name, *, legacy=False):
    path = folder / "history.sqlite3"
    if not path.exists():
        raise ValueError("Run python ascan.py --backfill first")
    league = "Legacy 2025" if legacy else read(folder / "league.json")["league"]
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT league FROM profile").fetchone()[0] != league:
            raise ValueError("History belongs to a different league")
        days = defaultdict(dict)
        for day, quote, rate, volume, fetched in db.execute(
                "SELECT day,quote,rate,volume_primary,fetched_utc FROM daily WHERE item=? COLLATE NOCASE ORDER BY day",
                (name,)):
            label = day + (" partial" if day == fetched[:10] else "")
            days[label][quote] = f"{rate:.7g}" + ("*" if not volume else "")
        inverse = name.casefold() == "divine orb"
        scans = db.execute("""SELECT stamp,scan_id,divine_per_unit,source FROM benchmarks
                              WHERE item=? COLLATE NOCASE ORDER BY stamp DESC LIMIT 10""",
                           ("Exalted Orb" if inverse else name,)).fetchall()
        if not days and not scans:
            raise ValueError(f"No archived prices for {name}")
        print(f"{league} | {name}")
        if days:
            print("poe.ninja daily rates per unit (* no reported volume)")
            print(f"{'UTC date':<20} {'Ex':>13} {'Chaos':>13} {'Div':>13}")
        for day, prices in days.items():
            print(f"{day:<20} " + " ".join(f"{prices.get(q, '-'):>13}" for q in ('exalted', 'chaos', 'divine')))
        unit = "Ex" if inverse else "Div"
        print(f"Scan benchmarks | latest 10 available | {unit} per unit")
        if not scans:
            print("No archived scan rate for this item.")
        for stamp, scan, rate, source in scans:
            print(f"{stamp}  scan {scan} ({source})  {(1 / rate if inverse else rate):.8g} {unit}")
