"""Read-only, ephemeral evidence for the currently displayed exchange quote."""
from contextlib import closing
from datetime import datetime
import sqlite3
from threading import Event, Thread
import time

import desk_journal
import desk_assessment
import execution_evidence
import execution_options
from trade_gold import HEARTBEAT_TTL


def attempt(profile, record):
    """Use the journal's full alert identity, never just the scan number."""
    if not desk_assessment.official(record) or not record.get("scan_id"):
        return None
    scope = execution_evidence.key("local", str(profile.resolve()).casefold())
    return execution_evidence.identity(scope, record)


def activity(desk, now):
    """No evidence from another attempt or recorder can move this display forward."""
    if not desk.attempt_key:
        return None
    matches = [v for v in desk.journal if v.get("attempt_id") == desk.attempt_key]
    if not matches:
        return None
    v = matches[0]
    gold = (desk.record.get("gold_read") or {}).get("session")
    if (
        len(matches) != 1
        or not desk_journal.current(desk.health, now, gold)
        or v.get("scan") != desk.record.get("scan_id")
        or not gold
        or v.get("sessions") != [gold]
        or not v.get("orders")
    ):
        return {"status": "review"}
    status = v.get("status")
    if status == "reconciled":
        if v.get("confidence") == "corroborated" and v.get("totals"):
            return v
    elif status == "route_observed" and v.get("confidence") == "interrupted":
        return {"status": "route_observed"}
    elif v.get("confidence") == "observed":
        return v
    return {"status": "review"}


def showing_orders(desk):
    return (
        desk.view == "main"
        and not desk.progress
        and desk.edit is None
        and desk.picker is None
        and desk_assessment.official(desk.record)
        and (desk.choice is not None or (desk.saved or {}).get("Status") == "Pending")
        and (desk.record.get("plan") or {}).get("mode") == "refresh"
    )


def editor_key(desk):
    if showing_orders(desk) and desk_assessment.fresh(desk.record) and not desk.plans.reference_only(desk.attempt_key):
        r = desk.record
        session = (r.get("gold_read") or {}).get("session")
        if session:
            return (r["session"], r["scan_id"], r["timestamp"], session, desk.leg)


def read_editor(profile, session):
    from order_cards import editor_feed

    sample = editor_feed.read_comparison(profile, session)
    if not sample:
        return None
    row, args, valid = sample
    stamp = datetime.fromisoformat(row["at"]).timestamp()
    uri = (profile / "observations.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.025)) as db:
        current = db.execute(
            "SELECT id, start, seen, ended FROM gold_sessions " "ORDER BY start DESC, rowid DESC LIMIT 1"
        ).fetchone()
    if (
        not current
        or current[0] != session
        or current[3] is not None
        or stamp < current[1]
        or not 0 <= time.time() - current[2] <= HEARTBEAT_TTL
        or not valid()  # The producer can revoke while this worker is in SQLite.
    ):
        return None
    return stamp, stamp + editor_feed.LIFETIME, valid, args


class EditorPoll:
    """One local worker. No polling the share, Tk calls, writes or input from this thread."""

    def __init__(self, profile):
        self.profile = profile
        self.request = self.response = None
        self.stop = Event()
        self.thread = None

    def select(self, key):
        previous = self.request
        if (previous and previous[0]) != key:
            self.request = (key, time.time()) if key else None
            self.response = None
        if key and self.thread is None:
            self.thread = Thread(target=self.run, daemon=True)
            self.thread.start()

    def run(self):
        while not self.stop.is_set():
            req = self.request
            if req:
                try:
                    result = read_editor(self.profile, req[0][3])
                except Exception:  # Optional recognition must fail closed, including import errors.
                    result = None
                if req is self.request:
                    self.response = (req, result)
            self.stop.wait(0.125)


def compare(desk, now):
    """Match a unique directed pair without changing the user's selected step."""
    feed = desk.editor_feed
    response = feed.response if feed else None
    if not response:
        return None
    req, sample = response
    if not sample or req is not feed.request or req[0] != editor_key(desk):
        return None
    stamp, deadline, valid, args = sample
    # The worker already opened the marker. Recheck its byte at paint time,
    # even between reads, without touching the file or renewing the deadline.
    if not req[1] <= stamp <= now <= deadline - 0.1 or not valid():
        return None
    orders = desk.record["best_loop"]["orders"]
    actual = args["observed"]
    same = [i for i, o in enumerate(orders) if (o["give"], o["take"]) == (actual["give"], actual["take"])]
    if len(same) > 1:
        return {"ambiguous": True}
    i = same[0] if same else desk.leg
    if not 0 <= i < len(orders):
        return None
    return dict(step=i, actual=actual, **execution_options.editor_check(orders[i], **args))
