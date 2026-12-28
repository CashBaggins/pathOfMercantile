"""Gold accounting. All absolute times are UTC, durations are in seconds."""
import sqlite3
import json
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from gold_activities import activity
import gold_persistence
import session_eligibility


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def install(db):
    db.executescript(
        """
    CREATE TABLE IF NOT EXISTS gold_sessions(
        id TEXT PRIMARY KEY, start REAL, seen REAL, ended REAL, last_read REAL);
    CREATE TABLE IF NOT EXISTS gold_states(
        session TEXT, start REAL, stop REAL, focus TEXT, wallet_state TEXT,
        area TEXT, scene TEXT, level INTEGER, PRIMARY KEY(session, start));
    CREATE INDEX IF NOT EXISTS state_stop ON gold_states(stop);
    CREATE INDEX IF NOT EXISTS wallet_time ON wallet(observed_utc);
    CREATE TABLE IF NOT EXISTS gold_links(
        id TEXT PRIMARY KEY, session TEXT, recovered INTEGER,
        previous_utc TEXT, mixed INTEGER);
    CREATE VIEW IF NOT EXISTS gold_events AS
    SELECT w.rowid AS seq, w.id, coalesce(l.session,w.segment) AS session,
        w.observed_utc, w.balance, coalesce(l.previous_utc,w.previous_utc) AS previous_utc,
        coalesce(l.recovered,w.net) AS net, w.area,w.scene,w.area_level,w.crossed_areas,
        CASE WHEN l.mixed THEN 'mixed' ELSE w.context END AS context,
        CASE WHEN l.recovered IS NOT NULL THEN 'interrupted' ELSE w.visibility END AS visibility
    FROM wallet w LEFT JOIN gold_links l ON w.id=l.id;
    """
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(gold_states)")}
    for name, kind in (("panel", "TEXT"), ("map_gold", "INTEGER"), ("bag", "TEXT"), ("trace", "TEXT")):
        if name not in columns:
            db.execute(f"ALTER TABLE gold_states ADD COLUMN {name} {kind}")


UNKNOWN = ("unobserved", "unknown", "", "", None, None, None, None, None)


class Session:
    """Transitions close intervals. A periodic checkpoint bounds time after a crash."""

    def __init__(self, db, start, resume_id=None, *, interrupted=False, background=False):
        if background:
            from gold_writer import Ordered as Writer
        else:
            Writer = gold_persistence.Recorder
        self.db, self.id = db, uuid4().hex
        self.last = self.flush = self.start = start
        self.state = self.last_read = self.wallet = self.missed = None
        self.finishing = False
        self.last_sample = None
        self.arrivals = {}
        gold_persistence.recover(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if resume_id is not None:
                row = db.execute(
                    "SELECT id,seen,last_read,ended FROM gold_sessions ORDER BY start DESC LIMIT 1"
                ).fetchone()
                if not row or row[0] != resume_id or (row[3] is None and not interrupted) or row[1] > start:
                    raise ValueError("Only the latest stopped session can be resumed")
                self.id = row[0]
                # First update marks the downtime unobserved, even for a short reload.
                self.last = self.flush = self.start = row[1]
                self.last_read = row[2]
                db.execute("UPDATE gold_sessions SET ended=NULL WHERE id=?", (self.id,))
            else:
                db.execute("INSERT INTO gold_sessions VALUES (?,?,?,NULL,NULL)", (self.id, start, start))
            self.writer = Writer(db, self.id)
            self.writer.claim()
            self.previous_wallet = None
            if resume_id is not None:
                self.previous_wallet = db.execute(
                    """SELECT balance,area,scene,observed_utc FROM gold_events
                       WHERE session=? ORDER BY seq DESC LIMIT 1""", (self.id,)
                ).fetchone()
        self.writer.ready()

    def retain_arrivals(self, stream, events, *, cutoff):
        """Only completed pre-stop samples. Late delivery never extends play."""
        if self.finishing or not self.state or stream not in (
                "inventory_v1", "inventory_probe_v1", "npc_offers_v1", "device_v1"):
            return
        for event in events:
            try:
                point = dict(event, shutdown=True)
                if point.get("utc"):
                    at = datetime.fromisoformat(point["utc"]).timestamp()
                    if at > cutoff:
                        continue
                    if at > self.last:
                        point.update(after_last_tick=True, area=None, seed=None, context_gap="shutdown")
                json.dumps(point, allow_nan=False)
            except (TypeError, ValueError, OverflowError, RecursionError):
                point = dict(gap="invalid final observation", shutdown=True)
            self.arrivals.setdefault(stream, []).append(point)

    def _snapshot(self, state, sample, reason=None):
        # Only decorate a checkpoint, never the equality key. The original
        # gold_v1 observation remains immutable and no extra tick is needed.
        tail = self.arrivals if reason in ("shutdown", "queue overflow") else None
        if not sample and not tail:
            return state
        encoded = state[-1]
        if tail:
            # Only the final drain can modify an existing stream.
            trace = json.loads(encoded or "{}")
            for stream, points in tail.items():
                trace.setdefault(stream, []).extend(points)
            encoded = json.dumps(trace, separators=(",", ":"))
        if sample:
            # The sample guard requires a nonempty trace object serialized
            # below. Append one encoded member without parsing two potentially
            # large inventory payloads on each transition.
            window = dict(run=self.writer.owner, last=sample[0], receipt=sample[1], reason=reason)
            encoded = encoded[:-1] + ',"gold_window_v1":' + json.dumps(window, separators=(",", ":")) + '}'
        return (*state[:-1], encoded)

    def update(self, now, focus, visibility, context, read=False, *, panel=None, map_gold=None,
               bag=None, trace=None, sampled=None):
        if self.finishing:
            raise RuntimeError("Recorder already closing")
        self.writer.pump()
        if trace and trace.get("inventory_v1"):
            self.writer.timing.inventory(trace["inventory_v1"])
        now = max(now, self.last, self.missed or 0)
        if focus != "foreground":
            panel = None
        carried = None
        if focus == "foreground" and visibility == "visible" and bag is not None:
            carried = json.dumps(bag, sort_keys=True, separators=(",", ":"))
        if trace and "gold_window_v1" in trace:
            # Checkpoints own the window. Never echo a stale extension.
            trace = {k: v for k, v in trace.items() if k != "gold_window_v1"}
        state = (focus, visibility, context.code, context.scene, context.level,
                 panel, map_gold if panel == "map" else None, carried,
                 json.dumps(trace, separators=(",", ":")) if trace else None)
        sight = (trace or {}).get("gold_v1")
        sample = (sampled, now) if sampled and isinstance(sight, dict) and sight.get("first") else None
        last_read = now if read else self.last_read
        gap = now - self.last > 3 or self.state is None or self.missed is not None
        start = self.start
        rows = []
        if gap or self.state != state:
            if self.state is not None:
                if self.missed is not None:
                    reason = "queue overflow"
                elif gap:
                    reason = "tick gap"
                elif focus != "foreground":
                    reason = focus
                elif not sample:
                    reason = visibility
                else:
                    reason = "next observation"
                rows.append((start, self.last if gap else now,
                             *self._snapshot(self.state, self.last_sample, reason)))
            if gap and now > self.last:
                rows.append((self.last, now, *UNKNOWN))
            start = now
        elif now - self.flush < 1 and self.wallet is None:
            self.last, self.last_read, self.last_sample = now, last_read, sample
            return True
        # Close the old interval, publish the transition and any new confirmed
        # wallet atomically. Retry these exact facts, never recompute from time.
        rows.append((start, now, *self._snapshot(state, sample)))
        accepted = self.writer.submit(now, last_read, rows, self.wallet)
        self.wallet = None
        if not accepted:
            self.missed = now
            return False
        self.start, self.state, self.last_read = start, state, last_read
        self.last_sample = sample
        self.last = self.flush = now
        self.missed = None
        return True

    def finish(self, timeout=.75):
        if not self.finishing:
            reason = "queue overflow" if self.missed is not None else "shutdown"
            rows = []
            if self.state:
                snapshot = self._snapshot(self.state, self.last_sample, reason)
                rows.append((self.start, self.last, *snapshot))
            end = self.missed or self.last
            # A confirmed gold observation may precede an exception in another
            # probe. Keep it without attributing the unobserved portion to play.
            if self.wallet:
                end = max(end, datetime.fromisoformat(self.wallet[2]).timestamp())
                self.last_read = end
            if end > self.last:
                rows.append((self.last, end, *UNKNOWN))
            self.writer.submit(end, self.last_read, rows, self.wallet, final=True)
            self.finishing = True
        return self.writer.close(timeout)


def link_legacy(db, session, first, last):
    """Only for a verified contiguous range from one pre-session watcher and wallet."""
    with db:
        previous = None
        for row in db.execute(
            """SELECT id,observed_utc,balance,area,scene,net FROM wallet
                                 WHERE rowid BETWEEN ? AND ? ORDER BY rowid""",
            (first, last),
        ):
            key, stamp, balance, area, scene, net = row
            recovered = prior = mixed = None
            if previous and net is None:
                recovered = balance - previous[2]
                prior = previous[1]
                mixed = int((area, scene) != previous[3:5])
            db.execute(
                "INSERT OR IGNORE INTO gold_links VALUES (?,?,?,?,?)",
                (key, session, recovered, prior, mixed),
            )
            previous = row


@dataclass
class Period:
    opening: int | None = None
    closing: int | None = None
    up: int = 0
    down: int = 0
    gaps: int = 0
    changes: int = 0
    readings: int = 0
    intervals: int = 0
    gold_elapsed: float = 0
    gold_foreground: float = 0
    mixed: int = 0
    interrupted: int = 0
    untimed: int = 0
    timed_changes: int = 0
    elapsed: float = 0
    foreground: float = 0
    background: float = 0
    unobserved: float = 0
    areas: dict = field(default_factory=dict)

    @property
    def net(self):
        return self.up + self.down

    def per_hour(self, elapsed=False):
        seconds = self.gold_elapsed if elapsed else self.gold_foreground
        if seconds <= 0 or not self.intervals:
            return None
        if not elapsed and self.untimed and not self.timed_changes:
            return None
        return (self.net if elapsed else self.net - self.untimed) * 3600 / seconds

    def combine(self, other):
        if self.opening is None:
            self.opening = other.opening
        if other.closing is not None:
            self.closing = other.closing
        for key in vars(self).keys() - {"opening", "closing", "areas"}:
            setattr(self, key, getattr(self, key) + getattr(other, key))
        for name, seconds in other.areas.items():
            self.areas[name] = self.areas.get(name, 0) + seconds


def period_starts(now):
    """Shared local day boundary and rolling windows for both wallet displays."""
    end = now.timestamp()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return {
        "15 min": end - 900,
        "30 min": end - 1800,
        "1 hour": end - 3600,
        "2 hours": end - 7200,
        "Today": today,
        "24 hours": end - 86400,
        "3 days": end - 259200,
        "7 days": end - 604800,
        "League": 0,
    }


def periods(db, now, session_id=None, *, cohort=None):
    """Clip time to window boundaries. Count a wallet interval at its confirmation time."""
    end = now.timestamp()
    starts = {"Session": 0, **period_starts(now)}
    result = {k: Period() for k in starts}
    if cohort is None:
        cohort = session_eligibility.assess(db, until=end)
    if not session_id:
        session_id = session_eligibility.latest(cohort)
    # A reading with no previous balance opens the wallet. It measures no gain.
    last_interval = dict(db.execute(
        """SELECT session, max(observed_utc) FROM gold_events
           WHERE net IS NOT NULL AND observed_utc<=? GROUP BY session""", (iso(end),)
    ))
    cutoffs = {name: iso(max(0, t)) for name, t in starts.items()}
    measured = {name: {sid for sid, last in last_interval.items() if last >= cutoff}
                for name, cutoff in cutoffs.items()}
    for key, start in starts.items():
        p = result[key]
        where = "observed_utc >= ? AND observed_utc <= ?"
        args = (cutoffs[key], iso(end))
        if key == "Session":
            where += " AND session=?"
            args += (session_id,)
        (p.readings, p.intervals, p.changes, p.up, p.down, p.gaps, p.mixed, p.interrupted) = db.execute(
            f"""
            SELECT count(*), count(net), count(nullif(net,0)),coalesce(sum(max(net,0)),0),
                   coalesce(sum(min(net,0)),0),count(CASE WHEN visibility IN ('gap','interrupted') THEN 1 END),
                   coalesce(sum(CASE WHEN context='mixed' THEN net END),0),
                   coalesce(sum(CASE WHEN visibility='interrupted' THEN net END),0)
            FROM gold_events WHERE {where}""",
            args,
        ).fetchone()
        if p.readings:
            for attr, order, value in [
                ("opening", "ASC", "balance-coalesce(net,0)"),
                ("closing", "DESC", "balance"),
            ]:
                row = db.execute(
                    f"SELECT {value} FROM gold_events WHERE {where} ORDER BY observed_utc {order},seq {order} LIMIT 1",
                    args,
                ).fetchone()
                setattr(p, attr, row[0])
    # One wallet interval can span several missing stretches. Deduplicate by record.
    untimed = {}
    for sid, a, b, focus, area in db.execute("SELECT session,start,stop,focus,area FROM gold_states"):
        decision = cohort.get(sid)
        if not decision or not (decision["included"] or decision["status"] == "pending" and sid == session_id):
            continue
        if focus == "unobserved" and b - a >= 1:
            for seq, stamp, net in db.execute(
                """
                SELECT seq,observed_utc,net FROM gold_events
                WHERE session=? AND observed_utc>=? AND previous_utc<? AND net<>0
            """,
                (sid, iso(a), iso(b)),
            ):
                untimed[seq] = (sid, datetime.fromisoformat(stamp).timestamp(), net)
        for name, start in starts.items():
            if name == "Session" and sid != session_id:
                continue
            if name != "Session" and not decision["included"]:
                continue
            duration = min(end, b) - max(a, start)
            if duration <= 0:
                continue
            p = result[name]
            p.elapsed += duration
            if sid in measured[name]:
                p.gold_elapsed += duration
                if focus == "foreground":
                    p.gold_foreground += duration
            if focus == "foreground":
                p.foreground += duration
                kind = activity(area)
                p.areas[kind] = p.areas.get(kind, 0) + duration
            elif focus == "background":
                p.background += duration
            else:
                p.unobserved += duration
    for key, start in starts.items():
        p = result[key]
        excluded = [
            n
            for sid, t, n in untimed.values()
            if start <= t <= end and (key != "Session" or session_id == sid)
        ]
        p.untimed = sum(excluded)
        p.timed_changes = p.changes - len(excluded)
    return result


def add_lifetime(result, path):
    """Combine per-league totals without differencing two separate wallets."""
    total = Period()
    for file in sorted(path.parent.parent.glob("*/observations.sqlite3")):
        if file == path:
            continue
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_events'").fetchone():
                total.combine(periods(db, datetime.now(timezone.utc))["League"])
    total.combine(result["League"])
    result["Lifetime"] = total


def show_summary(result):
    print(
        "Period       Opening    Latest     Up   Down     Net   Reads  Gaps   Focus   Away  Unknown  Gold/focus h  Gold/elapsed h"
    )
    for name, p in result.items():

        def rate(elapsed):
            n = p.per_hour(elapsed)
            return f"{n:,.0f}" if n is not None else "-"

        amounts = f"{p.up:6} {p.down:6} {p.net:+7}" if p.intervals else f"{'-':>6} {'-':>6} {'-':>7}"
        print(
            f"{name:10} {str(p.opening):>9} {str(p.closing):>9} {amounts} "
            f"{p.readings:6} {p.gaps:5} {p.foreground:6.0f}s {p.background:5.0f}s "
            f"{p.unobserved:6.0f}s {rate(False):>13} {rate(True):>15}"
        )
    session = result["Session"]
    print("Foreground seconds by location", {k: round(v) for k, v in session.areas.items()})
    if not session.intervals:
        return
    print(
        f"Session net includes {session.mixed:+,} across areas and {session.interrupted:+,} across interruptions. These can overlap."
    )
    print(f"Session foreground rate excludes {session.untimed:+,} spanning unobserved time.")
