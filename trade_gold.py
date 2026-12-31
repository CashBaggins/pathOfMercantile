"""Live fee budget. Historical reporting and saved replays do not use this gate."""
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

try:
    import gold_shadow
except Exception:
    gold_shadow = None

READ_TTL = 120
HEARTBEAT_TTL = 4
REFRESH = "Show inventory with PoE focused until Gold Reserve updates, then rescan."
OFFLINE = "Gold tracker unavailable. Check the desktop session, then rescan."


def confirmed(folder, scan_started, *, now=None, manual_age=False, stage=None):
    """SQLite is authoritative. The comparison never supplies a result or retry."""
    probe = None
    if manual_age and stage and gold_shadow:
        try:
            probe = gold_shadow.begin(folder, scan_started, stage, HEARTBEAT_TTL)
        except Exception:
            pass
    result = None
    try:
        result = _confirmed(folder, scan_started, now, manual_age, probe)
        return result
    finally:
        if probe is not None:
            try:
                probe.finish(result)
            except Exception:
                pass


def _confirmed(folder, scan_started, now, manual_age, probe):
    uri = (folder / "observations.sqlite3").resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
            db.execute("BEGIN")
            row = db.execute("""SELECT id,start,seen,ended,last_read FROM gold_sessions
                                ORDER BY start DESC,rowid DESC LIMIT 1""").fetchone()
            now = time.time() if now is None else now
            if probe is not None:
                probe.row, probe.checked = row, now
            if not row or row[3] is not None:
                raise ValueError(OFFLINE)
            session, start, seen, _, read = row
            if not (start <= scan_started <= now and 0 <= now - seen <= HEARTBEAT_TTL):
                raise ValueError(OFFLINE)
            if read is None or not start <= read <= seen or (not manual_age and now-read > READ_TTL):
                raise ValueError(REFRESH)
            event = db.execute("""SELECT balance,observed_utc FROM gold_events
                                  WHERE session=? ORDER BY seq DESC LIMIT 1""", (session,)).fetchone()
            if not event or type(event[0]) is not int or event[0] < 0:
                raise ValueError(REFRESH)
            try:
                observed = datetime.fromisoformat(event[1])
            except ValueError as exc:
                raise ValueError(REFRESH) from exc
            # Ledger timestamps are ISO datetimes. Compare at the same precision.
            confirmed_at = datetime.fromtimestamp(read, timezone.utc)
            if observed.tzinfo is None or not datetime.fromtimestamp(start, timezone.utc) <= observed <= confirmed_at:
                raise ValueError(REFRESH)
            if manual_age:
                # The desk shows the recorded balance and the teleprompter owns its age.
                # Session identity, recorder health and evidence validity still matter.
                return dict(balance=event[0], session=session, confirmed_utc=confirmed_at.isoformat(),
                            age_seconds=int(now-read))
            # The exchange normally closes inventory. Hidden is fine after a
            # confirmed reading. Other interruptions require a new confirmation.
            states = db.execute("""SELECT start,stop,focus,wallet_state,area FROM gold_states
                                   WHERE session=? AND (stop>? OR start>=?) ORDER BY start""",
                                (session, read, read)).fetchall()
            # An unchanged confirmation can extend the existing visible span
            # exactly to the checkpoint. A transition starting there wins.
            if not states and seen == read:
                states = db.execute("""SELECT start,stop,focus,wallet_state,area FROM gold_states
                                       WHERE session=? AND stop=?""",
                                    (session, read)).fetchall()
                if len(states) != 1:
                    raise ValueError(REFRESH)
            if not states or states[0][3] != "visible":
                raise ValueError(REFRESH)
            through = read
            for a, b, focus, visibility, area in states:
                if (a > through or b < a or focus != "foreground" or area != states[0][4]
                        or visibility not in ("visible", "hidden")
                        or (visibility == "visible" and a > read)):
                    raise ValueError(REFRESH)
                through = b
            if through != seen:
                raise ValueError(REFRESH)
            return dict(balance=event[0], session=session,
                        confirmed_utc=confirmed_at.isoformat())
    except (sqlite3.Error, OSError, TypeError, OverflowError) as exc:
        if probe is not None:
            probe.error = exc
        raise ValueError(OFFLINE) from exc
