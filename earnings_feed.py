"""Read-only consumer for the optional live capture store. No timer or startup hooks.

Call from one low-priority thread after capture notifications. Only the capture
owner can declare a stream closed. A preview never appends events to history.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from earnings import require, name, reconcile


class LiveFeed:
    def __init__(self, archive, session, shadow, derive=None):
        if derive is None:
            from merchant_capture.events import derive
        require(name(session), "missing session ID")
        self.session = session
        self.stream = "live/" + session
        self.shadow = shadow
        self.derive = derive
        self.db = sqlite3.connect(
            Path(archive).resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=0.1,
            isolation_level=None,
        )
        self.db.execute("PRAGMA query_only=ON")
        self.samples = {}
        self.version = self.last_input = self.last_fact = None
        self.events = []
        self.sealed = False

    def close(self):
        self.db.close()

    def refresh(self):
        """Cheap unchanged check. Append-only archive. Late recognition replaces a pending gap."""
        require(not self.sealed, "closed session")
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        if self.version == version:
            return False
        self.db.execute("BEGIN")
        try:
            samples = list(
                self.db.execute(
                    "SELECT rowid,id,t FROM input WHERE stream=? AND rowid>? ORDER BY rowid",
                    (self.stream, self.last_input or 0),
                )
            )
            facts = list(
                self.db.execute(
                    "SELECT f.rowid,f.id,f.body FROM fact f JOIN input i ON i.id=f.id "
                    "WHERE i.stream=? AND f.rowid>? ORDER BY f.rowid",
                    (self.stream, self.last_fact or 0),
                )
            )
        finally:
            self.db.rollback()
        if not samples and not facts:
            self.version = version
            return False
        current = self.samples.copy()
        for _, key, t in samples:
            current[key] = dict(t=t, id=key, kind="gap", reason="recognition pending")
        for _, key, body in facts:
            row = json.loads(body)
            require(
                key in current
                and key == row["id"]
                and row.get("stream") == self.stream
                and row["t"] == current[key]["t"],
                "capture fact mismatch",
            )
            current[key] = row
        account, league = self.shadow.wallet
        events = self.derive(
            dict(account=account, league=league, session=self.session),
            list(current.values()),
            cadence=0.5,
        )
        for row in events:
            row["evidence"].update(
                stream=self.stream, reader="merchant-v1", cadence=0.5
            )
        self.events = events
        self.samples = current
        self.version = version
        if samples:
            self.last_input = samples[-1][0]
        if facts:
            self.last_fact = facts[-1][0]
        return True

    def preview(self, observations):
        """Recompute in memory on new facts or a wallet callback, never on the UI thread."""
        self.refresh()
        events, _ = self.shadow.inputs()
        require(
            self.shadow.db.execute(
                "SELECT 1 FROM streams WHERE session=?", (self.session,)
            ).fetchone()
            is None,
            "session already imported",
        )
        result = reconcile(events + self.events, observations)
        result.update(experimental=True, provisional=True, session=self.session)
        return result

    @property
    def pending(self):
        return sum(
            s.get("reason") == "recognition pending" for s in self.samples.values()
        )

    def finish(self, *, producer_closed, coverage=None):
        """After the writer stops, defer incomplete work until recovery on the next launch."""
        require(producer_closed is True, "producer still active")
        self.refresh()
        if not self.samples or self.pending:
            return None
        count = self.shadow.accept(
            self.events,
            seal=(self.session, self.stream),
            samples=list(self.samples.values()),
            coverage=coverage,
        )
        self.sealed = True
        return count


def catch_up_closed(archive, shadow, closed_sessions, *, derive=None):
    """Run at startup or after capture drains, with producer-confirmed session IDs.

    A closed game session alone does not prove the capture queue has drained.
    Never mark absent or partially recognized inputs as zero earnings.
    """
    result = dict(imported={}, deferred=[], conflicts={})
    sealed = {s for (s,) in shadow.db.execute("SELECT session FROM sealed")}
    for session in dict.fromkeys(closed_sessions):
        if session in sealed:
            continue
        try:
            with closing(LiveFeed(archive, session, shadow, derive)) as reader:
                count = reader.finish(producer_closed=True)
            if count is None:
                result["deferred"].append(session)
            else:
                result["imported"][session] = count
        except (ValueError, sqlite3.OperationalError) as exc:
            # Leave the rest of the backlog recoverable on a single bad session.
            result["conflicts"][session] = str(exc)
    return result
