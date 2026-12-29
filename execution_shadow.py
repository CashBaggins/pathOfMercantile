"""One private, local reader for the combined session. No game, GUI or ledger writes."""
from datetime import datetime, timedelta, timezone
from contextlib import closing, contextmanager
import csv
import json
import os
import sqlite3
from pathlib import Path
import threading
import time

from execution_evidence import Journal, elapsed, key, pack, utc
from execution_lifecycle import interpret, conflicts, dispute, review_evidence
from execution_routes import import_decisions
from execution_sources import import_panel, import_starting_checks, import_telemetry, import_wallet, wallet_tip
import execution_inputs as inputs
import execution_performance as measured
import execution_competition
import execution_health
import execution_assertions
import execution_pending
import order_notice as notice


def clock():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def shifted(at, delta):
    return (datetime.fromisoformat(at) + timedelta(seconds=delta)).isoformat(timespec="microseconds")


def folder(profile):
    from ascan_settings import PROFILE

    profile = Path(profile).resolve()
    if profile == PROFILE.resolve():
        return Path(profile.anchor) / "Mercantile-private" / profile.name / "execution"
    return profile / "live" / "execution-shadow"


def write(path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(data, encoding="utf-8")
    os.replace(temp, path)


@contextmanager
def _receipt(db):
    """Isolate a source failure inside the journal's single intake transaction."""
    if not db.in_transaction:
        raise sqlite3.OperationalError("Journal intake transaction lost")
    db.execute("SAVEPOINT receipt")
    try:
        yield
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK TO receipt")
            db.execute("RELEASE receipt")
        raise
    else:
        db.execute("RELEASE receipt")


def _startup(root, start):
    """Lease holder only. Report actual progress, never inherited coverage."""
    last = None

    def progress(phase, **details):
        nonlocal last
        now = time.monotonic()
        if last is not None and now - last < 5:
            return
        last = now
        report = execution_health.heartbeat(clock(), start, "starting")
        try:
            write(root / "health.json", json.dumps(dict(report, phase=phase, **details)))
        except OSError:
            pass  # A busy status file must not prevent recovery.

    progress("opening")
    return progress


def duration(seconds):
    if seconds is None:
        return "open"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, s = divmod(round(seconds), 60)
    return f"{minutes}m {s:02}s"


def interval(pair):
    if not pair:
        return "—"
    lo, hi = pair
    if hi is None:
        return f"≥ {duration(lo)}"
    if hi - lo <= 1:
        return f"≈ {duration(hi)}"
    return f"{duration(lo)} – {duration(hi)}"


def amounts(amounts):
    return ", ".join(f"{n:+,} {c}" for c, n in amounts.items())


def _import_events(j, aid, start, events, cursor):
    for e in events:
        at, packet = utc(e["at"]), e["packet"]
        if e["seq"] != cursor + 1:
            j.observe(
                aid,
                "gap",
                at,
                "exchange_spool",
                f"lost/{aid}/{cursor}/{e['seq']}",
                dict(reason="expired", first=cursor + 1, last=e["seq"] - 1),
            )
        cursor = e["seq"]
        if at < shifted(start, -10):
            continue
        if e["kind"] == "panel":
            if e["session"] != packet["session"] or utc(packet["at"]) != at:
                raise ValueError("Spool identity mismatch")
            import_panel(j, [aid], packet)
        elif e["kind"] == "gap":
            j.observe(aid, "gap", at, "exchange_spool", f"{e['session']}/{cursor}", packet)
        else:
            raise ValueError("Unknown capture event")
    return cursor


def _evidence_cutoff(view, now):
    bounds = view.get("bounds") or (view.get("support") or {}).get("wallet")
    if bounds:
        return bounds.get("end", now)
    # A later decode cannot change an earlier display-only comparison.
    # Keep the open horizon for outstanding orders and explicit selections.
    window = view.get("observed_sequence")
    if window and window.get("route_check") and not view["orders"] and not view["route"]["selection"]:
        return window["wallet"]["end"]
    return now


FINAL_STATUSES = {"Verified", "Matched", "Confirmed"}


def _official_amounts(row):
    net = json.loads(row["ActualNet"])
    if not isinstance(net, dict) or any(not isinstance(n, int) or isinstance(n, bool) for n in net.values()):
        raise ValueError("Invalid official quantities")
    gross, credit = int(row["Charged"]), int(row["Refunded"])
    if gross < 0 or credit < 0 or (row.get("ActualGold") not in (None, "")
                                   and int(row["ActualGold"]) != gross - credit):
        raise ValueError("Inconsistent official fees")
    return net, gross, credit


def _complete_gold(row, gross, credit):
    """Can this owner's new evidence rule out a previously shared movement?"""
    evidence = json.loads(row["Evidence"])
    amounts, seen = [], set()
    for movement in evidence["gold"]:
        amount = movement["net"]
        if not isinstance(amount, int) or isinstance(amount, bool):
            return False
        if not amount:
            continue
        segment = movement["segment"]
        if not isinstance(segment, str) or not segment.strip() or segment == "wallet":
            return False
        receipt = segment, utc(movement["observed_utc"])
        if receipt in seen:
            return False
        seen.add(receipt)
        amounts.append(amount)

    # A surviving refund cannot stand in for a missing debit (or vice versa).
    # Legacy rows may lack a fee list. Keep both sides of the total distinct.
    if "fees" in evidence:
        fees = evidence["fees"]
        if (
            not isinstance(fees, list)
            or any(not isinstance(n, int) or isinstance(n, bool) for n in fees)
            or sorted(fees) != sorted(amounts)
        ):
            return False
    return (-sum(n for n in amounts if n < 0), sum(n for n in amounts if n > 0)) == (gross, credit)


def _comparable_owner(rows, needs):
    """A partial or malformed competing row cannot retract its previous claim."""
    if len(rows) != 1 or rows[0].get("Status") not in FINAL_STATUSES:
        return False
    try:
        row = rows[0]
        _, gross, credit = _official_amounts(row)
        if "gold" in needs and not _complete_gold(row, gross, credit):
            return False
        alert = json.loads(row["Prediction"])
        return (str(alert["scan_id"]), alert["session"], alert["timestamp"]) == (
            row["ScanID"], row["Session"], row["AlertUTC"]
        )
    except (KeyError, ValueError, TypeError):
        return False


def _compare_official(rows, alert, receipt):
    """True agrees, False conflicts or invalid official data, None cannot compare yet."""
    try:
        row = rows[0]
        if len(rows) != 1 or json.loads(row["Prediction"]) != alert:
            return "Conflicting Log Trade identity · review", False
        status = row["Status"]
        if status not in FINAL_STATUSES or not receipt:
            return status, None
        net, gross, credit = _official_amounts(row)
        if (any(net.get(k, 0) != receipt["net"].get(k, 0) for k in net.keys() | receipt["net"].keys())
                or gross != receipt["gross"] or credit != receipt["credits"]):
            return status + " · amounts disagree", False
        return status, True
    except (KeyError, ValueError, TypeError):
        return "Log Trade totals unavailable · review", False


def _shared_receipts(disputes, identity, receipts, index, claims, coverage, comparable, agrees):
    """Retain each adverse owner until correction, or reassignment of those exact receipts."""
    current = {}
    for origin, at in receipts:
        kind = "wallet" if origin == "wallet" else "gold"
        for owner in claims.get((origin, at), ()):
            current.setdefault(owner, set()).add(kind + "/" + key(origin, at))
    assigned = current.pop(identity, set())
    if comparable:
        for owner, keys in list(disputes.items()):
            if owner == "own":
                continue
            needs = {k.split("/", 1)[0] for k in keys}
            corrected = needs <= coverage.get(owner, set()) and _comparable_owner(
                index.get(owner, ()), needs
            )
            if corrected or (agrees and set(keys) <= assigned):
                disputes.pop(owner)

    for owner, keys in current.items():
        disputes[owner] = sorted(set(disputes.get(owner, ())) | keys)
    return bool(current)


def _has_claims(view):
    return bool(
        view.get("totals")
        or view.get("exchange_only")
        or review_evidence(view)
        or (view.get("support") or {}).get("claims")
        or (view.get("collection") or {}).get("claims")
    )


def digest(view):
    # Keep the transitions and the latest observations, without storing identical reports every poll.
    return key(
        view["status"],
        view["confidence"],
        view["issues"],
        view.get("totals"),
        view.get("route"),
        view.get("unlinked_debits"),
        view.get("user_completion"),
        view.get("account_observations"),
        view.get("unassigned_cards"),
        view.get("later_sightings"),
        view.get("unassigned_wallet"),
        view.get("interim_wallet"),
        view.get("support"),
        review_evidence(view),
        view.get("collection"),
        view.get("competing_attempts"),
        [
            (o["order_id"], o["state"], len(o["partials"]), len(o["pickups"]), o.get("credit_proof"))
            for o in view["orders"]
        ],
    )


class Shadow:
    def __init__(self, profile, *, now=None, stream=None):
        self.profile = Path(profile)
        self.live = self.profile / "live"
        self.declarations = execution_assertions.Snapshot(self.profile)
        self.root = folder(profile)
        self.root.mkdir(parents=True, exist_ok=True)
        self.start = now or clock()
        self.startup = None
        self.cooperative = False
        self.first_poll = None
        self.stream = stream
        self.j = Journal(self.root / "journal.sqlite3")
        db = self.j.db
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        # Only this private connection. Watched attempts share readings whose
        # hash index otherwise churns the default ~2 MiB SQLite page cache.
        db.execute("PRAGMA cache_size=-32768")
        db.executescript(
            """
          BEGIN;
          -- The unique (attempt, reading) key is in hash order. Index the
          -- replay cursor (attempt, implicit rowid) to stream just its suffix
          -- without sorting entire reading bodies on cold start.
          CREATE INDEX IF NOT EXISTS links_by_attempt ON links(attempt);
          CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, value TEXT);
          CREATE TABLE IF NOT EXISTS runs(
            started TEXT PRIMARY KEY, stopped TEXT, last_sequence INTEGER);
          CREATE TABLE IF NOT EXISTS queue(seq INTEGER PRIMARY KEY, at TEXT, payload TEXT);
          CREATE TABLE IF NOT EXISTS consumer(
            attempt TEXT PRIMARY KEY REFERENCES attempts, cursor INTEGER, through TEXT, dirty INTEGER);
          CREATE TABLE IF NOT EXISTS telemetry(
            attempt TEXT PRIMARY KEY REFERENCES attempts, committed TEXT);
          CREATE TABLE IF NOT EXISTS latest(
            attempt TEXT PRIMARY KEY REFERENCES attempts, result TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS changes(
            attempt TEXT REFERENCES attempts, at TEXT, body TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS decisions(
            attempt TEXT PRIMARY KEY REFERENCES attempts, body TEXT NOT NULL);
          COMMIT;
        """
        )
        with db:
            db.execute("INSERT OR IGNORE INTO settings VALUES('since',?)", (shifted(self.start, -300),))
            db.execute("INSERT OR IGNORE INTO runs(started) VALUES(?)", (self.start,))
        self.since = db.execute("SELECT value FROM settings WHERE k='since'").fetchone()[0]
        self.scope = key("local", str(self.profile.resolve()).casefold())
        self.seen = {}
        self.errors = []
        self.last_render = None
        self.previous_holds = None
        self.health = {}
        self.ledger_version = None
        self.wallet_version = None
        self.cache = {}
        self.starting_checks = set()
        self.written = {}
        self.editor = inputs.EditorSamples(self.profile, db)
        self.book_version = None
        self.book_index = {}
        self.refresh = set()
        self.channel = notice.channel(profile)
        self.admissions = set()
        self.last_admissions = set()
        self.published = {}
        saved = db.execute("SELECT value FROM settings WHERE k='pending_intake'").fetchone()
        self.interrupted = {tuple(item) for item in json.loads(saved[0])} if saved else set()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.j.db.close()
        if self.channel is not None:
            self.channel.close()

    def _discover(self, now):
        cache = self.root / "books.csv"
        if cache.is_file() and self.book_version != cache.stat().st_mtime_ns:
            try:
                version = cache.stat().st_mtime_ns
                self.book_index = inputs.index_books(cache)
                self.book_version = version
                self.seen.clear()
            except Exception as exc:
                self.errors.append(f"Market cache: {exc}")
        for path in (self.live / "plans").glob("*.result.json"):
            # The lookback limits initial discovery of unselected files only.
            intent = path.with_suffix("").with_suffix(".intent")
            stamp = (path.stat().st_mtime_ns, intent.is_dir())
            if self.seen.get(path) == stamp:
                continue
            try:
                alert = json.loads(path.read_text(encoding="utf-8-sig"))
                if (
                    not alert.get("profitable")
                    or not alert.get("best_loop")
                    or "execution_schedule" in alert
                ):
                    self.seen[path] = stamp
                    continue
                at = utc(alert["timestamp"])
                if at > now:
                    continue
                if at >= self.since or stamp[1]:
                    if path.name != f"{alert['session']}-{alert['scan_id']}.result.json":
                        raise ValueError("Unexpected plan identity")
                    aid = self.j.start(self.scope, alert)
                    with self.j.db:
                        self.j.db.execute("INSERT OR IGNORE INTO consumer VALUES(?,NULL,NULL,1)", (aid,))
                    self._decision(aid, alert)
                self.seen[path] = stamp
            except Exception as exc:
                self.errors.append(f"{path.name}: {exc}")

    def _decision(self, aid, alert):
        db = self.j.db
        saved = db.execute("SELECT body FROM decisions WHERE attempt=?", (aid,)).fetchone()
        source = json.loads(saved[0]) if saved else inputs.snapshot(self.live / "plans", alert)
        if saved and source.get("books"):
            return
        with db:
            db.execute("BEGIN")
            ids = inputs.attach_books(self.j, aid, alert, self.book_index)
            if not saved or ids:
                source["books"] = ids
                db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?)", (aid, pack(source)))
                self.refresh.add(aid)

    def _prediction(self, aid, alert):
        db = self.j.db
        saved = db.execute("SELECT body FROM decisions WHERE attempt=?", (aid,)).fetchone()
        source = json.loads(saved[0]) if saved else {}
        books = [
            json.loads(db.execute("SELECT body FROM readings WHERE id=?", (rid,)).fetchone()[0])
            for rid in source.pop("books", [])
        ]
        return measured.decision(alert, books=books, **source), books

    def summaries(self):
        return {a: json.loads(v) for a, v in self.j.db.execute("SELECT attempt,result FROM latest")}

    def _withdraw(self, attempts):
        """Revoke only affected *old* report credits before replacing latest.

        A crash between SQLite and JSON must not leave yesterday's earnings
        for a known pending attempt. Never introduce a credit on this path.
        """
        if not attempts:
            return
        path = self.root / "cohort.json"
        self.last_render = None
        try:
            rows = json.loads(path.read_bytes())["opportunities"]
            changed = False
            for row in rows:
                if row["attempt_id"] in attempts and row.get("earnings"):
                    row.update(earnings=None, marked_div=None, net_gold=None, status="review",
                               category="attempt_unresolved", confidence="pending")
                    changed = True
            if changed:
                write(path, json.dumps(measured.aggregate(rows), ensure_ascii=False, indent=2))
            for aid in attempts:
                self.published.pop(aid, None)
        except FileNotFoundError:
            pass
        except (OSError, TypeError, ValueError, KeyError) as exc:
            self.errors.append(f"Previous earnings export: {exc}")

    def _protect(self):
        """Make new witnesses recoverable before fallible feed and projection work."""
        fresh = self.admissions - self.last_admissions - self.interrupted
        db = self.j.db
        if not fresh or not db.execute("SELECT 1 FROM consumer LIMIT 1").fetchone():
            return
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('pending_intake',?)",
                       (pack(sorted(self.admissions)),))
        self.interrupted = self.admissions.copy()
        affected = set()
        for aid, view in self.published.items():
            hits = execution_pending.in_window(fresh, view, _evidence_cutoff(view, self.health["at"]))
            if hits:
                linked = execution_pending.linked_sessions(view, self.j._attempt(aid)[1], self.cache.get(aid))
                if not linked or any(sid in linked for sid, _, _ in hits):
                    affected.add(aid)
        self._withdraw(affected)

    def _stage(self, report=None):
        """Acknowledge only durable, complete packets. Older attempts consume from their own cursor."""
        from order_cards.archive import spool_path, read_events, readonly

        if report is None:
            report = self.health
        stream = self.stream or spool_path(self.profile)
        status = self.live / "merchant" / "health.json"
        recorder = None
        if status.is_file():
            try:
                source = json.loads(status.read_text(encoding="utf-8-sig"))
                if not isinstance(source, dict):
                    raise ValueError("Invalid recorder health")
                recorder = source.get("gold")
                report.update(observer=source.get("exchange"), observer_reported=source.get("t"),
                              observer_recorder=recorder)
            except (OSError, ValueError):
                report["observer"] = "health unreadable"
        db = self.j.db
        # Snapshot admissions before reading SQLite. An ack can only remove
        # an item after durable publication. Neither signal advances a cursor.
        self.admissions.update(execution_pending.witnesses(self.channel, report.get("observer"), recorder))
        self._protect()
        position = db.execute("SELECT value FROM settings WHERE k='sequence'").fetchone()
        cursor = int(position[0]) if position else 0
        report.update(last_sequence=cursor, capture="no capture database")
        exists = stream.is_file()
        events = read_events(stream, after=cursor, limit=512) if exists else []
        with db:
            for event in events:
                if event["seq"] <= cursor:
                    raise ValueError("Non-increasing exchange cursor")
                if event["seq"] != cursor + 1:
                    db.execute("INSERT OR REPLACE INTO settings VALUES('lost_before',?)", (event["at"],))
                db.execute(
                    "INSERT INTO queue VALUES(?,?,?)", (event["seq"], utc(event["at"]), pack(event))
                )
                cursor = event["seq"]
            if events:
                db.execute("INSERT OR REPLACE INTO settings VALUES('sequence',?)", (str(cursor),))
        if not exists:
            return
        last = db.execute("SELECT at FROM queue ORDER BY seq DESC LIMIT 1").fetchone()
        with closing(readonly(stream)) as feed:
            head = feed.execute(
                "SELECT seq,at,body IS NULL,session FROM events WHERE seq>? ORDER BY seq LIMIT 1", (cursor,)
            ).fetchone()
        report.update(
            last_sequence=cursor,
            capture="available",
            last_packet_utc=last[0] if last else None,
            backlog=len(events) == 512 or bool(head and not head[2]),
            decode_pending_utc=utc(head[1]) if head and head[2] else None,
            decode_session=head[3] if head and head[2] else None,
        )
        loss = db.execute("SELECT value FROM settings WHERE k='lost_before'").fetchone()
        if loss:
            report["expired_before"] = loss[0]

    def _inputs(self, aid, alert, cursor, committed, now, batch):
        db = self.j.db
        start = utc(alert.get("scan_timestamp", alert["timestamp"]))
        # Feed service can append during a catch-up pass. All consumers in
        # this pass see the same prefix, including after an early commit.
        events = [
            json.loads(x[0])
            for x in db.execute(
                "SELECT payload FROM queue WHERE seq>? AND seq<=coalesce(?,seq) "
                "ORDER BY seq LIMIT 512",
                (cursor or 0, self.health.get("last_sequence")),
            )
        ]
        if events:
            if cursor is None:
                cursor = events[0]["seq"] - 1
                loss = self.health.get("expired_before")
                if loss and utc(loss) >= start:
                    self.j.observe(
                        aid,
                        "gap",
                        loss,
                        "exchange_spool",
                        f"expired/{aid}/{loss}",
                        dict(reason="expired"),
                    )
            with _receipt(db):
                cursor = _import_events(self.j, aid, start, events, cursor)
                db.execute("UPDATE consumer SET cursor=?,dirty=1 WHERE attempt=?", (cursor, aid))
            if len(events) == 512:
                self.health["backlog"] = True
        try:
            with _receipt(db):
                self.editor.link(self.j, aid, utc(alert["timestamp"]), now)
                import_wallet(self.j, aid, self.live / "wealth_log.csv", now, batch)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.errors.append(f"Wallet {alert['scan_id']}: {exc}")
        snapshot = self.profile / "observations.sqlite3"
        # A busy recorder must not roll back independently saved wallet rows.
        # Retry the small lookback separately and keep the forward cursor intact.
        if aid not in self.starting_checks or aid not in self.cache:
            try:
                with _receipt(db):
                    import_starting_checks(self.j, aid, snapshot, start)
                self.starting_checks.add(aid)
            except (OSError, ValueError, sqlite3.Error) as exc:
                if not db.in_transaction:
                    raise
                self.starting_checks.discard(aid)
                self.errors.append(f"Starting wallet {alert['scan_id']}: {exc}")
        # 'through' is a polling clock. Resume at the recorder checkpoint
        # even after a long stall, crash, or upgrade from a wall-clock cursor.
        lower = max(start, shifted(committed, -30)) if committed else start
        if lower < now:
            try:
                with _receipt(db):
                    point = import_telemetry(self.j, aid, snapshot, lower, now, batch)
                    if point and (not committed or point > committed):
                        db.execute("INSERT OR REPLACE INTO telemetry VALUES(?,?)", (aid, point))
                        committed = point
            except (OSError, ValueError, sqlite3.Error) as exc:
                if not db.in_transaction:
                    raise
                self.errors.append(f"Recorder {alert['scan_id']}: {exc}")
        db.execute("UPDATE consumer SET through=?,dirty=1 WHERE attempt=?", (now, aid))
        return committed

    def _service_feed(self, phase):
        """Between pages or committed consumers, never inside a transaction."""
        now = time.monotonic()
        if now >= self._next_stage:
            # A new packet belongs to the *next* intake. Do not advance an
            # attempt cursor or overwrite the poll's original coverage clocks.
            staged = {}
            try:
                self._stage(staged)
            except Exception as exc:
                self.errors.append(f"Order feed: {exc}")
                staged["capture"] = "unavailable"
            self._next_stage = time.monotonic() + (0.25 if staged.get("backlog") else 5)
            if staged.get("capture") == "available":
                self.health["staged_sequence"] = staged["last_sequence"]
            boundary = ("capture", "last_sequence", "decode_pending_utc")
            if staged.get("backlog") or any(staged.get(k) != self.health.get(k) for k in boundary):
                self.health["backlog"] = True
        if time.monotonic() >= self._next_editor:
            self.editor.poll(datetime.now(timezone.utc))
            self._next_editor = time.monotonic() + 0.15
        if self.startup:
            self.startup(
                phase,
                poll_started=self.health["at"],
                replay_rows=self.health["replay_rows"],
                staged_sequence=self.health.get("staged_sequence", self.health.get("last_sequence")),
            )

    def _history(self, aid, position):
        # Yield by both link count and elapsed time. Close each cursor before
        # servicing the editor and durable spool. Only the owner inserts links,
        # and staging packets does not link them to any attempt.
        page = 256
        query = (
            "SELECT links.rowid,body FROM links JOIN readings ON id=reading "
            "WHERE attempt=? AND links.rowid>? ORDER BY links.rowid LIMIT ?"
        )
        while True:
            count = 0
            with closing(self.j.db.execute(query, (aid, position, page))) as rows:
                for position, body in rows:
                    count += 1
                    yield position, body
                    if self.cooperative:
                        self.health["replay_rows"] += 1
                        if time.monotonic() >= self._next_editor:
                            break
                else:
                    if count < page:
                        return
            if self.cooperative:
                self._service_feed("replaying")

    def _project(self, aid, now):
        # An in-progress gold interval can be extended by the next recorder
        # commit. Keep all raw versions and reduce only the longest revision.
        alert = self.j._attempt(aid)[1]
        scan = utc(alert.get("scan_timestamp", alert["timestamp"]))
        position, context, readings = self.cache.get(aid, (0, {}, []))
        for rowid, body in self._history(aid, position):
            position = rowid
            r = json.loads(body)
            if r["kind"] == "context":
                c = r["facts"]
                k = (c["session"], c["start"])
                if k not in context or context[k]["at"] < r["at"]:
                    context[k] = r
            elif r["kind"] == "panel":
                f = r["facts"]
                # Preserve transitions without caching copies of all card payloads.
                readings.append(
                    dict(
                        r,
                        facts=dict(
                            session=f["session"],
                            empty_counter=f.get("empty_counter"),
                            visible_count=f.get("visible_count"),
                            cards=[None] * len(f["cards"]),
                        ),
                    )
                )
            elif r["kind"] == "currency_check":
                if r["at"] <= scan:
                    readings.append(r)
            elif r["kind"] in (
                "card",
                "inventory",
                "ledger",
                "gold",
                "gold_sighting",
                "inventory_point",
                "decision",
                "gap",
                "editor",
                "activity",
            ):
                readings.append(r)
        self.cache[aid] = (position, context, readings)
        view = interpret(
            dict(
                attempt_id=aid,
                forecast=alert,
                evidence=[*readings, *context.values()],
                recorder_sessions=True,
                player_activity=aid in self.declarations.states,
            ),
            now,
        )
        books = ()
        try:
            prediction, books = self._prediction(aid, alert)
            observed = measured.observations(view, [*readings, *context.values()], prediction)
            view["performance"] = measured.summarize(view, prediction, observed)
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError) as exc:
            # Optional context must never suppress a supported order or an unresolved attempt.
            view["measurement_error"] = str(exc)
        try:
            view["competition"] = execution_competition.measure(view, alert, books, context.values(), readings)
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as exc:
            view["competition_error"] = str(exc)
        return view

    def tick(self, now=None, *, final=False):
        started = time.perf_counter()
        cpu = time.thread_time()
        now = utc(now or clock())
        last_pending = self.health.get("decode_pending_utc")
        self.errors = []
        self.health = dict(
            **execution_health.heartbeat(now, self.start, "active"),
            recorder=execution_health.recorder(self.profile, now),
            backlog=False,
        )
        db = self.j.db
        self.admissions = self.interrupted.copy()
        old = self.summaries()
        declarations = self.declarations
        declarations.refresh({a: v["user_completion"] for a, v in old.items() if v.get("user_completion")})
        self.published = {
            aid: view for aid, view in old.items()
            if measured._earnings(view, view.get("performance"))
        }
        self._discover(now)
        discovered = time.perf_counter()
        try:
            self._stage()
        except Exception as exc:
            self.health["capture"] = "unavailable"
            self.errors.append(f"Order feed: {exc}")
        staged = time.perf_counter()
        self.health["replay_rows"] = 0
        self._next_editor = time.monotonic() + 0.15
        self._next_stage = time.monotonic() + (0.25 if self.health["backlog"] else 5)
        old_digests = {aid: digest(v) for aid, v in old.items()}
        updates = {}
        invalid_choices = set()
        ledger = self.live / "wealth_log.csv"
        version = ledger.stat().st_mtime_ns if ledger.is_file() else 0
        retry = set()
        consumers = db.execute(
            "SELECT consumer.*,committed FROM consumer LEFT JOIN telemetry USING(attempt)"
        ).fetchall()
        # Once per poll, before import. A racing commit can only cause an extra
        # read next time. The recorder checkpoint remains the sole resume clock.
        tip = wallet_tip(self.profile / "observations.sqlite3") if consumers else None
        scheduled = []
        # A frame captured while we poll can be ahead of this observation
        # horizon. Persist it until eligible, even if the writer disappears.
        at_intake = {p for p in self.admissions if p[1] <= now}
        additions = at_intake - self.last_admissions
        pending = self.health.get("decode_pending_utc")
        new_head = pending and pending != last_pending
        for aid, cursor, through, dirty, committed in consumers:
            if self.startup:
                self.startup("projecting")
            alert = self.j._attempt(aid)[1]
            previous = old.get(aid, {})
            try:
                with db:
                    db.execute("BEGIN")
                    if import_decisions(self.j, aid, self.live / "plans", alert, now):
                        db.execute("UPDATE consumer SET dirty=1 WHERE attempt=?", (aid,))
                        dirty = True
            except (ValueError, KeyError, TypeError, OSError) as exc:
                self.errors.append(f"Decision {alert['scan_id']}: {exc}")
                invalid_choices.add(aid)
                retry.add(aid)
                dirty = True
            witnessed = False
            if previous and (additions or new_head):
                end = _evidence_cutoff(previous, now)
                witnessed = bool(
                    (new_head and previous["alert_utc"] <= pending <= end)
                    or execution_pending.in_window(additions, previous, end)
                )
                # Even a previously final claim may need to be withheld.
                if witnessed and _has_claims(previous):
                    dirty = True
            route = previous.get("route")
            if not route:  # Migrate old projections, including previously hidden timeouts.
                dirty = True
            if previous and (
                aid in self.refresh
                or ("performance" not in previous and "measurement_error" not in previous)
            ):
                try:
                    updates[aid] = self._project(aid, through or now)
                except Exception as exc:
                    self.errors.append(f"Measurement {alert['scan_id']}: {exc}")
            if not dirty and through and committed and self.health.get("capture") == "available":
                # Allow lagging producers a drain period. It can never close a
                # choice, an outstanding order, or a recovery in progress.
                settled = (
                    route["closed_at"]
                    or route.get("evidence_end")
                    or previous.get("bounds", {}).get("end")
                )
                if not route["watch"] and settled and elapsed(settled, committed) > 90:
                    self.cache.pop(aid, None)
                    continue
                # Dormant offers have no posting, choice or conflicting proof.
                # Poll their decision inbox only. A later explicit choice
                # wakes the cursor, even after a restart. No status change.
                if (
                    previous["status"] == "awaiting_post"
                    and not route["selection"]
                    and elapsed(previous["alert_utc"], committed) > 900
                ):
                    self.cache.pop(aid, None)
                    continue
            # A quiet open attempt may still be waiting for its first pickup.
            # Apply the existing dormancy rules above before waking it.
            if not dirty and not witnessed and through:
                if (
                    not final
                    and self.ledger_version == version
                    and self.wallet_version == tip
                    and self.health.get("last_sequence", 0) <= (cursor or 0)
                    and 0 < elapsed(through, now) < 30
                ):
                    continue
            scheduled.append((aid, alert, cursor, committed))

        # The feed was staged durably first. Only this private journal participates
        # in the write transaction. Share immutable source reads for one poll,
        # isolate each failure and commit cursors with their own receipts before
        # building any projections. Never cache uncommitted link rowids.
        prepared = time.perf_counter()
        batch = {}
        ready = []
        if scheduled:
            with db:
                db.execute("BEGIN")
                for index, (aid, alert, cursor, committed) in enumerate(scheduled):
                    if self.cooperative and index and time.monotonic() >= self._next_stage:
                        # A long catch-up may span several feed polls. Keep each
                        # consumer's receipts, progress and dirty flag atomic.
                        db.commit()
                        self._service_feed("collecting")
                        db.execute("BEGIN")
                    if self.startup:
                        self.startup("collecting")
                    try:
                        count = len(self.errors)
                        self._inputs(aid, alert, cursor, committed, now, batch)
                        if len(self.errors) != count:
                            retry.add(aid)
                        ready.append((aid, alert))
                    except Exception as exc:
                        self.cache.pop(aid, None)
                        retry.add(aid)
                        self.errors.append(f"Scan {alert['scan_id']}: {exc}")
                    if not db.in_transaction:
                        # SQLite can roll back the entire transaction on I/O failure.
                        raise sqlite3.OperationalError("Journal intake transaction lost")
        reads = batch.get("reads", 0)
        recorder_ms = round(1000 * batch.get("read_seconds", 0), 1)
        batch.clear()
        ingested = time.perf_counter()
        for aid, alert in ready:
            if self.cooperative and time.monotonic() >= self._next_editor:
                self._service_feed("projecting")
            if self.startup:
                self.startup("projecting")
            try:
                updates[aid] = self._project(aid, now)
            except Exception as exc:
                self.cache.pop(aid, None)
                retry.add(aid)
                self.errors.append(f"Scan {alert['scan_id']}: {exc}")
        if self.cooperative and ready and time.monotonic() >= self._next_stage:
            self._service_feed("projecting")
        projected = time.perf_counter()
        self.ledger_version = version
        self.wallet_version = tip
        combined = {**old, **updates}
        progress = dict(db.execute("SELECT attempt,committed FROM telemetry"))
        transition = self.health.get("recorder") or {}
        behind = transition.get("state") in (
            "starting",
            "buffering",
            "memory only",
            "deferred",
            "gap",
            "undurable shutdown",
        )
        # Never publish interim economic attribution as final while draining.
        # Keep independently supported personal order observations available.
        active = execution_pending.witnesses(self.channel, None, None)
        self.admissions.update(active)
        self._protect()
        # A late admission can arrive after scheduling. Preserve it for
        # the next pass, and check any exposed prior claims before rendering.
        deferred = self.admissions - at_intake
        failed = retry - updates.keys()
        if deferred or failed:
            for aid, view in combined.items():
                if aid in updates or not _has_claims(view):
                    continue
                if aid in failed or execution_pending.in_window(deferred, view, _evidence_cutoff(view, now)):
                    updates[aid] = view

        blocked = set()
        for aid, view in updates.items():
            cutoff = _evidence_cutoff(view, now)
            waiting = False
            if (old.get(aid) or {}).get("order_receipts") or self.admissions or pending:
                linked = execution_pending.linked_sessions(view, self.j._attempt(aid)[1], self.cache.get(aid))
                if (pending and view["alert_utc"] <= pending <= cutoff
                        and (not linked or self.health.get("decode_session") in linked)):
                    blocked.add(aid)
                waiting = execution_pending.check(
                    self.admissions, old.get(aid, {}), view, cutoff, linked, self.cache.get(aid)
                )
            # A pending recorder transition only matters to this observation
            # window if it is the same recorder and we have not passed it.
            if behind and transition.get("session") and progress.get(aid, "") < cutoff:
                producer = self.j._attempt(aid)[1].get("gold_read") or {}
                if producer.get("session") == transition["session"]:
                    retry.add(aid)
            if self.health["backlog"] or self.health["capture"] == "unavailable":
                retry.add(aid)
            # A missing producer is not a reason to spin, prevent pruning or
            # delay shutdown. A later durable sequence wakes this consumer.
            if (aid in retry or waiting or aid in blocked) and _has_claims(view):
                # A new panel does not revoke an earlier collection. With no
                # financial claim yet there need not be any change of status.
                if (view.get("totals") or view.get("exchange_only") or review_evidence(view)
                        or view.get("support") or not (view.get("collection") or {}).get("complete")):
                    dispute(view, "order receipt unconfirmed" if waiting else "source catch-up pending",
                            pending=True)
        for aid in invalid_choices & combined.keys():
            dispute(combined[aid], "invalid or conflicting desk decision")
            updates[aid] = combined[aid]
        collisions = conflicts(combined)
        # Independent of claim resolution and the recorder cursor. A correction
        # can arrive after a consumer has gone quiet, or before any observation.
        annotated = set()
        for aid in combined.keys() & declarations.states.keys():
            state = declarations.states[aid]
            if combined[aid].get("user_completion") != state:
                combined[aid]["user_completion"] = state
                annotated.add(aid)
        self.health.update(player_completions=sum(s["complete"] for s in declarations.states.values()),
                           unassigned_reports=len(declarations.unassigned),
                           report_read_issues=len(declarations.errors))
        self._withdraw({aid for aid in self.published if (aid in updates or aid in collisions)
                        and not measured._earnings(combined[aid], combined[aid].get("performance"))})
        self.published.clear()
        carry = self.admissions if failed else deferred
        if not consumers:
            carry = set()
        with db:
            if carry != self.interrupted:
                if carry:
                    db.execute("INSERT OR REPLACE INTO settings VALUES('pending_intake',?)", (pack(sorted(carry)),))
                else:
                    db.execute("DELETE FROM settings WHERE k='pending_intake'")
            for aid in retry:
                db.execute("UPDATE consumer SET dirty=1 WHERE attempt=?", (aid,))
            if final:
                db.execute(
                    "UPDATE runs SET stopped=?,last_sequence=? WHERE started=?",
                    (now, self.health.get("last_sequence"), self.start),
                )
            for aid in updates.keys() | collisions.keys() | annotated:
                view = combined[aid]
                body = pack(view)
                if old_digests.get(aid) != digest(view):
                    db.execute("INSERT INTO changes VALUES(?,?,?)", (aid, now, body))
                db.execute("INSERT OR REPLACE INTO latest VALUES(?,?)", (aid, body))
                if aid not in updates and aid not in collisions:
                    continue  # Annotation-only updates must never advance catch-up.
                db.execute(
                    "UPDATE consumer SET dirty=? WHERE attempt=?",
                    (int(aid in retry or self.health["backlog"]), aid),
                )
            if not retry and not self.errors and not self.health["backlog"]:
                # The producer owns crop retention. Keep only a short late-alert buffer here.
                db.execute("DELETE FROM queue WHERE at<?", (shifted(now, -900),))
                db.execute("DELETE FROM stable_edits WHERE at<?", (shifted(now, -900),))
        self.interrupted = carry
        self.last_admissions = at_intake - self.interrupted
        self.refresh.difference_update(updates)
        self.health.update(
            state="draining"
            if final and self.health["backlog"]
            else "stopped"
            if final
            else "degraded"
            if self.errors or self.health["backlog"] or self.health["capture"] != "available" or retry or blocked
            else "active",
            stopped=final and not self.health["backlog"],
            retry_attempts=sorted(retry | blocked),
            volatile_panel_utc=min((at for _, at, _ in active), default=None),
            unconfirmed_orders=[
                aid for aid, v in combined.items() if v.get("order_receipts", {}).get("unconfirmed")
            ],
            telemetry_committed=progress,
            measurement_errors={
                aid: v["measurement_error"] for aid, v in combined.items() if "measurement_error" in v
            },
            supported_conversions=sum(
                (s.get("support") or {}).get("conversions") == "supported_conversions"
                for s in combined.values()
            ),
            stable_editor_samples=self.editor.accepted,
            editor_read_errors=self.editor.errors,
            errors=sorted(set(self.errors)),
            attempts=len(combined),
            reconciled=sum(s["status"] == "reconciled" for s in combined.values()),
            review=sum(s["status"] == "review" for s in combined.values()),
        )
        reconciled = time.perf_counter()
        self.render(combined)
        # Diagnostics only. 'at' still dates the poll, and observer_reported
        # still dates the sampled producer. Never rejuvenate either clock.
        clocks = [started, discovered, staged, prepared, ingested, projected, reconciled, time.perf_counter()]
        self.health["poll"] = dict(
            consumers=len(scheduled),
            replay_rows=self.health["replay_rows"],
            recorder_reads=reads,
            recorder_read_ms=recorder_ms,  # Included in intake, excludes wallet_tip.
            worker_cpu_ms=round(1000 * (time.thread_time() - cpu), 1),
            projected=len(ready),
            ms={
                name: round(1000 * (b - a), 1)
                for name, a, b in zip(
                    ("discover", "stage", "prepare", "intake", "project", "reconcile", "render"),
                    clocks,
                    clocks[1:],
                )
            },
            previous_health_write_ms=getattr(self, "_health_write_ms", None),
        )
        # Do not replace newer startup progress with a long-ago poll timestamp.
        # The supervisor immediately polls once more after a slow first pass.
        if self.startup:
            self.first_poll = dict(at=now, **self.health["poll"])
        if self.first_poll:
            self.health["first_poll"] = self.first_poll
        if self.startup and not final and elapsed(now, clock()) >= 5:
            self.startup("refreshing", poll_started=now, poll=self.health["poll"])
        else:
            before_write = time.perf_counter()
            write(self.root / "health.json", json.dumps(self.health, indent=2))
            self._health_write_ms = round(1000 * (time.perf_counter() - before_write), 1)
        return combined

    def _settlement_keys(self, aid, view, gold_times):
        """Same exclusive keys as trade_log._receipts, scoped to the actual proof.

        A debit and a refund may belong to different recorder sessions. Never
        substitute the alert session or all movements in the wallet interval.
        Only look up proofs at times actually present in the official log.
        """
        if end := (view.get("bounds") or {}).get("end"):
            yield "wallet", utc(end)
        for order in view["orders"]:
            for at, proof in (
                (order["charge_bounds"][1], order["posting_proofs"][0]),
                (order.get("credit_at"), order.get("credit_proof")),
            ):
                if not proof or utc(at) not in gold_times:
                    continue
                row = self.j.db.execute(
                    "SELECT body FROM links JOIN readings ON id=reading WHERE attempt=? AND reading=?",
                    (aid, proof),
                ).fetchone()
                if not row:
                    raise ValueError("Missing linked movement")
                movement = json.loads(row[0])
                facts = movement["facts"]
                if movement["kind"] != "gold" or not facts.get("net") or not facts.get("segment"):
                    raise ValueError("Incomplete linked movement")
                yield facts["segment"], utc(movement["at"])

    def _log_links(self, views, withheld=None, *, holds=None, unavailable=None):
        """Compare with the ledger. Only a comparable read can release a known hold."""
        import trade_log

        index, claims, coverage = {}, {}, {}
        if withheld is None:
            withheld = set()
        if holds is None:
            holds = {}
        for row in trade_log.history(self.profile):
            owner = key(trade_log.key(row))
            index.setdefault(owner, []).append(row)
            for origin, at in trade_log._receipts(row):
                claims.setdefault((origin, utc(at)), set()).add(owner)
                coverage.setdefault(owner, set()).add("wallet" if origin == "wallet" else "gold")
        links = {}
        gold_times = {at for origin, at in claims if origin != "wallet"}
        for aid, view in views.items():
            if not index and aid not in holds:
                continue
            alert = self.j._attempt(aid)[1]
            identity = key((str(alert["scan_id"]), alert["session"], alert["timestamp"]))
            window = review_evidence(view) or {}
            check = window.get("route_check") or {}
            receipt = view["totals"] or view.get("exchange_only")
            receipts = []
            if check.get("status") == "wallet_corroborated":
                receipts.append(("wallet", utc(window["wallet"]["end"])))
                receipts.extend((window["progress"]["session"], utc(e["at"])) for e in window["gold"])
                if not receipt:
                    receipt = dict(net=check["wallet_delta"], gross=-sum(min(e["net"], 0) for e in window["gold"]),
                                   credits=sum(max(e["net"], 0) for e in window["gold"]))
            if claims and view.get("bounds") and view.get("orders"):
                try:
                    receipts.extend(self._settlement_keys(aid, view, gold_times))
                except (sqlite3.Error, KeyError, TypeError, ValueError, IndexError):
                    if unavailable is not None:
                        unavailable.add(aid)
                    withheld.add(aid)
                    links[aid] = "Log Trade receipt comparison unavailable · review"
                    continue

            # Track whose conflicting receipts actually need to be compared.
            # Absence of a row, a partial file or an interim journal view that
            # has no totals yet is not a correction to an earlier observation.
            disputes = holds.get(aid, {}).copy()
            matches = index.get(identity, ())
            label = None
            if matches:
                label, agrees = _compare_official(matches, alert, receipt)
                if agrees is False:
                    disputes["own"] = []
                elif agrees is True:
                    disputes.pop("own", None)
                elif label in FINAL_STATUSES and not receipt:
                    # The official result is known before the shadow has totals.
                    disputes["own"] = []
                links[aid] = f"Existing Log Trade entry · {label}"
            else:
                agrees = None

            shared = _shared_receipts(
                disputes, identity, receipts, index, claims, coverage, bool(receipt), agrees
            )
            if disputes:
                holds[aid] = disputes
                withheld.add(aid)
                if shared:
                    links[aid] = "Evidence also claimed by another Log Trade entry · review"
                elif agrees is not False:
                    links[aid] = "Awaiting comparable Log Trade evidence · review"
            else:
                holds.pop(aid, None)
                if label:
                    links[aid] += " · same attempt, count once"
        return links

    def _known_holds(self):
        """The private journal outlives missing CSV and interrupted JSON publications."""
        if self.previous_holds is None:
            saved = self.j.db.execute("SELECT value FROM settings WHERE k='log_holds'").fetchone()
            self.holds_saved = saved is not None
            if saved:
                self.previous_holds = json.loads(saved[0])
            else:
                try:
                    rows = json.loads((self.root / "cohort.json").read_bytes())["opportunities"]
                    self.previous_holds = {r["attempt_id"]: {"own": []} for r in rows if r.get("earnings_withheld")}
                except (OSError, KeyError, TypeError, ValueError, AttributeError):
                    self.previous_holds = {}
        return self.previous_holds

    def render(self, views):
        import trade_log

        try:
            stat = trade_log.ledger(self.profile).stat()
            version = stat.st_mtime_ns, stat.st_size, stat.st_ino
        except FileNotFoundError:
            version = None
        except OSError:
            version = "unavailable"
        declarations = self.declarations
        stamp = key(views, version, declarations.states, declarations.unassigned, declarations.errors)
        if stamp == self.last_render:
            return
        withheld = set()
        unavailable = set()
        previous = self._known_holds()
        holds = previous.copy()
        try:
            if version == "unavailable":
                raise OSError("Log Trade file unavailable")
            links = self._log_links(views, withheld, holds=holds, unavailable=unavailable)
            if unavailable:
                stamp = None
        except (OSError, csv.Error, ValueError, KeyError, TypeError, AttributeError):
            links = dict.fromkeys(views, "Log Trade comparison unavailable")
            stamp = None  # Retry next tick. Never block the evidence worker.
            holds = previous
            withheld.update(holds.keys() & views.keys())
            withheld.update(aid for aid, v in views.items() if (review_evidence(v) or {}).get("route_check"))
        # Distinguish a transient comparison failure from a pre-upgrade
        # report with no ownership metadata when the worker next opens.
        if holds != previous or (withheld and not self.holds_saved):
            with self.j.db:
                self.j.db.execute("INSERT OR REPLACE INTO settings VALUES('log_holds',?)", (pack(holds),))
            self.previous_holds = holds
            self.holds_saved = True
        cohort = measured.cohort(views, withheld=withheld)
        # One declaration per attempt, even when an opportunity was never
        # projected. Do not manufacture a forecast, earnings row or ledger ID.
        cohort["user_completions"] = declarations.states
        cohort["unassigned_reports"] = declarations.unassigned
        cohort["report_read_issues"] = declarations.errors
        for row in cohort["opportunities"]:
            if row["attempt_id"] in links:
                row["log_trade"] = links[row["attempt_id"]]
            view = views[row["attempt_id"]]
            if (review_evidence(view) or {}).get("progress"):
                packet = trade_log.review_packet(view, self.j._attempt(row["attempt_id"])[1])
                if packet:
                    row["trade_review"] = packet
        write(self.root / "cohort.json", json.dumps(cohort, ensure_ascii=False, indent=2))
        reviews = {r["attempt_id"]: r["trade_review"] for r in cohort["opportunities"] if "trade_review" in r}
        lines = [
            "# Execution journal · shadow only",
            "",
            "Times are UTC. Results require review. Only paired wallet results are reconciled.",
            "Market wait ends at the terminal display. Pickup and recovery are separate. A dash means no observation.",
            "",
            "[All opportunities](cohort.json) · [Health](health.json) · [Supporting evidence](journal.sqlite3)",
            "",
        ]
        earned = {row["attempt_id"]: row["earnings"] for row in cohort["opportunities"] if row["earnings"]}
        summary = cohort["trading_earnings"]
        if summary["marked_div"] is not None:
            lines.extend([
                f"Trading earnings at alert prices · {summary['marked_div']:.4f} Div · "
                f"{summary['net_gold']:,} net gold spent",
                f"{summary['settled_count']} settled · {summary['corroborated_count']} corroborated "
                f"({summary['corroborated_div']:.4f} Div included) · {summary['unpriced']} unpriced",
                "",
            ])
        if declarations.errors:
            lines.extend(["Some player reports are unavailable. Prior assertions retained where known.", ""])
        if declarations.unassigned:
            lines.extend([f"Player reports awaiting an attempt · {len(declarations.unassigned)}", ""])
        for aid in sorted(declarations.states.keys() - views.keys()):
            state = declarations.states[aid]
            label = "Completed" if state["complete"] else "Player update"
            lines.extend([f"## Scan {state['scan_id']} · {label} · {state['source']}",
                          "", f"Alert {state['alert']} · No machine evaluation", ""])
        if not views and not declarations.states:
            lines.append("Waiting for an actionable desktop alert.")
        for aid, view in sorted(views.items(), key=lambda item: item[1]["alert_utc"], reverse=True):
            if aid in links:
                view = dict(view, log_trade=links[aid])
                if aid in withheld:
                    view["earnings_withheld"] = True
            revision = key(view)
            if self.written.get(aid) != revision:
                write(self.root / f"{aid}.json", json.dumps(view, ensure_ascii=False, indent=2))
                self.written[aid] = revision
            title = view["status"].replace("_", " ")
            player = view.get("user_completion")
            if player and player["complete"]:
                title = f"Completed · {player['source']} · Evidence {title}"
            check = (review_evidence(view) or {}).get("route_check")
            if aid in withheld:
                title += " · earnings withheld for ledger review"
            elif check:
                title += (
                    " · route corroborated"
                    if check["status"] == "wallet_corroborated"
                    else " · historical comparison only"
                )
            lines.extend(
                [
                    f"## [Scan {view['scan']}](./{aid}.json) · {title} · {view['confidence']}",
                    "",
                    view["alert_utc"],
                    "",
                ]
            )
            if aid in links:
                lines.extend([f"**{links[aid]}**", ""])
            if aid in earned:
                item = earned[aid]
                value = item["marked_div"]
                amount = f"{value:.4f} Div included" if value is not None else "unpriced · excluded from Div total"
                lines.extend([f"Trading earnings · {item['basis']} · {amount} · {item['net_gold']:,} net gold spent", ""])
            if window := review_evidence(view):
                if window["disputed"]:
                    lines.extend(["Overlapping or disputed review evidence. No attribution.", ""])
                elif window["wallet"].get("display_only"):
                    if aid in reviews:
                        lines.extend([*reviews[aid]["lines"], ""])
                    else:
                        lines.extend(["Personal displays only. Inventory evidence incomplete.", ""])
                else:
                    missing = ", ".join(window["unobserved"])
                    issues = ", ".join(window["issues"])
                    change = sum(e["net"] for e in window["gold"])
                    lines.extend([
                        f"Review only through {window['wallet']['end']} · "
                        f"{len(window['cards'])} terminal displays · {change:+,} observed gold change",
                        f"Paired changes · {amounts(window['wallet']['delta'])}"
                        + (f" · Unknown · {missing}" if missing else ""),
                        "Individual fills and settlement unverified." + (f" Check {issues}." if issues else ""),
                        "",
                    ])
                    if aid in reviews:
                        lines.extend([*reviews[aid]["lines"][1:], ""])
            if checkpoint := view.get("interim_wallet"):
                lines.extend([f"Interim balance · {checkpoint['end']} · final balance unverified", ""])
            if view["confidence"] in ("linked receipts", "linked at interim check"):
                lines.extend(["Linked from personal cards, gold and paired balances. Shadow only.", ""])
                for order in view["orders"]:
                    if order.get("input_identity"):
                        lines.extend([f"Leg {order['leg']} input icon unreadable · {order['input_identity']}", ""])
            prediction = view["prediction"]
            collection = view.get("collection") or {}
            if collection.get("withdrawals"):
                lines.extend(["**Collection evidence** · observation bounds in UTC", ""])
                lines.append(" · ".join(f"Leg {o['leg']} {o['progress']}" for o in collection["orders"]))
                lines.append("")
                for movement in collection["withdrawals"]:
                    lower, upper = movement["bounds"]
                    lines.append(
                        f"- Leg {movement['leg']} · {movement['quantity']} {movement['currency']} "
                        f"{movement['role']} · {lower} – {upper} · {movement['basis']}"
                    )
                lines.append("")
            supported = False
            if support := view.get("support"):
                opening = (support.get("wallet") or {}).get("opening") or {}
                if opening.get("rechecked"):
                    lines.extend([f"Starting balances corroborated by Currency recheck · {opening['checked']}", ""])
                supported = support["conversions"] == "supported_conversions"
                fee = support.get("verified_net_gold")
                terminal = sum(bool(c["terminal"]) for c in support["personal_orders"])
                badges = sum(bool(c["full_badges_id"]) for c in support["personal_orders"])
                debits = support["candidate_debits"]
                amount = f"{debits:,}" if debits is not None else "ambiguous"
                missing = ", ".join(str(n) for n in support["missing_fees"]) or "none"
                if check:
                    lines.append("Comparison with original plan only · excludes replacement orders and credits")
                lines.extend(
                    [
                        f"Wallet movement · {amounts(support['wallet']['delta'])}",
                        f"Planned legs with terminal displays · {terminal} · both counters readable on {badges}"
                        if check
                        else f"Personal cards · {terminal} completed displays · both counters readable on {badges}",
                        f"Verified posting debits · {fee:,} gold · {support['forecast_gold']:,} forecast"
                        if fee is not None
                        else f"Candidate debits · {amount} gold · {support['forecast_gold']:,} forecast",
                        f"Legs without a matching debit · {missing}",
                        "Individual pickups remain unverified."
                        if check and aid in earned
                        else "Pickup evidence is provisional. Excluded from settled results."
                        if supported
                        else "Net gold and realized profit unverified. Excluded from settled results.",
                        "",
                    ]
                )
                performance = view.get("performance") or {}
                quote = performance.get("decision", {}).get("quoted_profit_div")
                estimate = performance.get("supported_result") or {}
                if supported and (residual := support.get("residual_consistent")):
                    lines.extend([
                        f"Leg {residual['leg']} · {residual['quantity']} {residual['currency']} "
                        "left on the completed card matches the wallet difference. "
                        "Pickup timing and individual fills still need confirmation.", ""
                    ])
                if supported:
                    decision = performance.get("decision", {})
                    if (view.get("route") or {}).get("explicit_close"):
                        lines.extend(
                            ["The remaining route was closed separately after these observations.", ""]
                        )
                    terms = decision.get("terms", [])
                    funding = decision.get("funding_orders")
                    debits_by_leg = {d["leg"]: d["amount"] for d in support["fee_candidates"]}
                    for card, term in zip(support["personal_orders"], terms):
                        leg = card["leg"]
                        purpose = " funding" if isinstance(funding, int) and leg <= funding else ""
                        debit = debits_by_leg.get(leg)
                        label = "verified" if fee is not None else "candidate"
                        detail = f"{debit:,} gold {label}" if debit else "fee unknown"
                        lines.append(
                            f"- {leg}{purpose} · {term['offered']} {term['give']} → {term['requested']} {term['take']} "
                            f"· completed card seen {card['terminal']} · {detail}"
                        )
                    lines.append("")
                if estimate.get("wallet_mark_div") is not None:
                    lines.extend(
                        [f"Wallet change at alert prices · {estimate['wallet_mark_div']:+.6f} Div", ""]
                    )
                if estimate.get("benchmark_div_per_million") is not None:
                    lines.extend(
                        [
                            f"Provisional trading benchmark · {estimate['benchmark_div']:+.6f} Div · "
                            f"{estimate['benchmark_div_per_million']:.3f} Div per million gold",
                            "",
                        ]
                    )
                elif isinstance(quote, (float, int)):
                    lines.extend([f"Original quote · {quote:+.6f} Div" if aid in earned else f"Quoted profit only · {quote:+.6f} Div", ""])
                if support["issues"]:
                    lines.extend(["Evidence to review · " + " · ".join(support["issues"]), ""])
            if (route := view.get("route")) and not supported:
                outstanding = f"{len(route['outstanding'])} outstanding orders"
                if check and route["outstanding"] and all(o.get("first_terminal") for o in view["orders"]):
                    outstanding = "terminal displays · pickup links unresolved"
                lines.extend([f"Route {route['disposition']} · {outstanding}", ""])
            performance = view.get("performance") or {}
            if performance and not supported:
                effort = performance["effort"]
                if check:
                    lines.append("Strict order links only · pickup evidence incomplete")
                lines.extend(
                    [
                        f"{performance['category'].replace('_',' ').capitalize()} · "
                        f"{effort['observed_posts']} fee-linked / {effort['planned_posts']} planned postings · "
                        f"{effort['cancellations']} cancellation{'s' if effort['cancellations'] != 1 else ''} · "
                        f"{effort['relist_links']} relist{'s' if effort['relist_links'] != 1 else ''}",
                        "",
                    ]
                )
                actual = performance.get("actual")
                if (
                    actual
                    and aid not in withheld
                    and actual["variance_div"] is not None
                    and actual["div_per_million"] is not None
                ):
                    lines.extend(
                        [
                            f"At alert prices {actual['marked_div']:+.5f} Div · "
                            f"{actual['variance_div']:+.5f} Div vs forecast · "
                            f"{actual['div_per_million']:.3f} Div per million net gold",
                            "",
                        ]
                    )
            lines.extend([f"Forecast  {amounts(prediction['net'])} · {prediction['gold']:,} gold", ""])
            totals = view["totals"] or view.get("exchange_only")
            if totals:
                label = "Paired wallet" if view["totals"] else "Exchange evidence only · review"
                lines.extend(
                    [
                        f"**{label}  {amounts(totals['net'])}**",
                        f"{totals['gross']:,} charged − {totals['credits']:,} credited = {totals['net_gold']:,} gold net",
                        "",
                    ]
                )
            if view["orders"] and not supported:
                lines.extend(
                    [
                        "| Leg | Posted | Last state | Observed exchange | Returned | Fee | Credit | Market wait | Until pickup | Recovery |",
                        "|---|---|---|---|---|---|---|---|---|---|",
                    ]
                )
                for o in view["orders"]:
                    terms = f"{o['offered']} {o['give']} → {o['requested']} {o['take']}"
                    fill = o if "spent" in o else o.get("last_observed_fill")
                    value = f"{fill['spent']} → {fill['received']}" if fill else "unknown"
                    credit = f"{o['credit']:,}" if o.get("credit") else "—"
                    lines.append(
                        f"| {o['leg']} | {terms} | {o['state']} | {value} | {o.get('returned','?')} | {o['fee']:,} | {credit} | "
                        f"{interval(o['market_wait_s'])} | {interval(o['collection_delay_s'])} | {interval(o.get('recovery_to_post_s'))} |"
                    )
                lines.append("")
                lines.extend(
                    [
                        f"Last card observation  {max(o['last_seen'] for o in view['orders'])} · "
                        f"Sessions {len(view['sessions'])} · Gap reports {view['gap_count']} · "
                        f"Partial card readings {view.get('partial_card_readings', 0)}",
                        "",
                    ]
                )
            if supported:
                lines.append(
                    "The linked evidence retains the strict order checks and any unresolved steps."
                )
            else:
                lines.extend(f"- {issue}" for issue in view["issues"])
            lines.append("")
        write(self.root / "Journal.md", "\n".join(lines))
        self.last_render = stamp


