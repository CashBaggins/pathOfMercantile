"""One-way export of ascan observations. Default output stays on the desktop."""
import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

import wealth
from archive_progress import CopyProgress
from archive_wire import record
from ascan_settings import PROFILE, ROOT, read_json, get_settings, verify_league

BUNDLE = ROOT / "nas"
FILES = ("compose.yaml", "001_archive.sql", "002_history.sql", "import.sql", "archive.sh")
REMOTE_SCRIPT = "/volume1/python_projects/path-of-mercantile-archive/archive.sh"
SSH = ("ssh", "-t", "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=192.168.100.241",
       "CashBaggins@192.168.0.34")


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def records(folder, league, *, progress=None):
    for filename, tables in [
        ("history.sqlite3", [("daily","daily","fetched_utc"), ("scans","ocr","captured_utc"),
                             ("logged","log","logged_utc")]),
        ("observations.sqlite3", [("wallet","wallet","observed_utc")])
    ]:
        path = folder / filename
        if not path.exists():
            continue
        # Release the live writer before serializing any data or accessing SMB.
        with closing(sqlite3.connect(":memory:")) as db:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as src:
                # Never pin a read transaction on the recorder. Record actual
                # BUSY/LOCKED callbacks independently of rewound page progress.
                monitor = CopyProgress(f"{league}/{filename}", progress) if progress else None
                src.backup(db, pages=128, sleep=0.05, progress=monitor)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError(f"SQLite check failed for {path}")
            db.row_factory = sqlite3.Row
            if filename == "history.sqlite3":
                profile = dict(db.execute("SELECT * FROM profile").fetchone())
                if profile["league"] != league:
                    raise ValueError(f"Wrong league at {path}")
                meta = read_json(folder / "league.json") if (folder / "league.json").exists() else {}
                stamp = meta.get("start_utc") or db.execute("SELECT min(captured_utc) FROM scans").fetchone()[0]
                if stamp:
                    yield record(league, "profile", [profile["id"], meta.get("end_utc")], stamp,
                                 dict(profile, **meta))
                tables.append(("fetches", "fetch", "checked_utc"))
            else:
                names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "currency_checks" in names:
                    for r in db.execute("SELECT * FROM currency_checks"):
                        yield record(league, "check", [r["first_utc"], r["confirmed_utc"]],
                                     r["confirmed_utc"], {k: v for k, v in dict(r).items() if v is not None})
                if "gold_sessions" in names:
                    for r in db.execute("SELECT * FROM gold_sessions"):
                        yield record(league, "session", [r["id"], r["seen"], r["ended"]], utc(r["seen"]), dict(r))
                    for r in db.execute("SELECT * FROM gold_states"):
                        # Preserve byte-identical historical packets across the additive migration.
                        data = {k: v for k, v in dict(r).items()
                                if k not in ("panel", "map_gold", "bag", "trace") or v is not None}
                        if "trace" in data:
                            data["trace"] = json.loads(data["trace"])
                        yield record(league, "state", [r["session"], r["start"], r["stop"]], utc(r["stop"]), data)
                    for r in db.execute("""SELECT l.*, w.observed_utc FROM gold_links l
                                           LEFT JOIN wallet w ON w.id=l.id"""):
                        yield record(league, "link", r["id"], r["observed_utc"], dict(r))
            for table, source, timestamp in tables:
                for row in db.execute(f"SELECT * FROM {table}"):
                    data = dict(row)
                    if source == "daily":
                        key = [data[k] for k in ("item","day","quote","fetched_utc")]
                    elif source == "wallet":
                        key = data["id"]
                    elif source == "fetch":
                        key = [data["item"], data[timestamp]]
                    else:
                        key = [data["scan_id"],data["item"],data[timestamp],data["divine_per_unit"]]
                    yield record(league, source, key, data[timestamp], data)


