"""Small read-only projections of existing signals. No capture, pricing or scan jobs."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import sqlite3
import time

from currency_status import CurrencyFeed
import scan_protocol
from .lifecycle import ROOT, load


@dataclass(frozen=True)
class Signal:
    label: str
    detail: str = ""
    level: str = "quiet"


def age(seconds):
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def persistence(data, session_id):
    """Optional recorder v1 signal can explain a lag, never certify a balance."""
    stamp = data.get("at")
    if (data.get("v") != 1 or type(stamp) not in (int, float)
            or not 0 <= time.time() - stamp <= 4 or data.get("session") != session_id):
        return None
    state = data.get("state")
    if state == "buffering":
        return Signal("Buffering", "Queued locally. Waiting for database access.", "warn")
    if state == "memory only":
        return Signal("In memory", "Unsaved events. Leave the recorder running.", "bad")
    if state == "gap":
        return Signal("Gap", "Recording coverage interrupted", "bad")
    if state == "ack pending":
        return Signal("Saving", "Waiting for confirmation", "warn")
    return None


def last_save(profile):
    """Only for an open status panel with no active recorder. Report history as history."""
    data = load(profile / "observations.sqlite3.health.json")
    stamp = data.get("at")
    if data.get("v") != 1 or type(stamp) not in (int, float) or not data.get("session"):
        return None
    now = time.time()
    if not 0 < stamp <= now or data.get("state") not in ("deferred", "undurable shutdown"):
        return None
    try:
        path = profile / "observations.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.04)) as db:
            latest = db.execute("SELECT id,ended FROM gold_sessions ORDER BY start DESC LIMIT 1").fetchone()
        if latest != (data["session"], None):
            return None
    except (OSError, sqlite3.Error):
        # The last exit report is historical even while the ledger is inaccessible.
        pass
    when = "Last exit " + age(now - stamp)
    if data.get("state") == "deferred":
        return Signal("Deferred", when + "   ·   Save queued for next recorder start", "warn")
    if data.get("state") == "undurable shutdown":
        return Signal("Check save", when + "   ·   Possible lost readings. Check log.", "bad")
    return None


def recorder(profile):
    path = profile / "observations.sqlite3"
    data = load(profile / "observations.sqlite3.health.json")
    stamp = data.get("at")
    # During initial lock contention there may be no session row yet. The recorder
    # reports every five seconds. Allow one visible refresh for the next report.
    if (data.get("v") == 1 and data.get("state") == "starting"
            and type(stamp) in (int, float) and 0 <= time.time() - stamp <= 6.5):
        return Signal("Starting", "Waiting for database access. Time unobserved.", "warn"), ""
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.04)) as db:
            row = db.execute("""
                SELECT id, seen, ended, last_read FROM gold_sessions ORDER BY start DESC LIMIT 1
            """).fetchone()
        if not row or row[2] is not None:
            return Signal("Starting", "Waiting for the session record", "warn"), ""
        if detail := persistence(data, row[0]):
            return detail, ""
        now = time.time()
        if not 0 <= now - row[1] <= 4:
            return Signal("Stale", "Last recorder update " + age(now - row[1]), "warn"), ""
        read = "Last gold read " + age(now - row[3]) if row[3] else "Awaiting first gold read"
        return Signal("Tracking", read, "ok"), row[0]
    except (OSError, sqlite3.Error, TypeError):
        return Signal("Unverified", "Session database unavailable", "warn"), ""


def trade_tracking(profile, session_id):
    """Only a current journal with its own matching observer can claim coverage."""
    try:
        from execution_health import read_health
        info = read_health(profile, session=session_id)
    except (ImportError, OSError, ValueError, TypeError, sqlite3.Error):
        info = {"state": "unknown"}
    state = info["state"]
    if state != "active":
        # A stopped reader's cached copy cannot tell us whether the producer
        # recovered independently. This diagnostic never authorizes a trade.
        data = load(profile / "live" / "merchant" / "health.json")
        source = data.get("exchange")
        if not isinstance(source, dict) or data.get("gold") != session_id:
            source = {}
        elif data.get("state") != "open":
            source = dict(source, finished=True)
        _, detail = order_signal(source, data.get("t"), session_id)
        level = "bad" if state in ("stale", "stopped", "absent") else "warn"
        return Signal(state.title(), f"Journal {state}   ·   {detail}", level)
    report = info["report"]
    label, detail = order_signal(report.get("observer") or {}, report.get("observer_reported"), session_id)
    if label != "Running":
        return Signal(label, "Journal active   ·   " + detail, "warn")
    return Signal("Running", "Journal active   ·   " + detail, "ok")


def order_signal(source, stamp, session_id):
    if not session_id or source.get("session") != session_id:
        return "Unlinked", "Order capture unverified"
    if type(stamp) not in (float, int) or not -5 <= time.time() - stamp <= 30:
        return "Stale", "Order capture stale"
    status = source.get("status")
    if source.get("finished") or status not in ("observing", "away", "waiting_for_exchange"):
        reason = "stopped" if source.get("finished") else str(status or "unknown").replace("_", " ")
        return "Check", f"Order capture {reason}"
    detail = {"observing": "Order capture connected", "away": "Order capture away",
              "waiting_for_exchange": "Waiting for exchange"}
    return "Running", detail[status]


def wallet(league, session_id, desk):
    try:
        feed = CurrencyFeed(league)
        with closing(feed.buffer):
            return wallet_signal(feed.read(), session_id, desk)
    except (OSError, TypeError, ValueError):
        return Signal("Unknown", "Currency signal unavailable", "warn")


def departed(row):
    if row.get("unknown"):
        return Signal("Unavailable", "Separate owner left. Exit reason unknown.", "warn")
    if row["failed"]:
        return Signal("Failed", row["reason"] + "   ·   Check session log", "bad")
    return Signal("Stopped", "Closed without a process error", "quiet")


def wallet_signal(data, session_id, desk):
    state = data.get("state") or "No signal"
    if state in ("ascan offline", "No signal", "No feed"):
        return Signal("No signal", "No recent reader heartbeat", "bad")
    last = data.get("last_read")
    detail = "Last check " + age(time.time() - last) if last else "No confirmed balance yet"
    if state == "Feed stale":
        return Signal("Stale", "Last heartbeat " + age(time.monotonic() - data["heartbeat"])
                      + "   ·   " + detail, "warn")
    if state == "Reader offline":
        return Signal("Unavailable", detail, "bad")
    if state == "Reader stopped":
        return Signal("Stopped", detail, "warn")
    if state == "Reader retrying":
        return Signal("Retrying", detail, "warn")
    if state.startswith(("Reading ", "Bag 1/", "Bag 2/")):
        return Signal("Reading", state + "   ·   " + detail)
    if state.startswith("Held · ") or state.endswith((" held", "· hold")):
        return Signal("Held", state + "   ·   " + detail, "warn")
    if state == "Audit open" or (state == "Away" and not desk.get("audit")):
        return Signal("Paused", state + "   ·   " + detail)
    if desk.get("audit") or state.startswith(("Check ", "Held ", "Review",
                                            "Move cursor", "Covered", "Open inventory", "Bag unclear")):
        return Signal("Review", state + "   ·   " + detail, "warn")
    if last and not session_id:
        return Signal("Unlinked", detail + "   ·   Session unverified", "warn")
    if not last or data.get("session") != session_id or data.get("session_ex") is None:
        return Signal("Waiting", state + "   ·   Open the currency tab and inventory", "warn")
    if data.get("held") and data.get("priced") != data["held"]:
        return Signal("Prices", f"{data.get('priced') or 0}/{data['held']} priced   ·   {detail}", "warn")
    return Signal("Estimate" if data.get("estimated") else "Watching", state + "   ·   " + detail, "ok")


def archive(path=ROOT / "nas/inbox/automation/status.json"):
    data = load(path)
    try:
        now = time.time()
        elapsed = now - datetime.fromisoformat(data["finished"]).timestamp()
        detail = "Desktop sync " + age(elapsed)
        if data.get("error") or data.get("errors"):
            return Signal("Check", str(data.get("errors") or data["error"]), "warn")
        oldest = data.get("oldest")
        if not 0 <= elapsed <= 900 or (oldest and now - datetime.fromisoformat(oldest).timestamp() > 1200):
            return Signal("Late", detail + "   ·   Check archive automation", "warn")
        if data.get("pending"):
            return Signal("Pending", f"{data['pending']} awaiting receipt   ·   {detail}")
        return Signal("Synced", detail, "ok")
    except (KeyError, ValueError, TypeError, OverflowError):
        return Signal("Unknown", "No desktop sync report")


def laptop(shared, league):
    """Off the UI thread, only when the active desk cannot supply its own check."""
    try:
        if not shared.is_dir():
            return Signal("Offline", "Laptop share unavailable", "bad")
        scan_protocol.ready(shared, league)
        return Signal("Ready", "Heartbeat current   ·   Queue clear", "ok")
    except scan_protocol.Pending:
        return Signal("Busy", "Previous scan or captures pending", "warn")
    except scan_protocol.Offline:
        return Signal("Offline", "Check laptop OCR and both clocks", "bad")
    except (OSError, ValueError, AttributeError, TypeError):
        return Signal("Check", "Cannot verify shared files", "warn")


def desk_ocr(view):
    block = view.get("block", "")
    if block.startswith("Shared files slow"):
        return Signal("Delayed", block, "warn")
    if block.startswith("Check shared"):
        return Signal("Unknown", block, "bad")
    if block.startswith("OCR offline"):
        return Signal("Offline", block, "bad")
    if block.startswith(("Checking", "Check pending")):
        return Signal("Checking" if block.startswith("Checking") else "Pending", block, "warn")
    if view.get("capture") or view.get("progress"):
        return Signal("Busy", view.get("progress") or "Capturing")
    if block:
        return Signal("Review", block, "warn")
    return Signal("Ready", "Arbitrage Alert verified the OCR heartbeat and queue", "ok")


def desktop(state, gold, wallet, display, desk):
    if state.phase == "Unknown":
        return Signal("Unknown", level="warn")
    if state.phase in ("Idle", "Waiting", "Finishing", "Starting"):
        return Signal(state.phase)
    if not state.recorder or not state.scanner or not display or not desk:
        return Signal("Separate" if state.phase == "Separate" else "Check", level="warn")
    if any(s.level in ("bad", "warn") for s in (gold, wallet)):
        return Signal("Check", level="warn")
    return Signal("Separate" if state.phase == "Separate" else "Tracking", level="ok")
