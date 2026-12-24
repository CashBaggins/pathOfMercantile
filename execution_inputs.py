"""Read-only decision sources for the private shadow. No live share or screenshot reads."""
import csv
from collections import defaultdict
from datetime import datetime, timezone
import json

from execution_evidence import elapsed, key, pack, utc
from execution_sources import import_book


def snapshot(plans, alert):
    """Preserve only the linked discovery, before the refresh. Never rerun selection."""
    plan = alert.get("plan") or {}
    stem = f"{alert['session']}-{alert['scan_id']}"
    path = plans / f"{stem}.input.json"
    inputs = discovery = None
    if path.is_file():
        data = json.loads(path.read_bytes())
        request = data.get("request") or {}
        if (
            request.get("mode") == plan.get("mode")
            and request.get("previous") == plan.get("previous")
            and request.get("selected") == plan.get("selected")
        ):
            inputs = data
    n = plan.get("previous")
    if plan.get("mode") == "refresh" and isinstance(n, int) and n < alert["scan_id"]:
        path = plans / f"{alert['session']}-{n}.result.json"
        if path.is_file():
            data = json.loads(path.read_bytes())
            origin = data.get("plan") or {}
            if (
                data["session"] == alert["session"]
                and data["scan_id"] == n
                and utc(data["timestamp"]) < utc(alert["timestamp"])
                and origin.get("mode") == "discovery"
                and plan.get("selected") in origin.get("candidates", [])
            ):
                discovery = data
    return dict(inputs=inputs, discovery=discovery)


def index_books(path):
    by_scan = defaultdict(list)
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                by_scan[row["scan_id"]].append(row)
    return by_scan


def attach_books(j, aid, alert, index):
    """An exact oldest timestamp and an unambiguous scan window are mandatory."""
    oldest = alert.get("oldest_utc")
    if not oldest:
        return []
    lo = utc(oldest)
    hi = utc(alert.get("scan_timestamp", alert["timestamp"]))
    rows = index.get(str(alert["scan_id"]), [])
    lots = {}
    first = None
    for row in rows:
        stamp = datetime.fromisoformat(row["timestamp_utc"])
        at = utc((stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat())
        if not lo <= at <= hi:
            return []
        first = min(first or at, at)
        meta = {k: row[k] for k in ("lot_id", "timestamp_utc", "currency_have", "currency_want")}
        if lots.setdefault(row["lot_id"], meta) != meta:
            return []
    if first != lo:
        return []
    ids = []
    for lot, meta in lots.items():
        meta.update(session=alert["session"], scan_id=alert["scan_id"])
        ids.append(import_book(j, aid, meta, None, key("scan", meta), source_rows=rows))
    return ids


def editor_sample(profile, session, when):
    """The producer controls eligibility. Discard races with its atomic replacement."""
    from order_cards import editor_feed

    row = editor_feed.latest(profile, session, when=when)
    if not row or not row.get("ready"):
        return None
    checked = editor_feed.check_args(profile, session, when=when)
    if (
        not checked
        or row != editor_feed.latest(profile, session, when=when)
        or checked["observed"] != row["observed"]
        or checked["displayed_rate"] != row.get("displayed_rate")
        or not row.get("digest")
        or not row.get("confirmed_since")
        or elapsed(utc(row["confirmed_since"]), utc(row["at"])) < 0.4
    ):
        return None
    return row


class EditorSamples:
    """Short, durable handoff to the normal five-second journal drain."""

    def __init__(self, profile, db):
        self.profile = profile
        self.health = profile / "live" / "merchant" / "health.json"
        self.db = db
        self.session = self.stamp = None
        self.errors = 0
        self.accepted = 0
        db.execute(
            "CREATE TABLE IF NOT EXISTS stable_edits(at TEXT,session TEXT,digest TEXT,body TEXT,PRIMARY KEY(at,session,digest))"
        )

    def poll(self, when):
        try:
            if not self.health.is_file():
                return
            stamp = self.health.stat().st_mtime_ns
            if stamp != self.stamp:
                data = json.loads(self.health.read_bytes())
                self.session = data.get("gold")
                self.stamp = stamp
            if not self.session:
                return
            from order_cards import editor_feed

            path = editor_feed.path_for(self.profile)
            if not path.is_file():
                return
            version = (self.session, path.stat().st_mtime_ns)
            if version == getattr(self, "version", None):
                return
            row = editor_sample(self.profile, self.session, when)
            self.version = version
            if row:
                self.store(row)
        except Exception:
            # No editor comparison may block ingestion of actual receipts.
            self.errors += 1

    def store(self, row):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO stable_edits VALUES(?,?,?,?)",
                (utc(row["at"]), row["session"], row["digest"], pack(row)),
            )
        self.accepted += 1

    def link(self, j, aid, start, now):
        for at, session, digest, body in self.db.execute(
            "SELECT * FROM stable_edits WHERE at BETWEEN ? AND ? ORDER BY at", (start, now)
        ):
            j.observe(aid, "editor", at, "editor_feed", key(session, at, digest), json.loads(body))