class Supervisor:
    """A single background reader. The normal launcher stops it after both producers drain."""

    def __init__(self, profile):
        self.profile = profile
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="execution-shadow", daemon=True)
        self.worker.start()

    def run(self):
        error = None
        while True:
            try:
                root = folder(self.profile)
                with execution_health.owner(root):
                    self._observe(root)
                return
            except Exception as exc:
                if str(exc) != error:
                    print(f"Execution shadow waiting for ownership. {exc}", flush=True)
                    error = str(exc)
                if self.stop.wait(5):
                    return

    def _observe(self, root):
        error = None
        while True:
            start = clock()
            try:
                progress = _startup(root, start)
                with Shadow(self.profile, now=start) as shadow:
                    shadow.startup = progress
                    shadow.cooperative = True
                    wake = notice.Wake()
                    while True:
                        final = self.stop.is_set()
                        shadow.tick(final=final)
                        first = shadow.startup is not None
                        shadow.startup = None
                        if final and not shadow.health["backlog"]:
                            return
                        # The first report is dated at poll start. Refresh stale
                        # producer snapshots once, without a permanent busy loop.
                        if final or (first and elapsed(shadow.health["at"], clock()) >= 5):
                            continue
                        deadline = wake.deadline(time.monotonic(), shadow.health["backlog"])
                        while not self.stop.is_set():
                            shadow.editor.poll(datetime.now(timezone.utc))
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or wake.advance(shadow.channel, shadow.health):
                                break
                            self.stop.wait(min(0.15, remaining))
            except Exception as exc:
                try:
                    report = execution_health.heartbeat(clock(), start, "retrying")
                    write(root / "health.json", json.dumps(dict(report, errors=[str(exc)])))
                except OSError:
                    pass  # The previous heartbeat goes stale if the disk is unavailable.
                if str(exc) != error:
                    print(f"Execution shadow delayed. {exc}", flush=True)
                    error = str(exc)
                if self.stop.wait(10):
                    return

    def close(self):
        self.stop.set()
        self.worker.join(8)
        if self.worker.is_alive():
            print(
                "Execution shadow still draining. Remaining evidence will be retried next session.",
                flush=True,
            )
