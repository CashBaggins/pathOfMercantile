"""One small Windows session mapping for the two displays. No balances or prices on disk."""
import json
import mmap
import time
from datetime import datetime, timedelta

STALE_SECONDS = 5
_TERMINAL = ("Reader offline", "Reader stopped")


def _valid_cells(frame):
    """Reject malformed optional evidence independently of the wallet payload."""
    try:
        if (not isinstance(frame["cursor_filtered"], bool)
                or datetime.fromisoformat(frame["utc"]).utcoffset() != timedelta(0)
                or not isinstance(frame["items"], list) or not 1 <= len(frame["items"]) <= 60):
            return False
        slots = set()
        for cell in frame["items"]:
            row, col, qty = cell["row"], cell["column"], cell["quantity"]
            if (any(isinstance(n, bool) or not isinstance(n, int) for n in (row, col, qty))
                    or not (1 <= row <= 5 and 1 <= col <= 12 and qty > 0)
                    or (row, col) in slots
                    or not isinstance(cell["item"], str) or not cell["item"].strip()
                    or not 0 <= cell["icon_score"] <= 1.00001):
                return False
            slots.add((row, col))
        return isinstance(frame["t"], (int, float))
    except (KeyError, TypeError, ValueError):
        return False


class CurrencyFeed:
    """ascan publishes its existing valuation. The teleprompter never runs OCR or prices items."""
    SIZE = 32768
    CELL_TTL = 1.25

    def __init__(self, league, *, buffer=None):
        self.buffer = buffer if buffer is not None else mmap.mmap(
            -1, self.SIZE, tagname=rf"Local\ascan-currency-v3-{league}")
        self.previous = {}
        self.bag_at = None
        self.samples = []
        self.frames = []
        self.continuous = False
        self.cell_context = self.cell_since = self.seen_frame = None

    def _remember(self, cells, now):
        # Retain brief sightings through the next "Watching" publish. Refresh
        # unchanged positives without creating a new event on every poll.
        self.frames = [f for f in self.frames if 0 <= now-f["t"] <= self.CELL_TTL]
        if cells and _valid_cells(cells) and 0 <= now-cells["t"] <= self.CELL_TTL:
            frame = dict(cells, first=cells["t"])
            if self.continuous and self.frames:
                prev = self.frames[-1]
                if (prev["items"] == frame["items"] and
                        prev["cursor_filtered"] == frame["cursor_filtered"]):
                    frame["first"] = self.frames.pop()["first"]
            self.frames.append(frame)
            self.frames = self.frames[-4:]
            self.continuous = True
        else:
            self.continuous = False

    def publish(self, report, state, last_read, *, bag=None, sightings=None, tabs=None, cells=None, checked_note=None):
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
        if tabs and "currency_partial" in tabs:
            # Scope identifiers are not physical tabs. Retain only clocks
            # from actual panel visits, including the prior clear Currency.
            tabs = {k: v for k, v in tabs.items() if k != "currency_partial"}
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
        self._remember(cells, now)
        if self.frames:
            data["cells"] = self.frames.copy()
        payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("ascii")
        # Drop oldest optional evidence before sacrificing balance information.
        while len(payload) > self.SIZE and data.get("cells"):
            data["cells"].pop(0)
            payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("ascii")
        if len(payload)>self.SIZE:
            data.pop("sightings")
            payload = json.dumps(data, allow_nan=False).encode("ascii")
        if mark.get("DisplayAt"):
            # Optional presentation fields must never displace a cell observation.
            extra = dict(valuation_at=mark["DisplayAt"], missing=mark.get("missing", []),
                         feed_at=mark.get("DisplayFeedAt"))
            suffix = json.dumps(extra, allow_nan=False, separators=(",", ":")).encode("ascii")
            if len(payload) + len(suffix) - 1 <= self.SIZE:
                payload = payload[:-1] + b"," + suffix[1:]
        update = mark.get("CurrencyPartial") if mark.get("SessionID") else None
        if update:
            # Optional text must never displace the accepted clock or any cell evidence.
            extra = json.dumps(update, separators=(",", ":")).encode("ascii")
            extended = payload[:-1] + b',"currency_partial":' + extra + b"}"
            if len(extended) > self.SIZE and "detail" in update:
                clock = {k: v for k, v in update.items() if k != "detail"}
                extra = json.dumps(clock, separators=(",", ":")).encode("ascii")
                extended = payload[:-1] + b',"currency_partial":' + extra + b"}"
            if len(extended) <= self.SIZE:
                payload = extended
        if checked_note:
            note = json.dumps(checked_note, separators=(",", ":")).encode("ascii")
            extended = payload[:-1] + b',"checked_note":' + note + b"}"
            if len(extended) <= self.SIZE:
                payload = extended
        self.buffer[:] = payload.ljust(self.SIZE, b"\0")

    def end(self, *, failed=False):
        """Signal a known reader exit. Never advance a measurement or heartbeat."""
        data = self.read().copy()
        data["state"] = "Reader offline" if failed else "Reader stopped"
        # Keep the last evidence for any recorder still catching up. Its own
        # clock, focus fences and expiry apply even if we exit between ticks.
        payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("ascii")
        self.buffer[:] = payload.ljust(self.SIZE, b"\0")

    def read(self):
        # If a draw and a publish overlap, retain the most recent complete sample.
        raw = self.buffer[:]
        if raw[0:1] == b"{" and raw == self.buffer[:]:
            try:
                data = json.loads(raw.rstrip(b"\0"))
                if isinstance(data, dict) and (data.get("state") in _TERMINAL or
                                               isinstance(data.get("heartbeat"), (float, int))):
                    self.previous = data
            except ValueError:
                pass
        if not self.previous:
            return {"state": "No feed"}
        if self.previous.get("state") in _TERMINAL:
            return self.previous
        # This mapping establishes publication time, never process death.
        # Keep the original timestamps so no aged observations become usable.
        if not 0 <= time.monotonic() - self.previous["heartbeat"] <= STALE_SECONDS:
            return dict(self.previous, state="Feed stale")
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

    def take_cells(self, context):
        """Consume point evidence once within continuous foreground/area coverage.

        A close between recorder ticks is OK. A focus, layout or zone change
        is a fence. The source timestamp belongs to the grab, never this tick.
        """
        now = time.monotonic()
        if context is None or context != self.cell_context:
            self.cell_context, self.cell_since, self.seen_frame = context, now, None
            return []
        events = []
        for frame in self.read().get("cells", ()):
            if (_valid_cells(frame) and frame["t"] >= self.cell_since and 0 <= now-frame["t"] <= self.CELL_TTL
                    and (self.seen_frame is None or frame["first"] > self.seen_frame)):
                events.append({k: frame[k] for k in ("utc", "cursor_filtered", "items")})
                self.seen_frame = frame["first"]
        return events
