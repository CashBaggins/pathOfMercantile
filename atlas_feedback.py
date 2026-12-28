"""Small read-only Atlas status for the prompter, independent of full board refresh."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

from atlas_setup import parsed_copy
from gold_persistence import health


def _waiting(path, scope, now):
    # This hint is never proof of a successful write. It may arrive later
    # than the actual observation, or disappear during recovery.
    try:
        row = json.loads(health(path).read_bytes())
        pending = row.get("atlas_pending")
        if (
            pending
            and row.get("session") == scope[0]
            and pending.get("player") == scope[1]
            and 0 <= now - row["at"] <= 3
            and row["queued"]
        ):
            return pending
    except (ValueError, TypeError, OSError, AttributeError, KeyError):
        pass


def _receipt(event, scope, start, now):
    if not isinstance(event, dict):
        return
    uid = event.get("id")
    if not isinstance(uid, str) or not uid or (event.get("session"), event.get("player")) != scope:
        return
    row = parsed_copy(event, scope, start, now)
    if row:
        title = "Tablet" if row.kind == "tablet" else "Waystone"
        label = title + " saved"
        if row.kind == "tablet":
            label += f" · {row.remaining} left" if row.remaining is not None else " · uses unknown"
        elif row.tier:
            label += f" · T{row.tier}"
        return row.when, uid, label, row.kind
    if event.get("kind") in ("device_unresolved", "gap"):
        try:
            at = datetime.fromisoformat(event.get("utc") or event.get("at"))
            if at.tzinfo and start <= at.timestamp() <= now:
                return at.timestamp(), uid, "Copy unresolved", None
        except (ValueError, TypeError, OverflowError, OSError):
            pass


class Feedback:
    """Read only new committed states. A delayed selection must not be re-applied."""

    def __init__(self, path, opened):
        self.path = path
        self.opened = opened
        self.scope = self.last = None
        self.cursor = opened
        self.until = 0
        self.presented = set()

    def poll(self, now):
        try:
            with closing(
                sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0)
            ) as db:
                db.execute("BEGIN")
                head = db.execute(
                    "SELECT id,start,seen,ended FROM gold_sessions ORDER BY start DESC LIMIT 1"
                ).fetchone()
                if not head or head[3] is not None:
                    return
                sid, start, seen, _ = head
                tail = db.execute(
                    "SELECT start,trace,focus,scene FROM gold_states WHERE session=? ORDER BY start DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if not tail:
                    return
                trace = json.loads(tail[1] or "{}")
                player = trace.get("watch")
                if not player:
                    return
                scope = sid, player
                # Inclusive. A final delivery may revise the same primary key.
                cursor = self.cursor if scope == self.scope else self.opened
                rows = db.execute(
                    """SELECT trace FROM gold_states WHERE session=? AND start>=?
                       AND instr(trace,'"device_v1"') ORDER BY start""",
                    (sid, cursor),
                ).fetchall()
            # Release the snapshot before parsing copies or drawing anything.
            if scope != self.scope:
                self.scope, self.last, self.until = scope, None, 0
                self.presented.clear()
            newest = {}
            for (raw,) in rows:
                try:
                    for event in json.loads(raw).get("device_v1", ()):
                        item = _receipt(event, scope, start, now)
                        if item and item[0] > self.opened and item[1] not in self.presented:
                            newest[item[1]] = item
                except (ValueError, AttributeError, TypeError):
                    continue
            # Keep an inclusive watermark, also when the writer ran ahead
            # of this tick. IDs distinguish deliberate identical copies.
            self.cursor = min(tail[0], now)
            if newest:
                self.presented.update(newest)
                self.last = max(newest.values(), key=lambda v: v[0])
                self.until = now + 6
                if len(newest) > 1 and all(item[3] == "tablet" for item in newest.values()):
                    self.last = (*self.last[:2], f"{len(newest)} tablet copies saved", "tablet")
            pending = _waiting(self.path, scope, now)
            if pending and pending.get("id") not in self.presented:
                return "Copy captured · save pending"
            active = tail[2:] == ("foreground", "Atlas") and 0 <= now - seen <= 3
            state = trace.get("device_state_v1") if active else None
            if state and state != "armed":
                if state == "checking":
                    return "Checking copy"
                if state == "excluded_source":
                    return "Copy paused · check collector"
                if state == "not_device":
                    return "No device item recognized"
                return "Copy unresolved"
            if self.last and now < self.until:
                when, _, label, _ = self.last
                if now - when > 6:
                    label += datetime.fromtimestamp(when).strftime(" · %H:%M:%S")
                return label
            if state == "armed":
                return "Watching for copies"
        except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, OverflowError):
            # A busy snapshot is never evidence of a new copy. Retry the
            # inclusive tail on the next ordinary display tick.
            return
