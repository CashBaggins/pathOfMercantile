"""Private NAS worker. PostgreSQL is reachable on its own loopback only."""
import csv
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from archive_wire import atomic, digest, encode, now, read, save
from market_store import load, series, stamp

DB = "mercantile"
COUNTS = """SELECT (SELECT count(*) FROM archive), (SELECT count(*) FROM archive_packets),
                   (SELECT count(*) FROM gold_events), (SELECT count(*) FROM wealth_events),
                   (SELECT count(*) FROM trade_history), (SELECT count(*) FROM price_observations)"""


def run(*args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=900, check=False)
    if result.returncode:
        raise RuntimeError(args[0] + " failed: " + result.stderr.decode("utf-8", "replace")[-600:])
    return result.stdout.decode("utf-8").strip()


def sql(query, db=DB):
    return run("psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", query)


def unpack(path, league):
    blob = path.read_bytes()
    key = digest(blob)
    if path.name != key + ".csv.gz":
        raise ValueError("Packet checksum mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        data = stream.read(128 * 1024**2 + 1)
    if len(data) > 128 * 1024**2 or not data.endswith(b"\n"):
        raise ValueError("Oversize or incomplete packet")
    # One CSV record per line. JSON already escapes newlines. Do not pass a
    # client-side end-of-copy marker, invalid league, or wallet data from prices.
    for line in data.decode().split("\n")[:-1]:
        name, source, _, stamp, payload = next(csv.reader([line], strict=True))
        if name not in (league, "Legacy 2025") or datetime.fromisoformat(stamp).tzinfo is None:
            raise ValueError("Invalid packet league or timestamp")
        if path.parent.name == "prices":
            if name != league or source not in ("daily", "fetch", "reference"):
                raise ValueError("Unexpected source in price packet")
            if source == "reference" and json.loads(payload)["league"] != league:
                raise ValueError("Wrong reference league")
    return key, data


def ingest(path, results, league, importer):
    key, content = unpack(path, league)
    run("psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", DB,
        "-c", f"BEGIN; SET LOCAL mercantile.digest = '{key}'; CREATE TEMP TABLE incoming (LIKE archive INCLUDING ALL);",
        "-c", r"\copy incoming FROM STDIN WITH (FORMAT csv, ENCODING 'UTF8')",
        "-c", importer, data=content)
    if path.parent.name == "desktop":
        save(results / "acks" / (key + ".json"), {"committed": now().isoformat(), "digest": key})
    path.unlink()


def ingest_research(root, config):
    """Read the public worker's immutable files. PostgreSQL is the receipt index."""
    folder = series(root / "markets", config)
    # Read all series keys in one call. No interpolation of league or item names.
    keys = json.loads(sql("""SELECT coalesce(json_agg(json_build_array(league,
        extract(epoch FROM league_start)::bigint,kind,extract(epoch FROM slot)::bigint)), '[]')
        FROM market_research"""))
    start = datetime.fromisoformat(config["start_utc"])
    done = {(kind, slot) for league, first, kind, slot in keys
            if league == config["league"] and first == start.timestamp()}
    pending = []
    for kind in ("forecasts", "hours"):
        for path in (folder / kind).glob("*.json.gz"):
            slot = int(path.name.split(".")[0])
            if (kind, slot) not in done:
                pending.append((slot, kind, path))
    # Bound first-install memory and the time taken away from wallet imports.
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    batch = sorted(pending, reverse=True)[:32]
    for slot, kind, path in batch:
        obj = load(path)
        if obj["league"] != config["league"] or obj["start_utc"] != config["start_utc"]:
            raise ValueError("Research record belongs to another league")
        body = encode(obj)
        writer.writerow([obj["league"], obj["start_utc"], kind, stamp(slot),
                         obj["seen"], digest(body), body.decode()])
    if batch:
        run("psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", DB,
            "-c", "BEGIN; CREATE TEMP TABLE research_batch (LIKE market_research INCLUDING ALL);",
            "-c", r"\copy research_batch FROM STDIN WITH (FORMAT csv, ENCODING 'UTF8')",
            "-c", """INSERT INTO market_research SELECT * FROM research_batch ON CONFLICT DO NOTHING;
                DO $$ BEGIN IF EXISTS (SELECT FROM research_batch b JOIN market_research m
                    USING (league,league_start,kind,slot) WHERE b.checksum <> m.checksum)
                    THEN RAISE EXCEPTION 'Different exchange records for one slot'; END IF; END $$;
                COMMIT;""", data=buf.getvalue().encode())
        done.update((kind, slot) for slot, kind, _ in batch)
    return dict(hours=sum(kind == "hours" for kind, _ in done),
                forecasts=sum(kind == "forecasts" for kind, _ in done), pending=len(pending)-len(batch))


def publish(results, config, state):
    league = config["league"]
    if not re.fullmatch(r"[A-Za-z0-9 '()-]+", league):
        raise ValueError("Invalid league")
    where = "league='" + league.replace("'", "''") + "'"
    snap = sql(f"""SELECT payload FROM archive WHERE {where} AND source='reference'
                   AND payload->>'producer'='nas' ORDER BY observed_at DESC LIMIT 1""")
    if snap:
        quote = json.loads(snap)
        if state.get("published") != quote["checked_utc"] or not (results / "latest.json").exists():
            save(results / "latest.json", quote)
            state["published"] = quote["checked_utc"]
    # Publish one consistent, committed version of primary history. A small
    # manifest lets the desktop skip SMB reads when the daily feed is unchanged.
    version = sql(f"SELECT count(*),max(observed_at) FROM archive WHERE {where} AND source='fetch'")
    index = results / "daily.json"
    if state.get("history") == version and index.exists() and (results / "daily.json.gz").exists():
        return
    rows = sql(f"""SELECT json_build_object('league', '{league.replace("'", "''")}',
        'daily', (SELECT json_agg(payload) FROM (
            SELECT DISTINCT ON (payload->>'item',payload->>'day',payload->>'quote') payload
            FROM archive WHERE {where} AND source='daily'
            ORDER BY payload->>'item',payload->>'day',payload->>'quote',observed_at DESC) d),
        'fetches', (SELECT json_agg(payload) FROM (
            SELECT DISTINCT ON (payload->>'item') payload FROM archive WHERE {where} AND source='fetch'
            ORDER BY payload->>'item',observed_at DESC) f))""")
    content = gzip.compress(rows.encode(), mtime=0)
    atomic(results / "daily.json.gz", content)
    save(index, dict(digest=digest(content), league=league, version=version))
    state["history"] = version


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup(folder, at, research=False):
    dest = folder / f"auto-{at:%Y-%m-%d}.dump"
    meta = dest.with_suffix(".json")
    if dest.is_file() and meta.is_file():
        return dest
    tmp = dest.with_suffix(".partial")
    counts = sql(COUNTS)
    if research:
        research_count = sql("SELECT count(*) FROM market_research")
    run("pg_dump", "-Fc", "-d", DB, "-f", str(tmp))
    run("pg_restore", "-l", str(tmp))
    if counts != sql(COUNTS):
        raise RuntimeError("Archive changed during dump. Retrying on next cycle.")
    info = dict(created=at.isoformat(), digest=checksum(tmp), counts=counts)
    if research:
        info["research_count"] = research_count
    os.replace(tmp, dest)
    save(meta, info)
    return dest


def restore_check(dest):
    info = read(dest.with_suffix(".json"))
    if checksum(dest) != info["digest"]:
        raise ValueError("Backup checksum mismatch")
    scratch = "mercantile_probe_" + uuid4().hex
    run("createdb", "-T", "template0", scratch)
    try:
        run("pg_restore", "--exit-on-error", "-d", scratch, str(dest))
        if sql(COUNTS, scratch) != info["counts"]:
            raise ValueError("Restored counts differ from dump")
        if "research_count" in info and sql("SELECT count(*) FROM market_research", scratch) != info["research_count"]:
            raise ValueError("Restored market history differs from dump")
    finally:
        run("dropdb", scratch)


def prune(folder, at):
    # Only prune our own complete, older dumps after a successful recovery drill.
    for info in folder.glob("auto-????-??-??.json"):
        if not re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}", info.stem):
            continue
        if info.stem[5:] < (at - timedelta(days=30)).date().isoformat() and "digest" in read(info):
            info.with_suffix(".dump").unlink(missing_ok=True)
            info.unlink()


