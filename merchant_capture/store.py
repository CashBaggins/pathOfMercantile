"""Private single-producer streams. Only observations leave the capture layer."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import uuid
import zlib

import cv2 as cv
import numpy as np

from .events import derive, digest
from .vision import read_notice


def pack(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


class Archive:
    """Durable input before OCR. Pending work survives stop or recognition failure."""

    def __init__(self, path, budget=64 * 1024**2, *, timeout=3, worker=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=timeout)
        self.worker = worker
        if worker is None:
            try:
                self._install()
            except Exception:
                self.db.close()
                raise
        self.budget = budget
        self.reference = None
        self.decoded = None
        self.used = {}
        self.omitted = self.recognition_errors = 0

    def _install(self):
        db = self.db
        db.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS input(
                id TEXT PRIMARY KEY, stream TEXT, t REAL, meta TEXT, image BLOB);
            CREATE INDEX IF NOT EXISTS timeline ON input(stream,t);
            CREATE TABLE IF NOT EXISTS fact(id TEXT PRIMARY KEY, body TEXT);
            CREATE TABLE IF NOT EXISTS errors(id TEXT, reason TEXT, at_time REAL);
            CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS pending(seq INTEGER PRIMARY KEY,id TEXT UNIQUE NOT NULL);
            CREATE TRIGGER IF NOT EXISTS enqueue_input AFTER INSERT ON input
                BEGIN INSERT INTO pending(id) VALUES(new.id); END;
            CREATE TRIGGER IF NOT EXISTS recognized_input AFTER INSERT ON fact
                BEGIN DELETE FROM pending WHERE id=new.id; END;
            CREATE TABLE IF NOT EXISTS capture_schema(version INTEGER PRIMARY KEY);
        """
        )
        # Upgrade an earlier interrupted archive once. Idle work then depends
        # on queue size rather than every observation since league start.
        if not db.execute("SELECT 1 FROM capture_schema WHERE version=1").fetchone():
            with db:
                db.execute(
                    """INSERT OR IGNORE INTO pending(id) SELECT i.id FROM input i
                    LEFT JOIN fact f ON f.id=i.id WHERE f.id IS NULL ORDER BY i.rowid"""
                )
                db.execute("INSERT OR IGNORE INTO capture_schema VALUES (1)")

    def _insert(self, statement, values):
        # Live workers share a gate for the short transaction only. Keep
        # compressed data and decoded text intact through a busy rollback.
        if self.worker is None:
            return self.db.execute(statement, values)

        def insert():
            with self.db:
                self.db.execute(statement, values)

        self.worker(insert)

    def add(self, stream, t, kind, image=None, **meta):
        row = dict(stream=stream, t=t, kind=kind, version=1, **meta)
        key = digest(stream, t, kind, meta.get("side"), meta.get("role"))
        if image is not None:
            row["pixel_id"] = sha256(image.tobytes()).hexdigest()
        existing = self.db.execute(
            "SELECT meta FROM input WHERE id=?", (key,)
        ).fetchone()
        if existing:
            prior = json.loads(existing[0])
            if row.get("pixel_id") != prior.get("pixel_id") or any(
                prior.get(k) != v for k, v in meta.items()
            ):
                raise ValueError("raw capture collision")
            return key
        blob = b""
        anchor = False
        if image is not None:
            # Reference one full, immutable image per short visit. No delta chains.
            ref = self.reference
            if (
                meta.get("native")
                and ref
                and ref[0] == stream
                and 0 < t - ref[1] < 15
                and ref[3].shape == image.shape
            ):
                blob = zlib.compress(cv.bitwise_xor(image, ref[3]).tobytes(), 1)
                row["xor_against"] = ref[2]
            else:
                blob = cv.imencode(".png", image, [cv.IMWRITE_PNG_COMPRESSION, 1])[
                    1
                ].tobytes()
                anchor = meta.get("native")
            row["sha256"] = sha256(blob).hexdigest()
        if stream not in self.used:
            self.used[stream] = self.db.execute(
                "SELECT coalesce(sum(length(image)),0) FROM input WHERE stream=?",
                (stream,),
            ).fetchone()[0]
        omitted = self.used[stream] + len(blob) > self.budget
        if omitted:
            row.update(kind="gap", reason="pixel budget reached", omitted=kind)
            blob = b""
        self._insert(
            "INSERT INTO input VALUES(?,?,?,?,?)", (key, stream, t, pack(row), blob)
        )
        self.omitted += omitted
        if anchor and blob:
            self.reference = (stream, t, key, image.copy())
        self.used[stream] = self.used.get(stream, 0) + len(blob)
        return key

    def pixels(self, row, blob):
        if sha256(blob).hexdigest() != row["sha256"]:
            raise ValueError("pixel checksum")
        ref = row.get("xor_against")
        if not ref:
            mode = cv.IMREAD_COLOR if row.get("native") else cv.IMREAD_GRAYSCALE
            return cv.imdecode(np.frombuffer(blob, np.uint8), mode)
        if not self.decoded or self.decoded[0] != ref:
            data, original = self.db.execute(
                "SELECT meta,image FROM input WHERE id=?", (ref,)
            ).fetchone()
            base = json.loads(data)
            if base.get("xor_against") or base["stream"] != row["stream"]:
                raise ValueError("invalid pixel reference")
            self.decoded = (ref, self.pixels(base, original))
        pixels = self.decoded[1]
        delta = zlib.decompressobj().decompress(blob, pixels.size + 1)
        return cv.bitwise_xor(
            pixels, np.frombuffer(delta, np.uint8).reshape(pixels.shape)
        )

    def recognize(self, reader, tess, limit=1):
        pending = self.db.execute(
            """
          SELECT i.id,i.meta,i.image FROM pending p JOIN input i ON i.id=p.id
          ORDER BY p.seq LIMIT ?""",
            (limit,),
        ).fetchall()
        for key, meta, blob in pending:
            row = dict(id=key, **json.loads(meta))
            try:
                if blob:
                    pixels = self.pixels(row, blob)
                    if row["kind"] == "balance":
                        row.update(
                            reader.native(pixels)
                            if row.get("native")
                            else reader.read(pixels)
                        )
                        if row.get("bag_error"):
                            # Retain the independent page without hiding a worker fault.
                            self.recognition_errors += 1
                    else:
                        row["rows"] = read_notice(pixels, row["side"], row["ys"], tess)
                elif row["kind"] == "notice":
                    row["rows"] = []
            except sqlite3.Error:
                # A blocked dependency read is not a permanent optical gap.
                raise
            except Exception as exc:
                # No exception text containing private paths or OCR content.
                self.recognition_errors += 1
                row.update(
                    kind="gap", reason="recognition failed: " + type(exc).__name__
                )
            with self.db:
                self._insert(
                    "INSERT OR IGNORE INTO fact VALUES(?,?)", (key, pack(row))
                )
        return len(pending)

    def observations(self, stream):
        rows = self.db.execute(
            """
           SELECT i.id,i.t,i.meta,f.body FROM input i LEFT JOIN fact f ON f.id=i.id
           WHERE stream=? ORDER BY i.t,i.id""",
            (stream,),
        )
        for key, t, meta, body in rows:
            if body:
                yield json.loads(body)
            else:
                yield dict(
                    id=key, kind="gap", t=t, reason="recognition pending", stream=stream
                )

    def events(self, stream, scope, *, cadence=0.5):
        # Never pool historical and live sightings of the same occurrence.
        rows = list(self.observations(stream))
        for event in derive(scope, rows, cadence=cadence):
            event["evidence"].update(
                stream=stream, reader="merchant-v1", cadence=cadence
            )
            yield event

    def export(self, stream, scope, dest, *, cadence=0.5):
        """Immutable, atomic completed batch. No writes to a ledger or wallet."""
        dest = Path(dest)
        tmp = dest.with_name("." + uuid.uuid4().hex)
        try:
            with tmp.open("xb") as out:
                for r in self.events(stream, scope, cadence=cadence):
                    out.write((pack(r) + "\n").encode())
                out.flush()
                os.fsync(out.fileno())
            os.link(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def close(self):
        self.db.close()
