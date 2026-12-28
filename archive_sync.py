"""Desktop side of the archive bridge. No UI, input, network prices or database secrets."""
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime

from archive_progress import Progress
import archive_export
import price_history
import review_archive
import review_audit
import wealth
from archive_wire import atomic, digest, encode, now, pack, read, save
from ascan_settings import PROFILE, WALLET_CATEGORIES, get_settings, read_json, verify_league
from market_reference import league_clock

LOCAL = archive_export.BUNDLE / "inbox" / "automation"


def initialize(db):
    review_archive.initialize(db)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS seen (hash BLOB PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS pending (
            digest TEXT PRIMARY KEY, content BLOB NOT NULL, created TEXT NOT NULL, rows INTEGER);
        CREATE TABLE IF NOT EXISTS bookmarks (key TEXT PRIMARY KEY, value TEXT);
    """)


def _packets(fresh):
    # Session.finish can append final observations or close a gold sample
    # without advancing the interval endpoints. V1 rejects a changed body for
    # that key. Keep its exact bytes pending independently of unrelated rows.
    regular = []
    for row in fresh:
        # A false positive here only costs a separate packet. No new parsing
        # requirement on evidence or changes to its identity and timestamps.
        if row[1] == "state" and ('"shutdown"' in row[4] or '"queue overflow"' in row[4]):
            if regular:
                yield regular
                regular = []
            yield [row]
            continue
        regular.append(row)
        if len(regular) == 4000:
            yield regular
            regular = []
    if regular:
        yield regular


def enqueue(db, rows, reconcile=False):
    """The seen index and the only unsent copy always commit or roll back together."""
    fresh = []
    with db:
        if reconcile:
            db.execute("DELETE FROM seen")
        for row in rows:
            fingerprint = hashlib.sha256(encode(row)).digest()
            if db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (fingerprint,)).rowcount:
                fresh.append(row)
        # Chunk large initial loads. PostgreSQL retries any wallet that arrives
        # ahead of its exact reference rather than substituting the latest price.
        for chunk in _packets(fresh):
            data = pack(chunk)
            db.execute("INSERT OR IGNORE INTO pending VALUES (?,?,?,?)",
                       (digest(data), data, now().isoformat(), len(chunk)))
    return len(fresh)


def deliver(db, remote):
    acknowledged = 0
    damaged = []
    for key, data, count in db.execute("SELECT digest,content,rows FROM pending ORDER BY created").fetchall():
        ack = remote / "results" / "acks" / (key + ".json")
        receipt = read(ack)
        if receipt.get("digest") == key and receipt.get("committed"):
            with db:
                db.execute("DELETE FROM pending WHERE digest=?", (key,))
            acknowledged += count
            ack.unlink(missing_ok=True)
            continue
        if key != digest(data):
            damaged.append("local " + key)
            continue
        path = remote / "desktop" / (key + ".csv.gz")
        if db.execute("SELECT 1 FROM review_revisions WHERE packet=?", (key,)).fetchone():
            # Older workers accept *.csv.gz. Stage reviews without feeding a type
            # PostgreSQL cannot accept until the migration publishes its marker.
            waiting = path.with_suffix(".gz.review")
            if read(remote / "results" / "review-schema.json").get("version") != 1:
                path = waiting
            elif waiting.exists() and not path.exists():
                if digest(waiting.read_bytes()) != key:
                    damaged.append("staged review " + key)
                    continue
                waiting.rename(path)
        if not path.exists():
            atomic(path, data)
        try:
            if digest(path.read_bytes()) != key:
                damaged.append("remote " + key)
        except FileNotFoundError:
            if not ack.exists():
                raise
    if damaged:
        raise ValueError("Review damaged packets: " + ", ".join(damaged))
    return acknowledged


def check_sources(snapshot):
    sources = snapshot.get("sources")
    if not isinstance(sources, dict) or set(sources) != set(WALLET_CATEGORIES):
        missing = sorted(set(WALLET_CATEGORIES) - set(sources or ()))
        raise ValueError("NAS price categories mismatch. Kept prior reference. Missing " +
                         (", ".join(missing) or "none (unexpected sources)") +
                         ". Upgrade with python .\\automation.py prices")


def reference(profile, snapshot, at):
    if not snapshot:
        return None
    config = read_json(profile / "league.json")
    stamp = datetime.fromisoformat(snapshot["checked_utc"])
    check_sources(snapshot)
    rates = snapshot["divine_per_unit"]
    if (stamp.tzinfo is None or any(snapshot[k] != config[k] for k in ("league", "start_utc", "end_utc"))
            or snapshot.get("producer") != "nas" or stamp > at or stamp.utcoffset().total_seconds() != 0
            or snapshot["league_day"] != league_clock(config, stamp)["league_day"]
            or rates.get("Divine Orb") != 1 or "Exalted Orb" not in rates
            or not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in rates.values())):
        raise ValueError("Invalid or mismatched NAS reference")
    path = profile / "snapshots" / (stamp.strftime("%Y%m%dT%H%M%S_%fZ") + ".json")
    # Do not generate historical inventory. The recorded balance is the one
    # available at sync time, valued with the latest scan and reference.
    wallet = profile / "my_currency.json"
    with wealth._writer(wallet):
        balances = read_json(wallet)
        if path.exists():
            if read_json(path) != snapshot:
                raise ValueError("Conflicting reference at same timestamp")
        else:
            wealth.check_quote_loss(profile, balances, rates, stamp)
            save(path, snapshot)
        if wealth.latest_reference(profile, at)[1] == snapshot["checked_utc"]:
            wealth.record(profile, balances, "Refresh", when=at)
    return snapshot["checked_utc"]


def history(db, results, config):
    index = read(results / "daily.json")
    if not index:
        return
    key = index["digest"]
    db.execute("CREATE TABLE IF NOT EXISTS nas_history (id INTEGER PRIMARY KEY, digest TEXT)")
    if db.execute("SELECT digest FROM nas_history WHERE id=1").fetchone() == (key,):
        return
    content = (results / "daily.json.gz").read_bytes()
    if digest(content) != key:
        raise ValueError("Daily feed changed in transit")
    feed = json.loads(gzip.decompress(content))
    if feed["league"] != config["league"] or index["league"] != config["league"]:
        raise ValueError("Wrong daily feed league")
    with db:
        for row in feed["daily"] or []:
            if not math.isfinite(row["rate"]) or row["rate"] <= 0:
                raise ValueError("Invalid history price")
            db.execute("""INSERT INTO daily VALUES (:item,:day,:quote,:rate,:volume_primary,:fetched_utc)
                          ON CONFLICT(item,day,quote) DO UPDATE SET rate=excluded.rate,
                          volume_primary=excluded.volume_primary,fetched_utc=excluded.fetched_utc
                          WHERE excluded.fetched_utc > daily.fetched_utc""", row)
        for row in feed["fetches"] or []:
            db.execute("""INSERT INTO fetches VALUES (:item,:url,:checked_utc,:row_count)
                          ON CONFLICT(item) DO UPDATE SET url=excluded.url,checked_utc=excluded.checked_utc,
                          row_count=excluded.row_count WHERE excluded.checked_utc > fetches.checked_utc""", row)
        db.execute("INSERT OR REPLACE INTO nas_history VALUES (1,?)", (key,))


def recovery_copy(remote, local):
    """Keep the latest dump and latest restore-tested dump on a second machine."""
    state = read(remote / "results" / "maintenance.json")
    if not state.get("verified_dump") or state.get("phase") == "working":
        return "Awaiting completed recovery cycle"
    folder = local / "recovery"
    folder.mkdir(exist_ok=True)
    previous = read(folder / "index.json")
    current = {}
    for key in ("verified_dump", "backup"):
        name = state[key]
        if not re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}\.dump", name):
            raise ValueError("Unexpected automatic backup filename")
        if name in current:
            continue
        src = remote / "backups" / name
        meta = read_json(src.with_suffix(".json"))
        dst = folder / name
        if previous.get("dumps", {}).get(name) != meta or not dst.exists():
            tmp = dst.with_suffix(".partial")
            try:
                with src.open("rb") as inp, tmp.open("wb") as out:
                    shutil.copyfileobj(inp, out, length=1024**2)
                    out.flush()
                    os.fsync(out.fileno())
                with tmp.open("rb") as inp:
                    if hashlib.file_digest(inp, "sha256").hexdigest() != meta["digest"]:
                        raise ValueError("Desktop backup checksum mismatch")
                os.replace(tmp, dst)
            finally:
                tmp.unlink(missing_ok=True)
        current[name] = meta
    index = dict(dumps=current, verified_dump=state["verified_dump"], latest=state["backup"])
    if previous != index:
        save(folder / "index.json", index)
        for name in previous.get("dumps", {}):
            if name not in current and re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}\.dump", name):
                (folder / name).unlink(missing_ok=True)
    return state["backup"]


def benchmarks(db, profile, shared, config, at, status):
    start = datetime.fromisoformat(config["start_utc"])
    end = min(at, datetime.fromisoformat(config["end_utc"])) if config.get("end_utc") else at
    log = profile / "live" / "robust_rates_log.csv"
    if log.is_file():
        price_history.import_log(db, log, start, end)
    book = shared / "market_data.csv"
    try:
        stat = book.stat()
        verify_league(profile, shared)
    except OSError:
        status["book"] = "Laptop offline, will retry"
        return
    signature = f"{stat.st_mtime_ns}/{stat.st_size}"
    # Desktop verification can finish after the last CSV append. Check again
    # on that transition without changing the raw book signature for tracking.
    reports = (profile / "live" / "plans").glob("desk-*.coverage.json")
    verified = max((p.stat().st_mtime_ns for p in reports), default=0)
    revision = f"{signature}/{verified}"
    db.execute("CREATE TABLE IF NOT EXISTS nas_books (id INTEGER PRIMARY KEY, signature TEXT)")
    if db.execute("SELECT signature FROM nas_books WHERE id=1").fetchone() != (revision,):
        price_history.import_scans(db, book, start, end, league=config["league"], profile=profile)
        with db:
            db.execute("INSERT OR REPLACE INTO nas_books VALUES (1,?)", (revision,))
    status["book"] = signature


def sync(profile=PROFILE, local=LOCAL, remote=None, shared=None, reconcile=False):
    local.mkdir(parents=True, exist_ok=True)
    shared = shared or get_settings().league_share
    remote = remote or get_settings().archive_share / "automation"
    config = read_json(profile / "league.json")
    errors = {}
    status = dict(started=now().isoformat(), league=config["league"], errors=errors)
    def attempt(name, action):
        try:
            with progress.stage(name):
                return action()
        except Exception as error:
            errors[name] = f"{type(error).__name__}: {error}"
    with wealth._writer(local / "sync"), closing(sqlite3.connect(local / "queue.sqlite3")) as db:
        progress = Progress(local, status)
        progress.checkpoint("initialize")
        initialize(db)
        with closing(sqlite3.connect(profile / "history.sqlite3", timeout=10)) as cache:
            price_history.initialize(cache, config["league"])
            attempt("benchmarks", lambda: benchmarks(cache, profile, shared, config, now(), status))
            def connected_to_league():
                remote_config = read_json(remote / "active.json")
                if remote_config["profile"] != config:
                    raise ValueError("NAS deployment is for a different league")
                return True

            results = remote / "results"
            def pull():
                snapshot = read(results / "latest.json")
                if not snapshot:
                    return
                if db.execute("SELECT value FROM bookmarks WHERE key='reference'").fetchone() != (snapshot["checked_utc"],):
                    stamp = reference(profile, snapshot, now())
                    with db:
                        db.execute("INSERT OR REPLACE INTO bookmarks VALUES ('reference',?)", (stamp,))
                else:
                    check_sources(snapshot)  # A bookmark from before a catalog upgrade.
                status["reference"] = snapshot.get("checked_utc")
            connected = attempt("connection", connected_to_league)
            if connected:
                attempt("reference", pull)
                attempt("daily", lambda: history(cache, results, config))
        rows = archive_export.combined(profile, shared, local.parent / "observations.csv", progress=progress)
        status["new"] = attempt("capture", lambda: enqueue(db, rows, reconcile))
        revisions = status["reviews"] = {}
        revisions["new"] = attempt("reviews", lambda: review_archive.capture(
            db, profile, config["league"], status, reconcile))
        if connected:
            status["acknowledged"] = attempt("delivery", lambda: deliver(db, remote))
            status["recovery"] = attempt("recovery", lambda: recovery_copy(remote, local))
            if status["recovery"]:
                revisions["backup"] = attempt("review_backup", lambda: review_archive.verify_backup(
                    db, local / "recovery", config["league"]))
        attempt("review_audit", lambda: review_audit.refresh(db, local / "audit.md"))
        if connected:
            def character_backup():
                import character_archive
                return character_archive.backup(profile, remote, local, reconcile=reconcile)
            status["character"] = attempt("character", character_backup)
        revisions["total"], revisions["pending"] = db.execute(
            """SELECT count(*), count(p.digest) FROM review_revisions r
               LEFT JOIN pending p ON p.digest=r.packet WHERE r.league=?""", (config["league"],)).fetchone()
        revisions["staged"] = bool(connected and revisions["pending"] and "delivery" not in errors and
            attempt("review_schema", lambda: read(results / "review-schema.json").get("version") != 1))
        status["pending"], status["oldest"] = db.execute(
            """SELECT coalesce(sum(rows),0), min(CASE WHEN NOT ? OR r.packet IS NULL THEN p.created END)
               FROM pending p LEFT JOIN review_revisions r ON r.packet=p.digest""",
            (revisions["staged"],)).fetchone()
        # Finish independent delivery, review and character work before the
        # potentially slow WAL copy. Preserve the last completed status until exit.
        if connected:
            def execution_backup():
                import execution_archive
                attempt("execution_books", lambda: execution_archive.cache_books(
                    profile, shared, status.get("book")))
                progress.checkpoint("execution_preflight")
                return execution_archive.backup(profile, remote, local, progress=progress)
            status["execution"] = attempt("execution", execution_backup)
        status["finished"] = now().isoformat()
        save(local / "status.json", status)
        progress.checkpoint("finished")
    return status
