"""Private order evidence. One writer, independent read-only consumers."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib

import numpy as np

try:
    import zstandard as zstd
except ImportError:
    zstd = None


def capture_folder(profile):
    """One league-local spool, outside the checkout. Never open a live folder for a fixture."""
    from ascan_settings import PROFILE

    profile = Path(profile).resolve()
    if profile != PROFILE.resolve():
        return profile / "live" / "exchange-capture"
    return Path(profile.anchor) / "Mercantile-private" / profile.name / "exchange"


def spool_path(profile):
    return capture_folder(profile) / "observations.sqlite3"


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def readonly(path):
    db = sqlite3.connect(
        Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
    )
    db.row_factory = sqlite3.Row
    return db


def read_events(path, after=0, limit=256):
    """Committed events in sequence order. Persist the cursor only after import.

    Never advance past a pending frame. A first sequence above after+1 means
    earlier evidence expired. Consumers own their cursors, scopes and retries.
    """
    if not 1 <= limit <= 1024 or after < 0:
        raise ValueError("Invalid event range")
    with closing(readonly(path)) as db:
        rows = db.execute(
            "SELECT seq,session,at,kind,body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
            (after, limit),
        )
        out = []
        for seq, session, at, kind, body in rows:
            if body is None:
                break
            out.append(
                dict(
                    seq=seq, session=session, at=at, kind=kind, packet=json.loads(body)
                )
            )
        return out


def image_omissions(path, seq):
    """At-write exceptions only. None means the source event is no longer present."""
    with closing(readonly(path)) as db:
        row = db.execute("SELECT meta FROM events WHERE seq=?", (seq,)).fetchone()
        if row is None:
            return None
        return json.loads(row[0] or "{}").get("retention", {})


def pixels(db, digest, *, anchor=False):
    row = db.execute(
        "SELECT codec,shape,data,base FROM images WHERE digest=?", (digest,)
    ).fetchone()
    if not row:
        return None
    codec, shape, data, base = row
    h, w, channels = json.loads(shape)
    if channels != 3 or not (0 < h <= 1020 and 0 < w <= 1012):
        raise ValueError("Invalid crop geometry")
    size = h * w * channels
    if codec == "zstd" and zstd is not None:
        raw = zstd.ZstdDecompressor().decompress(data, max_output_size=size)
    elif codec == "zlib":
        raw = zlib.decompressobj().decompress(data, size + 1)
    else:
        raise ValueError("Unavailable crop codec")
    if len(raw) != size:
        raise ValueError("Wrong crop size")
    view = np.frombuffer(raw, np.uint8).reshape(h, w, channels)
    if base:
        if anchor:
            raise ValueError("Unexpected delta chain")
        ref = pixels(db, base, anchor=True)
        if ref is None or ref.shape != view.shape:
            raise ValueError("Missing reference")
        view = np.add(view, ref, dtype=np.uint8)
    if sha256(view).hexdigest() != digest:
        raise ValueError("Corrupt crop")
    return view


def read_pixels(path, digest):
    """Return a verified native BGR panel or card, or None after expiry."""
    with closing(readonly(path)) as db:
        db.execute("BEGIN")
        return pixels(db, digest)


class ImageUnavailable(Exception):
    """An optional image failed before commit. Database faults are never optional."""


def metadata(sample, calibration):
    return dict(
        at=sample["at"],
        layout=sample["layout"],
        xywh=sample["xywh"],
        digest=sample["digest"],
        gap=sample["gap"],
        calibration=calibration,
    )


def tile(sample, card):
    x, y, w, h = card["xywh"]
    x -= sample["xywh"][0]
    y -= sample["xywh"][1]
    return sample["pixels"][y : y + h, x : x + w].copy()


def recognize(reader, session, sample):
    packet = reader.read(sample, session=session)
    packet["calibration"] = reader.calibration
    return packet, encode(packet)


def failure(meta, exc):
    return encode(
        dict(
            start=meta["at"],
            stop=meta["at"],
            reason="recognition_failed",
            error=type(exc).__name__,
            source=meta,
        )
    )


class Store:
    """Lossless write-ahead panel spool plus longer-lived changed-card proofs."""

    def __init__(self, path, *, panels=512 << 20, cards=128 << 20, events=60000):
        self.pressure = None
        self.db = sqlite3.connect(path, timeout=1)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
              at TEXT NOT NULL, kind TEXT NOT NULL, meta TEXT, body TEXT);
            CREATE INDEX IF NOT EXISTS pending ON events(seq) WHERE body IS NULL;
            CREATE TABLE IF NOT EXISTS images(
              digest TEXT PRIMARY KEY, kind TEXT NOT NULL, last_seq INTEGER NOT NULL,
              codec TEXT NOT NULL, shape TEXT NOT NULL, data BLOB NOT NULL, base TEXT);
            CREATE INDEX IF NOT EXISTS age ON images(kind,last_seq);
            CREATE INDEX IF NOT EXISTS bases ON images(base);
        """
        )
        self.limits = {"panel": panels, "card": cards}
        self.maximum = events
        self.used = dict(panel=0, card=0)
        self.used.update(
            self.db.execute("SELECT kind,sum(length(data)) FROM images GROUP BY kind")
        )
        self.expired = dict(panel=0, card=0)
        self.written = 0
        self.compressor = zstd.ZstdCompressor(level=1, threads=0) if zstd else None
        self.previous = {}
        self.anchor = None
        self.preview = None
        self.large_delta = False

    def close(self):
        self.db.close()

    def _stage(self, name):
        if self.pressure is not None:
            self.pressure.mark(name)

    def _image(self, seq, kind, digest, image):
        self._stage(kind + "_lookup")
        if self.db.execute(
            "UPDATE images SET last_seq=? WHERE digest=?", (seq, digest)
        ).rowcount:
            return
        self._stage(kind + "_hash_delta")
        if sha256(image).hexdigest() != digest:
            raise ValueError("Pixel digest mismatch")
        base = None
        view = image
        if kind == "panel":
            preview = image[::8, ::8]
            if (
                self.anchor
                and self.large_delta
                and seq - self.anchor[2] >= 4
                and self.preview is not None
                and self.preview.shape == preview.shape
                and np.mean(preview != self.preview) < 0.02
            ):
                # A transition has settled. Stop differencing every subsequent
                # frame against an obsolete overlay or animated transition.
                self.anchor = None
            self.preview = preview.copy()
        if kind == "panel" and self.anchor:
            key, ref, first = self.anchor
            if (
                seq - first < 120
                and ref.shape == image.shape
                and self.db.execute(
                    "SELECT 1 FROM images WHERE digest=?", (key,)
                ).fetchone()
            ):
                # One lossless delta only. A cold start needs no in-memory reference.
                base, view = key, np.subtract(image, ref, dtype=np.uint8)
        self._stage(kind + "_compress")
        if self.compressor:
            codec, data = "zstd", self.compressor.compress(view)
        else:
            codec, data = "zlib", zlib.compress(view, 1)
        if base and len(data) > self.limits[kind] // 2:
            base = None
            data = (
                self.compressor.compress(image)
                if self.compressor
                else zlib.compress(image, 1)
            )
        if len(data) > self.limits[kind]:
            raise ValueError("Crop exceeds retention budget")
        self._stage(kind + "_insert")
        self.db.execute(
            "INSERT INTO images VALUES(?,?,?,?,?,?,?)",
            (digest, kind, seq, codec, encode(image.shape), data, base),
        )
        if kind == "panel" and not base:
            self.anchor = (
                (digest, image, seq) if len(data) <= self.limits[kind] // 2 else None
            )
        if kind == "panel":
            self.large_delta = base is not None and len(data) > 200_000
        self.used[kind] += len(data)
        self.written += len(data)
        if self.pressure is not None:
            self.pressure.written += len(data)
        if self.used[kind] > self.limits[kind]:
            self._stage(kind + "_evict")
        while self.used[kind] > self.limits[kind]:
            key, size = self.db.execute(
                """SELECT digest,length(data) FROM images i WHERE kind=? AND NOT EXISTS
                   (SELECT 1 FROM images d WHERE d.base=i.digest) ORDER BY last_seq LIMIT 1""",
                (kind,),
            ).fetchone()
            self.db.execute("DELETE FROM images WHERE digest=?", (key,))
            self.used[kind] -= size
            self.expired[kind] += 1
            if self.pressure is not None:
                self.pressure.evictions += 1
                self.pressure.reclaimed += size

    def _event(self, session, at, kind, meta, body):
        seq = self.db.execute(
            "INSERT INTO events(session,at,kind,meta,body) VALUES(?,?,?,?,?)",
            (session, at, kind, meta, body),
        ).lastrowid
        if seq > self.maximum:
            self.db.execute(
                "DELETE FROM events WHERE seq<=? AND body IS NOT NULL",
                (seq - self.maximum,),
            )
        return seq

    def gap(self, session, start, stop, reason, **details):
        self.previous.clear()
        with self.db:
            return self._event(
                session,
                stop,
                "gap",
                None,
                encode(dict(start=start, stop=stop, reason=reason, **details)),
            )

    @contextmanager
    def _transaction(self):
        # SQLite rolls back rows, but not the delta anchor or retention counters.
        used, expired, written = self.used.copy(), self.expired.copy(), self.written
        try:
            with self.db:
                yield
        except Exception:
            self.anchor = self.preview = None
            self.large_delta = False
            self.used, self.expired, self.written = used, expired, written
            raise

    def _retain(self, *args):
        try:
            self._image(*args)
        except sqlite3.Error:
            raise
        except Exception as exc:
            raise ImageUnavailable(type(exc).__name__) from exc

    def save(self, session, sample, calibration):
        meta = metadata(sample, calibration)
        if sample.get("gap"):
            self.anchor = None
        self._stage("panel_event")
        with self._transaction():
            seq = self._event(session, sample["at"], "panel", encode(meta), None)
            self._retain(seq, "panel", sample["digest"], sample["pixels"])
            self._stage("panel_commit")
        return seq

    def decode(self, seq, reader, sample=None):
        session, raw = self.db.execute(
            "SELECT session,meta FROM events WHERE seq=? AND body IS NULL", (seq,)
        ).fetchone()
        meta = json.loads(raw)
        try:
            if reader.calibration != meta["calibration"]:
                raise ValueError("Calibration changed")
            if sample is None:
                sample = dict(meta, pixels=pixels(self.db, meta["digest"]))
            packet, body = recognize(reader, session, sample)
        except Exception as exc:
            packet, body = None, failure(meta, exc)
        self.publish(seq, session, sample or meta, meta, packet, body)
        return packet

    def publish(
        self, seq, session, sample, meta, packet, body, tiles=None, omitted=None
    ):
        """Finish the recoverable head or atomically insert an already decoded body."""
        try:
            return self._publish(
                seq, session, sample, meta, packet, body, tiles, omitted
            )
        except ImageUnavailable:
            # The first transaction rolled back, including all its attachments.
            return self._publish(
                seq, session, sample, meta, packet, body, {}, omitted, skip_cards=True
            )

    def _publish(
        self, seq, session, sample, meta, packet, body, tiles, omitted, skip_cards=False
    ):
        retention = {"panel": omitted} if omitted else {}
        if seq is None and not omitted:
            raise ValueError("Missing panel checkpoint")
        kind = "panel" if packet is not None else "gap"
        # Keep native changed tiles beyond the short whole-panel retention.
        # This comparison is only a storage optimization, never order identity.
        current = {}
        with self._transaction():
            insert = seq is None
            if insert:
                seq = self._event(session, meta["at"], kind, encode(meta), body)
            for card in packet["cards"] if packet is not None else ():
                key = (session, packet["layout"], card["slot"])
                current[key] = tuple(
                    card[k]
                    for k in (
                        "label",
                        "give",
                        "take",
                        "requested",
                        "offered",
                        "buy_badge",
                        "sell_badge",
                        "completed_ratio_text",
                        "occluded",
                    )
                )
                if not meta.get("gap") and self.previous.get(key) == current[key]:
                    continue
                digest = card["card_digest"]
                crop = None
                if not skip_cards:
                    crop = (
                        tile(sample, card) if "pixels" in sample else tiles.get(digest)
                    )
                if crop is None:
                    if self.db.execute(
                        "UPDATE images SET last_seq=? WHERE digest=? AND kind='card'",
                        (seq, digest),
                    ).rowcount:
                        continue
                    retention.setdefault("missing_cards", []).append(digest)
                    current.pop(key)  # retry even if the next signatures agree
                else:
                    self._retain(seq, "card", digest, crop)
            self._stage("packet_write" if packet is not None else "gap_write")
            if insert:
                self.db.execute(
                    "UPDATE events SET meta=? WHERE seq=?",
                    (encode(dict(meta, retention=retention)), seq),
                )
            else:
                saved = dict(meta, retention=retention) if retention else meta
                changed = self.db.execute(
                    "UPDATE events SET meta=?,kind=?,body=? WHERE seq=? AND body IS NULL",
                    (encode(saved), kind, body, seq),
                )
                if changed.rowcount != 1:
                    raise RuntimeError("Missing pending checkpoint")
            self._stage("packet_commit")
        self.previous = current
        return seq, retention

    def recover(self, reader):
        # One worker commits at most one undecoded panel before recognition.
        rows = self.db.execute(
            "SELECT seq FROM events WHERE body IS NULL ORDER BY seq"
        ).fetchall()
        failed = 0
        for (seq,) in rows:
            if self.decode(seq, reader) is None:
                failed += 1
        return len(rows), failed
