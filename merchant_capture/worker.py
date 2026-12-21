"""Optional, resumable recovery for the existing Auto recording worker."""
from pathlib import Path
import shutil
import time

import numpy as np

from .balances import Reader
from .events import digest
from .store import Archive, pack
from .video import keyframes, decode_keys, window
from .vision import locate, notice_strip, gray


def blocks(lo, hi, duration):
    # Align overlapping hints to identical jobs.
    return range(max(0, int(lo // 4)), int((min(hi, duration) - 0.001) // 4) + 1)


def plan(media, timeline, points):
    """Use existing visits plus visual triggers. No re-reading quiet intervals."""
    jobs = set()
    duration = media["duration"]
    for state in timeline:
        if state.get("panel") != "merchant":
            continue
        a, b = state["start"] - media["start"], state["stop"] - media["start"]
        if a < duration and b >= 0:
            jobs.update(("balance", i) for i in blocks(a - 0.65, b + 0.65, duration))
    for t, merchant, notice in points:
        if merchant:
            jobs.update(("balance", i) for i in blocks(t - 4.25, t + 4.25, duration))
        if notice:
            jobs.update(("notice", i) for i in blocks(t - 4.25, t + 4.25, duration))
    return sorted(jobs)


class Recovery:
    """One bounded job per idle tick. Explicitly separate from passive live reads."""

    def __init__(self, root, tess="tesseract", ffmpeg="ffmpeg"):
        self.root = Path(root)
        self.refs = dict(np.load(self.root / "refs.npz", allow_pickle=False))
        self.reader = Reader(self.refs)
        self.archive = Archive(self.root / "recovery.sqlite3", budget=128 * 1024**2)
        self.tess, self.ffmpeg = tess, ffmpeg
        self.stable, self.cache, self.skip = {}, {}, {}
        self.archive.db.execute(
            """CREATE TABLE IF NOT EXISTS scout(
            stream TEXT,t REAL,merchant INTEGER,notice INTEGER,PRIMARY KEY(stream,t))"""
        )
        self.archive.db.execute(
            "CREATE TABLE IF NOT EXISTS media_clock(stream TEXT PRIMARY KEY, meta TEXT)"
        )

    def close(self):
        self.archive.close()

    def indexed(self, stream, rows):
        """Import prior pre-OCR index rows (seconds, merchant present, notice present)."""
        with self.archive.db as db:
            db.executemany(
                "INSERT OR IGNORE INTO scout VALUES(?,?,?,?)",
                ((stream, float(t), int(m), int(n)) for t, m, n in rows),
            )

    def step(self, media, timeline, now=None):
        now = time.time() if now is None else now
        if shutil.disk_usage(self.root).free < 2 * 1024**3:
            return False
        if self.archive.recognize(self.reader, self.tess):
            return True
        for m in sorted(media.values(), key=lambda m: m["start"], reverse=True):
            name = m["stem"]
            if (
                not m.get("end")
                or now - m["end"] < 120
                or not m.get("duration")
                or self.skip.get(name, 0) > now
            ):
                continue
            p = Path(m["path"]).with_suffix(".mp4")
            try:
                stat = p.stat()
                signature = (stat.st_size, stat.st_mtime_ns, m["start"], m["duration"])
                if now - stat.st_mtime < 120 or self.stable.get(name) != signature:
                    self.stable[name] = signature
                    continue
                stream = "recovery/" + digest(name, signature)
                with self.archive.db as db:
                    db.execute(
                        "INSERT OR IGNORE INTO media_clock VALUES(?,?)",
                        (
                            stream,
                            pack(
                                {
                                    k: m.get(k)
                                    for k in (
                                        "stem",
                                        "start",
                                        "end",
                                        "duration",
                                        "drift",
                                        "pauses",
                                    )
                                }
                            ),
                        ),
                    )
                if m.get("pauses") or m.get("drift") is None or abs(m["drift"]) > 4:
                    with self.archive.db:
                        self.archive.add(
                            stream,
                            m["start"],
                            "gap",
                            through=m["end"],
                            reason="pause or uncertain recording clock",
                            media=name,
                        )
                    self.skip[name] = now + 3600
                    continue
                if stream not in self.cache:
                    self.cache = {stream: keyframes(p)}
                if self.advance(stream, p, m, timeline, *self.cache[stream]):
                    return True
                self.skip[name] = now + 600
            except Exception as error:
                with self.archive.db as db:
                    db.execute(
                        "INSERT INTO errors VALUES(?,?,?)",
                        (digest(name), type(error).__name__, now),
                    )
                self.skip[name] = now + 120
        return False

    def advance(self, stream, path, m, timeline, keys, header):
        db = self.archive.db
        start, duration = m["start"], m["duration"]
        if not keys or abs(keys[-1][0] - duration) > 5.5:
            raise ValueError("remux duration differs")
        points = db.execute(
            "SELECT t,merchant,notice FROM scout WHERE stream=?", (stream,)
        ).fetchall()
        seen = {round(r[0], 3) for r in points}
        missing = [r for r in keys if round(r[0], 3) not in seen][:12]
        if missing:
            frames = decode_keys(path, header, missing, self.ffmpeg)
            found = []
            for (off, _, _), im in zip(missing, frames):
                score, groups = locate(im, self.refs)
                found.append((off, score > 0.89, bool(groups)))
            self.indexed(stream, found)
            return True
        have = {
            r[0]
            for r in db.execute("SELECT id FROM job WHERE id LIKE ?", (stream + "/%",))
        }
        for channel, block in plan(m, timeline, points):
            task = stream + f"/{channel}/{block}"
            if task in have:
                continue
            lo, hi = block * 4, min(block * 4 + 4, duration)
            if hi - lo < 0.125:
                continue
            balance = channel == "balance"
            fps = 6 if balance else 2
            frames = list(
                window(path, lo, hi, earnings=balance, fps=fps, ffmpeg=self.ffmpeg)
            )
            if not frames:
                raise ValueError("empty recovery job")
            with db:
                for off, im in frames:
                    meta = dict(
                        media=m["stem"], pts=off, drift=m["drift"], period=1 / fps
                    )
                    if balance:
                        g = gray(im)
                        controls = self.reader.controls(g)
                        if (
                            controls["shop"] > 0.89
                            and controls["page"] > 0.91
                            and controls["earnings"] > 0.72
                        ):
                            self.archive.add(stream, start + off, "balance", g, **meta)
                        else:
                            self.archive.add(
                                stream, start + off, "panel", controls=controls, **meta
                            )
                    else:
                        _, groups = locate(im, self.refs, cropped=True)
                        if not groups:
                            self.archive.add(stream, start + off, "notice", **meta)
                        elif len(groups) > 1:
                            self.archive.add(
                                stream,
                                start + off,
                                "gap",
                                reason="multiple columns",
                                **meta,
                            )
                        else:
                            side, ys = groups[0]
                            roi = notice_strip(im, side, ys, cropped=True)
                            self.archive.add(
                                stream,
                                start + off,
                                "notice",
                                roi,
                                side=side,
                                ys=ys,
                                **meta,
                            )
                db.execute("INSERT INTO job VALUES(?)", (task,))
            return True
        return False
