"""Read-only performance cohort. Reassess from evidence, including after a resume or repair."""
from contextlib import closing
import csv
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import sqlite3


def xp_sample(trace, start):
    """The HUD can carry the same XP sample into several subsequent states."""
    point = trace.get("xp_bar")
    if (isinstance(point, list) and len(point) == 2
            and all(type(v) in (int, float) for v in point)
            and 0 <= point[1] <= 100 and 0 <= start - point[0] <= 12):
        return tuple(point)
    return None


def decision(signals, errors, closed):
    """Positive evidence wins even when a different channel failed."""
    if signals:
        status, reason = "included", "Recorded " + ", ".join(sorted(signals)) + "."
    elif not closed:
        status, reason = "pending", "Waiting for activity or a final checkpoint."
    elif errors:
        status, reason = "unknown", "Activity could not be established. " + " ".join(sorted(errors))
    else:
        status, reason = "empty", (
            "Only tracker startup or background time. No gold, XP, currency or gameplay evidence."
        )
    return dict(status=status, included=bool(signals), reason=reason)


@lru_cache(maxsize=8)
def _inventory_times(path, revision):
    # Cache the log parse only. Never cache eligibility or assume a session is final.
    with path.open(encoding="utf-8-sig", newline="") as file:
        return tuple(datetime.fromisoformat(row["Timestamp"]).timestamp()
                     for row in csv.DictReader(file) if row.get("Event") == "Inventory")


def _supplement(folder, sid, start, end, signals, errors):
    """Optional companion evidence. No screenshots, prices or scheduled refreshes."""
    if not folder:
        return
    live = Path(folder) / "live"
    path = live / "wealth_log.csv"
    try:
        stat = path.stat()
        if any(start <= t <= end for t in _inventory_times(path, (stat.st_mtime_ns, stat.st_size))):
            signals.add("currency")
    except FileNotFoundError:
        pass
    except (KeyError, TypeError, ValueError, OSError, csv.Error):
        errors.add("Inventory log unavailable.")
    merchant = live / "merchant" / "observations.sqlite3"
    if not merchant.is_file():
        return
    try:
        uri = merchant.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.02)) as db:
            for (body,) in db.execute(
                """SELECT f.body FROM producer p JOIN input i ON i.stream=p.stream
                   LEFT JOIN fact f ON f.id=i.id WHERE p.gold_session=? AND i.t<=?""", (sid, end)
            ):
                if body is None:
                    errors.add("Merchant recognition pending.")
                    continue
                fact = json.loads(body)
                if fact["kind"] == "balance":
                    if fact.get("visible"):
                        signals.add("merchant")
                    elif fact.get("problems"):
                        errors.add("Merchant capture incomplete.")
                elif fact["kind"] == "notice" and fact.get("rows"):
                    if any(row.get("read") for row in fact["rows"]):
                        signals.add("merchant")
                    else:
                        errors.add("Merchant capture incomplete.")
                elif fact["kind"] == "gap" and fact.get("reason") != "inactive or unsupported layout":
                    errors.add("Merchant capture incomplete.")
    except (sqlite3.Error, AttributeError, KeyError, TypeError, ValueError, OSError):
        errors.add("Merchant history unavailable.")


def _inspect(states, start, end, signals, errors):
    cursor = start
    heartbeat = False
    for row in states:
        if row["start"] > cursor or row["stop"] < row["start"]:
            errors.add("Missing time coverage.")
        cursor = max(cursor, row["stop"])
        if row["focus"] == "unobserved":
            # Session.update writes a bootstrap interval before the first real poll.
            if heartbeat or row["start"] != start:
                errors.add("Interrupted observation.")
            continue
        heartbeat = True
        fg = row["focus"] == "foreground"
        if fg:
            if row["wallet_state"] not in ("hidden", "visible", "legacy"):
                errors.add("Gold capture incomplete.")
            if row.get("panel") or row.get("bag") or row.get("map_gold") is not None:
                signals.add("panel")
            if row["wallet_state"] == "visible":
                signals.add("inventory")
            # A zone carried over from before launch in a background poll is insufficient.
            if (row["area"] or "").strip().lower() not in ("", "unknown", "(unknown)", "(null)"):
                signals.add("area")
        elif row["focus"] != "background":
            errors.add("Unknown focus state.")
        if not row.get("trace"):
            continue
        try:
            trace = json.loads(row["trace"])
            if not isinstance(trace, dict):
                raise ValueError
            if (trace.get("log") is False or trace.get("panels") is False
                    or trace.get("play") == "unavailable" or trace.get("error")):
                errors.add("Gameplay capture incomplete.")
            if fg and (trace.get("play") in ("normal", "paused", "still", "tree") or trace.get("bag_items")):
                signals.add("gameplay")
            if xp_sample(trace, row["start"]):
                signals.add("XP")
            elif trace.get("xp_bar") is not None:
                errors.add("Invalid XP sample.")
            for event in trace.get("events", []):
                if event["kind"] in ("entry", "level", "death", "kill", "sale"):
                    signals.add("game log")
        except (ValueError, TypeError, KeyError):
            errors.add("Invalid gameplay trace.")
    if not heartbeat or cursor < end:
        errors.add("Missing time coverage.")


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def assess(db, folder=None, *, until=None, only=None, detailed=False, trades=()):
    """Return {id: decision} in chronological order. Fast path skips proven sessions' traces."""
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    if folder is None:
        name = cur.execute("PRAGMA database_list").fetchone()[2]
        folder = Path(name).parent if name else None
    sessions = cur.execute("SELECT * FROM gold_sessions ORDER BY start,id").fetchall()
    checks = cur.execute("SELECT 1 FROM sqlite_master WHERE name='currency_checks'").fetchone()
    query = "SELECT DISTINCT session FROM gold_events"
    if until is not None:
        query += " WHERE observed_utc<=?"
    gold = {r[0] for r in cur.execute(query, () if until is None else (stamp(until),))}
    result = {}
    for s in sessions:
        sid, start, end = s["id"], s["start"], s["seen"]
        if only is not None and sid not in only:
            continue
        if until is not None:
            if start > until:
                continue
            end = min(end, until)
        closed = s["ended"] is not None and (until is None or s["ended"] <= until)
        signals, errors = set(), set()
        if sid in gold:
            signals.add("gold")
        if detailed or not signals:
            if checks and cur.execute(
                "SELECT 1 FROM currency_checks WHERE confirmed_utc BETWEEN ? AND ? LIMIT 1",
                (stamp(start), stamp(end)),
            ).fetchone():
                signals.add("currency")
            if s["last_read"] is not None and s["last_read"] <= end and sid not in gold:
                errors.add("Wallet readings missing.")
            states = cur.execute(
                "SELECT * FROM gold_states WHERE session=? AND start<=? ORDER BY start", (sid, end)
            )
            _inspect(map(dict, states), start, end, signals, errors)
            if detailed or not signals:
                _supplement(folder, sid, start, end, signals, errors)
        # Full reports can include explicit gameplay-linked declarations
        # without reading the journal on the live statistics path.
        if sid in trades and not signals:
            signals.add("trading activity")
        item = decision(signals, errors, closed)
        if detailed:
            missing = sorted({"gold", "XP", "currency"} - signals)
            item["missing"] = missing
            item["issues"] = sorted(errors)
        result[sid] = item
    return result


def latest(cohort):
    return next((sid for sid in reversed(cohort) if cohort[sid]["included"]), None)
