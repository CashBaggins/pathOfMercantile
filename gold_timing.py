"""Recorder-run diagnostics only. Fixed labels, no pixels, SQL text or frame log."""
from collections import Counter
from datetime import datetime
from threading import Lock
from time import perf_counter, time


class Timing:
    def __init__(self):
        self.lock = Lock()
        self.stages = {}
        self.counts = Counter()
        self.last_tick = self.last_mark = None

    def duration(self, name, seconds):
        # The lock covers only bounded arithmetic and copies. Formatting,
        # output and all application work take place outside it.
        with self.lock:
            row = self.stages.setdefault(name, [0, 0., 0., None])
            row[0] += 1
            row[1] += seconds
            if seconds > row[2]:
                row[2], row[3] = seconds, time()

    def count(self, name, n=1):
        with self.lock:
            self.counts[name] += n

    def tick(self):
        now = perf_counter()
        if self.last_tick is not None:
            self.duration("tick", now - self.last_tick)
            self.duration("wait", now - self.last_mark)
        self.last_tick = self.last_mark = now

    def mark(self, stage):
        now = perf_counter()
        self.duration(stage, now - self.last_mark)
        self.last_mark = now

    def inventory(self, rows):
        if not isinstance(rows, (list, tuple)):
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            lost = row.get("lost")
            if row.get("gap") == "overrun" and type(lost) is int and lost > 0:
                self.count("inventory_overruns")
                self.count("inventory_lost", lost)
            if row.get("gap") == "late or clock mismatch":
                self.count("inventory_late")
            if row.get("utc"):
                try:
                    stamp = datetime.fromisoformat(row["utc"])
                    if stamp.tzinfo is not None:
                        age = row["receipt"] - stamp.timestamp()
                        if 0 <= age < float("inf"):
                            self.duration("inventory_arrival", age)
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    pass  # An invalid clock never invalidates its own source evidence.

    def snapshot(self):
        with self.lock:
            data = [(key, *row) for key, row in self.stages.items()]
            counts = dict(self.counts)
        return dict(counts=counts, stages={
            key: dict(n=n, total_ms=round(total * 1000, 3),
                      max_ms=round(peak * 1000, 3), peak_at=at)
            for key, n, total, peak, at in data
        })

