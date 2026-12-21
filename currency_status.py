"""One small Windows session mapping for the two displays. No balances or prices on disk."""
import json
import mmap
import time
from datetime import datetime


class CurrencyFeed:
    """ascan publishes its existing valuation. The teleprompter never runs OCR or prices items."""
    SIZE = 4096

    def __init__(self, league, *, buffer=None):
        self.buffer = buffer if buffer is not None else mmap.mmap(
            -1, self.SIZE, tagname=rf"Local\ascan-currency-v2-{league}")
        self.previous = {}
        self.bag_at = None
        self.samples = []

    def publish(self, report, state, last_read, *, bag=None, sightings=None, tabs=None):
        mark = report.mark if report else {}
        now = time.monotonic()
        if bag is not None:
            self.bag_at = time.time()
        # Partial observations can only corroborate presence. No implicit
        # zeros. Each positive count needs three adjacent matching samples.
        self.samples = [(t,s) for t,s in self.samples[-2:] if 0 <= now-t <= 1.5]
        self.samples.append((now, sightings or {}))
        positive = {k:n for k,n in (sightings or {}).items() if len(self.samples)==3
                    and type(n) is int and n>0 and all(s.get(k)==n for _,s in self.samples)}
        read_at = datetime.fromisoformat(last_read).timestamp() if last_read else None
        # Don't report a flat session while we're still waiting for its first confirmation.
        through = max(read_at or 0, mark.get("ChangedAt") or 0)
        confirmed = through >= (mark.get("SessionStart") or 0)
        # A market refresh alone cannot establish a flat wallet for a period.
        periods = {name: value for name, value in mark.get("PeriodEx", {}).items()
                   if through and through >= mark["PeriodStarts"][name]}
        data = dict(heartbeat=time.monotonic(), state=state, total=mark.get("TotalDiv"),
                    total_ex=mark.get("TotalEx"), session=mark.get("SessionID"),
                    session_ex=mark.get("SessionEx") if confirmed else None, change_ex=mark.get("ChangeEx"),
                    changed_at=mark.get("ChangedAt"),
                    priced=mark.get("Priced"), held=mark.get("Held"),
                    last_read=read_at, bag=bag, bag_at=self.bag_at, tabs=tabs or {},
                    sightings=positive, first_sample=self.samples[0][0], periods_ex=periods,
                    estimated=bool(mark.get("BagEstimate")))
        payload = json.dumps(data, allow_nan=False).encode("ascii")
        if len(payload)>self.SIZE:
            data.pop("sightings")
            payload = json.dumps(data, allow_nan=False).encode("ascii")
        self.buffer[:] = payload.ljust(self.SIZE, b"\0")

    def read(self):
        # If a draw and a publish overlap, retain the most recent complete sample.
        raw = self.buffer[:]
        if raw[0:1] == b"{" and raw == self.buffer[:]:
            try:
                data = json.loads(raw.rstrip(b"\0"))
                if isinstance(data, dict) and isinstance(data.get("heartbeat"), (float, int)):
                    self.previous = data
            except ValueError:
                pass
        if not self.previous or time.monotonic() - self.previous["heartbeat"] > 5:
            return dict(self.previous, state="ascan offline")
        return self.previous

    def fresh_bag(self, visible_since):
        """Use only a recent, confirmed observation from this inventory opening."""
        sample = self.read()
        heartbeat = sample.get("heartbeat", 0)
        if heartbeat < visible_since or not 0 <= time.monotonic() - heartbeat <= 1.25:
            return None
        bag = sample.get("bag")
        if (isinstance(bag, dict) and type(bag.get("stash")) is bool
                and isinstance(bag.get("counts"), dict)
                and all(k and type(v) is int and v > 0 for k,v in bag["counts"].items())):
            return bag

    def fresh_items(self, visible_since):
        sample = self.read()
        t = sample.get("heartbeat", 0)
        if sample.get("first_sample",0) >= visible_since and 0 <= time.monotonic()-t <= 1.25:
            return sample.get("sightings")
