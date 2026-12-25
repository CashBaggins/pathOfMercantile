"""Character history sidecar for the existing, league-checked desktop archive task.
Never put these files in the PostgreSQL import queue. One writer under sync's lock.
"""
from contextlib import closing
import gzip
import io
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from archive_wire import encode, digest, read, save
import character_history as history


LIMIT = 256
MAX_BYTES = 4 * 1024 * 1024
ZERO = "0" * 64


def _source(path):
    return closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
    )


def _chunk(db, after):
    return [
        [seq, key, json.loads(body)]
        for seq, key, body in db.execute(
            "SELECT seq,identity,body FROM journal WHERE seq>? ORDER BY seq LIMIT ?",
            (after, LIMIT),
        )
    ]


def _packet(folder, start):
    return folder / f"{start:016}.json.gz"


def _verify(path, stream, league, start, previous):
    with path.open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Oversize character packet")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
        payload = f.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Oversize expanded character packet")
    packet = json.loads(payload)
    data = packet["data"]
    if (
        packet["digest"] != digest(encode(data))
        or data["stream"] != stream
        or data["league"] != league
        or data["previous"] != previous
        or data["format"] != history.FORMAT
    ):
        raise ValueError("Character packet mismatch")
    rows = data["rows"]
    if not 1 <= len(rows) <= LIMIT or any(
        row[0] != n for n, row in enumerate(rows, start)
    ):
        raise ValueError("Character sequence gap")
    return data, packet["digest"]


def _publish(path, data):
    blob = encode(dict(data=data, digest=digest(encode(data))))
    if len(blob) > MAX_BYTES:
        raise ValueError("Oversize character packet")
    tmp = path.with_name(path.name + "." + uuid4().hex + ".partial")
    with tmp.open("xb") as f:
        f.write(gzip.compress(blob, mtime=0))
        f.flush()
        os.fsync(f.fileno())
    # A single writer under the bridge lock. Windows rename refuses replacement.
    if path.exists():
        raise FileExistsError(path)
    tmp.rename(path)


def backup(profile, remote, local, *, reconcile=False):
    """One bounded append per tick. Read source before touching SMB, never hold a DB lock on it."""
    file = history.journal(profile)
    if not file.is_file():
        return {"state": "not started"}
    ledger = local / "character-backup.json"
    league = profile.name
    with _source(file) as db:
        db.execute("BEGIN")
        stream = history.origin(db, league)
        status = read(ledger)
        if status and (status["stream"] != stream or status["league"] != league):
            raise ValueError(
                "Different character history. Check the saved archive before switching."
            )
        high = db.execute("SELECT coalesce(max(seq),0) FROM journal").fetchone()[0]
        if high < status.get("through", 0):
            raise ValueError("Local character history is behind the backup")
        # After cursor loss reuse verified existing ranges, including shorter historical batches.
        if not high:
            return {"state": "waiting for first source checkpoint"}
        after = 0 if reconcile else status.get("through", 0)
        chain = ZERO if not after else status["digest"]
        rows = _chunk(db, after)
        cursor = db.execute("SELECT body FROM cursor").fetchone()
        cursor = json.loads(cursor[0]) if cursor else None
    audit_required = status.get("audit_required", False)
    if reconcile and status:
        # A later healthy tip must not erase a failed prefix audit. Still allow
        # new verified deliveries while the older issue awaits reconciliation.
        status["audit_required"] = True
        save(ledger, status)
    folder = remote / "character" / league / stream
    folder.mkdir(parents=True, exist_ok=True)
    # Without a trusted cursor, never bridge a missing published range with new data.
    known_tail = status.get("through", 0)
    if not after:
        known_tail = max(
            [known_tail] + [int(p.name.split(".")[0]) for p in folder.glob("*.json.gz")]
        )
    if after:
        _, proof = _verify(
            _packet(folder, status["start"]),
            stream,
            league,
            status["start"],
            status["previous"],
        )
        if proof != chain:
            raise ValueError("Last character packet changed")
    # Ordinary scheduled runs handle at most one range. An explicit reconciliation
    # walks existing ranges without replacing them or moving a good cursor backwards.
    while rows:
        start = after + 1
        path = _packet(folder, start)
        candidate = dict(
            format=history.FORMAT,
            league=league,
            stream=stream,
            previous=chain,
            rows=rows,
            cursor=cursor if rows[-1][0] == high else None,
        )
        exists = path.exists()
        if not exists:
            if start <= known_tail:
                raise ValueError(
                    "Missing archived range. Preserve the local backlog for recovery."
                )
            _publish(path, candidate)
        prior, proof = _verify(path, stream, league, start, chain)
        if prior["rows"] != rows[: len(prior["rows"])] or (
            not exists and prior != candidate
        ):
            raise ValueError("Conflicting character history")
        after = prior["rows"][-1][0]
        if start <= status.get("through", 0) < after:
            raise ValueError("Previously verified boundary was lost")
        if after >= status.get("through", 0):
            if after == status.get("through", 0) and proof != status["digest"]:
                raise ValueError("Character chain changed")
            status = dict(
                stream=stream,
                league=league,
                start=start,
                through=after,
                previous=chain,
                digest=proof,
            )
            if not reconcile and audit_required:
                status["audit_required"] = True
            save(ledger, status)
        chain = proof
        if not reconcile or not exists or after >= high:
            break
        with _source(file) as db:
            rows = [row for row in _chunk(db, after) if row[0] <= high]
    if status.get("audit_required"):
        raise ValueError("Character prefix needs reconciliation. New packets retained.")
    return dict(
        status,
        state="verified" if after == high else "catching up",
        remaining=high - after,
    )


def restore(folder, destination, *, expected=None):
    """Recover a verified prefix into a NEW local file. Refuse gaps or silent truncation.
    Supply the desktop receipt to prove completeness beyond the NAS directory listing.
    """
    folder = Path(folder)
    dest = Path(destination)
    if dest.exists():
        raise FileExistsError(dest)
    stream = folder.name
    league = folder.parent.name
    if expected and (stream != expected["stream"] or league != expected["league"]):
        raise ValueError("Wrong recovery stream")
    tmp = dest.with_name(dest.name + "." + uuid4().hex + ".partial")
    after, chain = 0, ZERO
    # Keep failed recoveries isolated. Never expose an incomplete database at dest.
    with closing(sqlite3.connect(tmp)) as db:
        history.initialize(db, league, stream)
        history.origin(db, league)
        for path in sorted(folder.glob("*.json.gz")):
            if path != _packet(folder, after + 1):
                raise ValueError("Missing or unexpected character packet")
            chunk, chain = _verify(path, stream, league, after + 1, chain)
            with db:
                for seq, key, body in chunk["rows"]:
                    db.execute(
                        "INSERT INTO journal VALUES(?,?,?)", (seq, key, encode(body))
                    )
                after = seq
                if chunk["cursor"]:
                    db.execute(
                        "INSERT OR REPLACE INTO cursor VALUES(1,?)",
                        (encode(chunk["cursor"]),),
                    )
        if not after or (
            expected and (after != expected["through"] or chain != expected["digest"])
        ):
            raise ValueError("Character recovery did not match receipt")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Damaged character recovery")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA journal_mode=DELETE")
    if dest.exists():
        raise FileExistsError(dest)
    tmp.rename(dest)
    return dict(through=after, digest=chain, receipt_checked=bool(expected))
