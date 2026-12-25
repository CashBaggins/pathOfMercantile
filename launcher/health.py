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


def recorder(profile):
    path = profile / "observations.sqlite3"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.04)) as db:
            row = db.execute("""
                SELECT id, seen, ended, last_read FROM gold_sessions ORDER BY start DESC LIMIT 1
            """).fetchone()
            if not row or row[2] is not None:
                return Signal("Starting", "Waiting for the session record", "warn"), ""
            now = time.time()
            if not 0 <= now - row[1] <= 4:
                return Signal("No signal", "Recorder heartbeat overdue", "bad"), ""
            read = "Last gold read " + age(now - row[3]) if row[3] else "Awaiting first gold read"
            return Signal("Tracking", read, "ok"), row[0]
    except (OSError, sqlite3.Error, TypeError):
        return Signal("Unverified", "Session database unavailable", "warn"), ""


def wallet(league, session_id, desk):
    try:
        feed = CurrencyFeed(league)
        with closing(feed.buffer):
            return wallet_signal(feed.read(), session_id, desk)
    except (OSError, TypeError, ValueError):
        return Signal("Unknown", "Currency signal unavailable", "warn")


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
    if state == "Audit open" or (state == "Away" and not desk.get("audit")):
        return Signal("Paused", state + "   ·   " + detail)
    if desk.get("audit") or state.startswith(("Check ", "Held ", "Review",
                                            "Move cursor", "Covered", "Open inventory", "Bag unclear")):
        return Signal("Review", state + "   ·   " + detail, "warn")
    if not last or not session_id or data.get("session") != session_id or data.get("session_ex") is None:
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
    if block.startswith(("OCR offline", "Check shared")):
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