def tick(root, config, importer, at=None):
    at = at or now()
    results, backups = root / "results", root / "backups"
    path = results / "maintenance.json"
    state = read(path)
    errors = {}
    state.update(league=config["league"], heartbeat=at.isoformat(), phase="working", errors=errors, imported=0)
    save(path, state)
    for source in ("prices", "desktop"):
        for file in sorted((root / source).glob("*.csv.gz"), key=lambda p: p.stat().st_mtime_ns):
            try:
                ingest(file, results, config["league"], importer)
                state["imported"] += 1
                state[source + "_commit"] = now().isoformat()
            except Exception as error:
                errors[file.name] = str(error)
    try:
        publish(results, config, state)
    except Exception as error:
        errors["publish"] = str(error)
    research = (root / "markets").is_dir()
    if research:
        try:
            state["markets"] = ingest_research(root, config)
        except Exception as error:
            errors["markets"] = str(error)
    try:
        dest = backup(backups, at, research)
        state["backup"] = dest.name
        if not state.get("verified") or at - datetime.fromisoformat(state["verified"]) >= timedelta(days=7):
            restore_check(dest)
            state.update(verified=at.isoformat(), verified_dump=dest.name)
            prune(backups, at)
    except Exception as error:
        errors["recovery"] = str(error)
    state.update(heartbeat=now().isoformat(), phase="idle")
    save(path, state)
    print(encode(state).decode())
    return state


if __name__ == "__main__":
    while True:
        try:
            tick(Path("/"), read(Path("config.json")), Path("import.sql").read_text())
        except Exception as failure:
            print("Maintenance retry in 5 minutes", failure)
        time.sleep(300)
