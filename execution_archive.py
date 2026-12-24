"""Scheduled desktop sync only. SQLite stays local. The share receives immutable files."""
from contextlib import closing
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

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


def backup(profile, remote, local, *, at=None):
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
        run = source.execute("SELECT started,stopped FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        stopped = run[1] if run else None
        name = previous.get("file")
        if name and Path(name).name == name and previous.get("folder") == str(target):
            old = target / name
            if old.is_file() and old.stat().st_size == previous["bytes"]:
                if previous["signature"] == signature and (
                    not stopped or previous.get("closed") == stopped
                ):
                    return dict(previous, state="unchanged")
                if not stopped and 0 <= at.timestamp() - previous["epoch"] < 6 * 3600:
                    return dict(previous, state="next interval or close")
        with TemporaryDirectory(prefix="journal-", dir=local) as temp:
            temp = Path(temp)
            snap = temp / "snapshot.sqlite3"
            deadline = time.monotonic() + 30

            def progress(status, remaining, total):
                if time.monotonic() > deadline:
                    raise TimeoutError("Busy journal. Retry next archive cycle.")

            with closing(sqlite3.connect(snap)) as dst:
                source.backup(dst, pages=128, progress=progress, sleep=0.05)
                signature = _signature(dst)
            # The source connection holds no read transaction during compression or network I/O.
            digest = _hash(snap)
            name = f"{at.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex}-{digest}.sqlite3.gz"
            target.mkdir(parents=True, exist_ok=True)
            partial = target / (name + ".partial")
            ready = target / name
            with partial.open("xb") as f:
                with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=3, mtime=0) as out, snap.open(
                    "rb"
                ) as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                f.flush()
                os.fsync(f.fileno())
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
                file=name,
                folder=str(target),
                sha256=digest,
                bytes=ready.stat().st_size,
                closed=stopped,
            )
            save(ledger, result)
            return result
