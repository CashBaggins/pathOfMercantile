"""One small Windows session mapping for the two displays. No balances or prices on disk."""
import json
import mmap
import time
from datetime import datetime


class CurrencyFeed:
    """ascan publishes its existing valuation. The teleprompter never runs OCR or prices items."""
    SIZE = 1024

    def __init__(self, league, *, buffer=None):
        self.buffer = buffer if buffer is not None else mmap.mmap(
            -1, self.SIZE, tagname=rf"Local\ascan-currency-v1-{league}")
        self.previous = {}

    def publish(self, report, state, last_read):
        mark = report.mark if report else {}
        read_at = datetime.fromisoformat(last_read).timestamp() if last_read else None
        # Don't report a flat session while we're still waiting for its first confirmation.
        confirmed = max(read_at or 0, mark.get("ChangedAt") or 0) >= (mark.get("SessionStart") or 0)
        data = dict(heartbeat=time.monotonic(), state=state, total=mark.get("TotalDiv"),
                    total_ex=mark.get("TotalEx"), session=mark.get("SessionID"),
                    session_ex=mark.get("SessionEx") if confirmed else None, change_ex=mark.get("ChangeEx"),
                    changed_at=mark.get("ChangedAt"),
                    priced=mark.get("Priced"), held=mark.get("Held"),
                    last_read=read_at)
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