def rows(path):
    """Reject a half-written tail or malformed header instead of inventing values."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"Invalid header in {path}")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"Incomplete line {reader.line_num} in {path}")
            yield row


def wallet_records(folder, league):
    path = wealth.ledger(folder)
    if not path.exists():
        return
    with wealth._writer(path):
        ledger = list(rows(path))
    refs = {}
    start = read_json(folder / "league.json")["start_utc"]
    for snap in sorted((folder / "snapshots").glob("*.json")):
        data = read_json(snap)
        if data["league"] != league or data["start_utc"] != start:
            raise ValueError(f"Wrong league in {snap}")
        stamp = data["checked_utc"]
        refs[stamp] = data["divine_per_unit"]
        yield record(league, "reference", stamp, stamp, data)

    markets = {}
    for row in ledger:
        if row["Event"] in ("Scan", "Replay"):
            scan = int(row["ScanID"])
            origin = row["Event"]
            name = (folder / "live" / "robust_rates_log.csv" if origin == "Scan" else
                    folder / "replays" / f"scan_{scan:06d}" / "rates.csv")
            if scan in markets:
                raise ValueError(f"Ambiguous market for scan {scan}")
            markets[scan] = (origin, wealth.read_rates(name, scan))

    for row in ledger:
        stamp = row["Timestamp"]
        event = row["Event"]
        amounts = wealth._counts(row)
        ref = refs[row["ReferenceUTC"]] if row["ReferenceUTC"] else {}
        origin, scanned = markets[int(row["ScanID"])] if row["ScanID"] else (None, {})
        mark = wealth.value_wallet(amounts or {wealth.DIV: 0}, ref, scanned)
        for name in ("Held", "Priced", "TotalDiv", "TotalEx", "ScanPriced", "ScanDiv"):
            if (float(row[name]) if row[name] else None) != mark[name]:
                raise ValueError(f"Cannot reproduce {name} at {stamp}. Check the exact saved rates.")
        data = {k: row[k] or None for k in wealth.FIELDS}
        data["BalanceRead"] = json.loads(row["BalanceRead"] or "null")
        data.update(holdings=amounts, market=origin, scan_rates=scanned)
        yield record(league, "wealth", [stamp, event, row["ScanID"]], stamp, data)


def activity_records(folder, league, shared):
    for filename, source in (("executed_trades.csv", "trade"), ("opportunity_log.csv", "opportunity")):
        path = folder / "live" / filename
        if not path.is_file():
            continue
        with wealth._writer(path):
            entries = list(rows(path))
        for row in entries:
            if source == "trade":
                stamp = row.get("UpdatedUTC") or row["Timestamp"]
                key = [row["ScanID"], row.get("Session"), row.get("AlertUTC"), stamp]
                for k in ("Prediction", "PredictedNet", "ActualNet", "NetVariance", "ActualOrders", "Evidence"):
                    row[k] = json.loads(row.get(k) or "null")
            else:
                stamp = row["timestamp"]
                key = [row["scan_id"], stamp, row["path_string"], row["investment_raw_units"]]
            yield record(league, source, key, stamp, row)

    # Keep competing and available depth, with live and reconstructed data separate.
    books = [(p, "replay") for p in sorted((folder / "replays").glob("scan_*/market_data.csv"))]
    try:
        if not (shared / "market_data.csv").is_file():
            raise FileNotFoundError(shared)
        verify_league(folder, shared)
        books.append((shared / "market_data.csv", "live"))
    except OSError as error:
        print(f"Laptop book unavailable ({error}). Existing NAS records are retained. Retry when connected.")
    for path, origin in books:
        if origin == "replay":
            verify_league(folder, path.parent)
        for row in rows(path):
            stamp = datetime.fromisoformat(row["timestamp_utc"])
            if stamp.tzinfo is None:  # OCR writes UTC without an offset.
                stamp = stamp.replace(tzinfo=timezone.utc)
            key = [origin, row["scan_id"], row["lot_id"], row["trade_type"], row["row_num"]]
            yield record(league, "book", key, stamp.isoformat(), dict(row, origin=origin))


def combined(folder, shared, original, *, progress=None):
    league = read_json(folder / "league.json")["league"]
    for required in (folder / "history.sqlite3", folder / "observations.sqlite3", wealth.ledger(folder)):
        if not required.is_file():
            raise FileNotFoundError(f"Missing current league history at {required}")
    # The original v1 export can contain earlier revisions that SQLite has replaced.
    prior = {}
    if original.exists():
        with original.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.reader(stream, strict=True):
                if len(row) != 5 or row[0] not in (league, "Legacy 2025") or row[1] not in ("daily", "ocr", "log", "wallet"):
                    raise ValueError(f"Unexpected v1 data in {original}")
                key = tuple(row[:3])
                if key in prior:
                    raise ValueError(f"Duplicate key in {original}")
                prior[key] = tuple(row)
    for source in (records(folder, league, progress=progress),
                   records(folder.with_name("legacy-2025"), "Legacy 2025", progress=progress),
                   wallet_records(folder, league), activity_records(folder, league, shared)):
        for row in source:
            old = prior.pop(row[:3], None)
            if old and (old[3] != row[3] or json.loads(old[4]) != json.loads(row[4])):
                raise ValueError(f"Conflicting original observation {row[:3]}")
            yield row
    print(f"Retained {len(prior)} earlier observations from the original export.")
    yield from prior.values()


def export(out, folder=PROFILE, shared=None):
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{uuid4().hex}.partial")
    counts = Counter()
    original = out.parent / "observations.csv"
    if out == original:
        raise ValueError("Keep the v1 export unchanged")
    try:
        with tmp.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            for row in combined(folder, shared or get_settings().league_share, original):
                writer.writerow(row)
                counts[row[0], row[1]] += 1
        if not counts:
            raise ValueError("No observations available")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    for (league, source), count in sorted(counts.items()):
        print(f"{league:<26} {source:<14} {count:>8}")
    print(f"{counts.total()} source records in {out}")
    return counts


def packet(out):
    # Single immutable file. No clock or path in its digest.
    payload = gzip.compress(out.read_bytes(), compresslevel=5, mtime=0)
    pending = out.parent / "pending"
    pending.mkdir(exist_ok=True)
    name = hashlib.sha256(payload).hexdigest() + ".csv.gz"
    dest = pending / name
    if not dest.exists():
        tmp = pending / (uuid4().hex + ".partial")
        tmp.write_bytes(payload)
        os.replace(tmp, dest)
    return dest


def check_scripts(target, *, install=False):
    if install:
        target.mkdir(exist_ok=True)
    for name in FILES:
        dest = target / name
        src = (BUNDLE/name).read_bytes().replace(b"\r\n", b"\n")
        if install and not dest.exists():
            with dest.open("xb") as handle:
                handle.write(src)
        if dest.read_bytes() != src:
            raise ValueError(f"Different deployment file already present. Review {dest}")


def stage(out, target, *, install=True):
    pending = packet(out).parent
    check_scripts(target, install=install)
    inbox = target / "inbox"
    inbox.mkdir(exist_ok=True)
    for file in sorted(pending.glob("*.csv.gz")):
        content = file.read_bytes()
        if file.name != hashlib.sha256(content).hexdigest() + ".csv.gz":
            raise ValueError(f"Damaged desktop packet {file}")
        dest = inbox / file.name
        if not dest.exists():
            staged = inbox / (uuid4().hex + ".partial")
            with staged.open("xb") as handle:
                handle.write(content)
            if staged.read_bytes() != content:
                raise OSError("NAS readback mismatch")
            os.replace(staged, dest)
        if dest.read_bytes() != content:
            raise OSError(f"NAS readback mismatch at {dest}")
        file.unlink()  # Only dequeue the temporary copy once the NAS has the exact bytes.
        print(f"Verified {dest}. Ready for import.")


def remote_action(action, value):
    if action == "at":
        if not value or datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("Use an ISO timestamp with a UTC offset")
        return ["at", datetime.fromisoformat(value).isoformat()]
    if action == "verify":
        if not re.fullmatch(r"backups/mercantile-\d{8}T\d{6}Z-\d+\.dump", value or ""):
            raise ValueError("Supply the backups/mercantile-....dump path printed by backup")
        return ["verify", value]
    if value or action not in ("setup", "import", "sync", "status", "backup"):
        raise ValueError("Unexpected NAS command or argument")
    return ["import" if action == "sync" else action]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--stage", action="store_true", help="Prepare NAS scripts and queue the first import")
    action.add_argument("--sync", action="store_true", help="Send data to the prepared inbox, retrying pending exports")
    action.add_argument("--nas", choices=("setup","sync","import","status","at","backup","verify"),
                        help="Run from desktop PowerShell. Setup uses the staged packet. Sync exports and imports.")
    parser.add_argument("value", nargs="?", help="Timestamp for at or dump path for verify")
    args = parser.parse_args(argv)
    if args.value is not None and not args.nas:
        parser.error("Unexpected argument")
    command = remote_action(args.nas, args.value) if args.nas else None
    out = BUNDLE / "inbox" / "current.csv"
    if not args.nas or args.nas == "sync":
        with wealth._writer(out):
            export(out)
            if args.stage or args.sync or args.nas == "sync":
                stage(out, get_settings().archive_share, install=args.stage)
    if command:
        target = get_settings().archive_share
        if args.nas != "sync":
            check_scripts(target)
        if command[0] in ("setup", "import") and not any((target/"inbox").glob("*.csv.gz")):
            raise ValueError("No staged packet. Run python .\\archive_export.py --stage first.")
        # Let the user's terminal handle authentication. Never hold the desktop
        # writer lock while waiting for SSH or sudo.
        result = subprocess.run([*SSH, shlex.join(["sudo", "bash", REMOTE_SCRIPT, *command])])
        return result.returncode
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
