"""Scheduled desktop sync only. SQLite stays local. The share receives immutable files."""
from contextlib import closing, nullcontext
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from archive_progress import CopyProgress
from archive_wire import atomic, now, read, save
from execution_shadow import folder


def cache_books(profile, shared, signature):
    """Use the league-checked signature already established by the desktop price bridge."""
    root = folder(profile)
    if not (root / "journal.sqlite3").is_file() or not signature or "/" not in signature:
        return
    path = shared / "market_data.csv"
    previous = root / "book-source.json"
    if read(previous).get("signature") == signature and (root / "books.csv").is_file():
        return

    def current():
        stat = path.stat()
        return f"{stat.st_mtime_ns}/{stat.st_size}"

    if current() != signature:
        return
    data = path.read_bytes()
    if current() != signature or not data.endswith((b"\n", b"\r")):
        return
    atomic(root / "books.csv", data)
    save(previous, dict(signature=signature))


def _open(path, immutable=False):
    uri = path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    return closing(sqlite3.connect(uri, uri=True, timeout=0.25))


def _signature(db):
    if db.execute("PRAGMA application_id").fetchone()[0] != 0x45455831:
        raise ValueError("Expected the execution journal")
    return [
        db.execute(f"SELECT coalesce(max(rowid),0) FROM {table}").fetchone()[0]
        for table in ("attempts", "readings", "links", "changes", "decisions", "claims")
    ]


def _hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def restore_check(archive, output, expected):
    """Rehydrate to a *new* local path. Never open the live destination for writing."""
    with gzip.open(archive, "rb") as source, output.open("xb") as out:
        shutil.copyfileobj(source, out, 1024 * 1024)
    if _hash(output) != expected:
        raise ValueError("Execution backup digest mismatch")
    with _open(output, True) as check:
        if (
            check.execute("PRAGMA quick_check").fetchall() != [("ok",)]
            or check.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("Execution restore check failed")
        return _signature(check)


COPY_SECONDS = 30
MAX_WAL_GROWTH = 16 << 20


def _stopped(db):
    row = db.execute("SELECT stopped FROM runs ORDER BY started DESC LIMIT 1").fetchone()
    return row[0] if row else None


def _wal_size(journal):
    try:
        return journal.with_name(journal.name + "-wal").stat().st_size
    except FileNotFoundError:
        return 0


def _snapshot(journal, snap, progress):
    """Pin only the WAL journal for the local copy. Observe physical growth, never checkpoint."""
    with closing(sqlite3.connect(snap)) as dst:
        with _open(journal) as source:
            mode = source.execute("PRAGMA journal_mode").fetchone()[0]
            pinned = mode == "wal"
            monitor = CopyProgress("execution_snapshot", progress)
            stats = monitor.stats
            stats.update(mode=mode, pinned=pinned)
            started = time.monotonic()
            if pinned:
                before = _wal_size(journal)
                stats["wal_start_bytes"] = before
                source.execute("BEGIN")
                # Establish the WAL end mark before the first stepped read.
                source.execute("SELECT count(*) FROM sqlite_schema").fetchone()

            def step(code, remaining, total):
                monitor(code, remaining, total)
                late = time.monotonic() - started >= COPY_SECONDS
                if code == sqlite3.SQLITE_DONE:
                    # SQLite already completed. Release now and require full verification.
                    stats["late_done"] = late
                    return
                if code & 255 not in (sqlite3.SQLITE_OK, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return  # Let SQLite surface its own error, even after a long I/O.
                if late:
                    stats["limit"] = "time"
                    raise TimeoutError(
                        f"Journal copy deadline ({remaining}/{total} pages left, "
                        f"busy={stats['busy']}, locked={stats['locked']}, "
                        f"regressions={stats['regressions']})"
                    )
                if pinned and stats["steps"] % 8 == 1:
                    growth = max(0, _wal_size(journal) - before)
                    stats["wal_growth_bytes"] = max(stats.get("wal_growth_bytes", 0), growth)
                    if growth >= MAX_WAL_GROWTH:
                        stats["limit"] = "wal_growth"
                        raise TimeoutError("Journal copy deferred for WAL growth")

            try:
                source.backup(dst, pages=128, progress=step, sleep=0.05)
            finally:
                if pinned:
                    source.rollback()
                stats["read_ms"] = round(1000 * (time.monotonic() - started), 1)
        # Even a concurrent close must be described by the actual copied revision.
        return _signature(dst), _stopped(dst)


def backup(profile, remote, local, *, at=None, progress=None):
    """Run under the archive bridge lock after league verification. No raw WAL copies."""
    at = at or now()
    journal = folder(profile) / "journal.sqlite3"
    if not journal.is_file():
        return {"state": "not started"}
    local.mkdir(parents=True, exist_ok=True)
    ledger = local / "execution-backup.json"
    previous = read(ledger)
    target = remote / "execution" / profile.name
    with _open(journal) as source:
        signature = _signature(source)
        if not signature[0]:
            return {"state": "no actionable alerts"}
        stopped = _stopped(source)
    name = previous.get("file")
    if name and Path(name).name == name and previous.get("folder") == str(target):
        old = target / name
        if old.is_file() and old.stat().st_size == previous["bytes"]:
            if progress:
                progress.status["previous_execution_checked"] = previous.get("checked")
            if previous["signature"] == signature and (
                not stopped or previous.get("closed") == stopped
            ):
                return dict(previous, state="unchanged")
            if not stopped and 0 <= at.timestamp() - previous["epoch"] < 6 * 3600:
                return dict(previous, state="next interval or close")

    stage = progress.stage if progress else lambda name: nullcontext()
    with TemporaryDirectory(prefix="journal-", dir=local) as temp:
        temp = Path(temp)
        snap = temp / "snapshot.sqlite3"
        with stage("execution_snapshot"):
            signature, stopped = _snapshot(journal, snap, progress)
            if progress:
                progress.copies["execution_snapshot"]["bytes"] = snap.stat().st_size
        with stage("execution_hash"):
            digest = _hash(snap)
        name = f"{at.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex}-{digest}.sqlite3.gz"
        partial = target / (name + ".partial")
        ready = target / name
        with stage("execution_upload"):
            target.mkdir(parents=True, exist_ok=True)
            with partial.open("xb") as f:
                with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=3, mtime=0) as out, snap.open(
                    "rb"
                ) as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                f.flush()
                os.fsync(f.fileno())
        with stage("execution_verify"):
            restored = restore_check(partial, temp / "restored.sqlite3", digest)
            if restored != signature:
                raise ValueError("Execution snapshot mismatch")
            if ready.exists():
                raise FileExistsError(name)
            partial.rename(ready)
            result = dict(
                state="verified",
                signature=signature,
                epoch=at.timestamp(),
                checked=at.isoformat(),
                verified_at=now().isoformat(),
                file=name,
                folder=str(target),
                sha256=digest,
                bytes=ready.stat().st_size,
                closed=stopped,
            )
            save(ledger, result)
            return result
