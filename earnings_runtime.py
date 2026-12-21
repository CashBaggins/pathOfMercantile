"""Background consumer for private merchant observations. See EARNINGS.md.

Importing this module has no side effects. Only the recorder's owner starts
or closes a consumer. This worker has no screen, video, or game dependencies.
"""
from contextlib import closing
import logging
from pathlib import Path
from queue import SimpleQueue, Empty
import sqlite3
import threading
import time

from archive_wire import atomic
from earnings import canonical, name, require
from earnings_shadow import Shadow, digest
from earnings_feed import LiveFeed
from earnings_summary import aggregate, coverage, predictions
from earnings_evidence import settlement_evidence, project

LOG = logging.getLogger(__name__)
POLL_SECONDS = 3.0
HISTORY_SECONDS = 60.0


def report_directory(folder):
    return (
        Path.home()
        / "Documents"
        / "FlashBaggins"
        / "History"
        / "Earnings"
        / Path(folder).name
    )


def _sources(path):
    return sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=0.2,
        isolation_level=None,
    )


def _signature(path):
    try:
        s = path.stat()
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None


class _Consumer:
    """One worker thread owns the feeds, read snapshots and private connection."""

    def __init__(self, runtime, shadow):
        self.run = runtime
        self.shadow = shadow
        self.catalog = None
        self.feeds = {}
        self.streams = {
            sid: r["coverage"]
            for sid, r in shadow.generations().items()
            if "gold_session" in r["coverage"]
        }
        self.previews = {}
        self.cache = {}
        self.failed_history = set()
        self.closed = set(runtime.closed_sessions)
        self.active = runtime.session
        self.last_version = None
        self.last_pricing = None
        self.next_history = 0.0
        self.first = True
        self.dirty = True
        self.finalized = False
        self.catalog_rows = {}
        self.failures = {}
        self.last_success = None

    def close(self):
        for feed in self.feeds.values():
            feed.close()
        if self.catalog:
            self.catalog.close()

    def catalog_state(self):
        if self.catalog is None:
            if not self.run.archive.is_file():
                return {}
            self.catalog = _sources(self.run.archive)
        db = self.catalog
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if version != self.last_version:
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not {"fact", "input"} <= tables:
                return {}
            if "producer" in tables:
                self.catalog_rows = {
                    sid: (gold, state)
                    for sid, gold, state in db.execute(
                        "SELECT session,gold_session,state FROM producer WHERE stream='live/'||session"
                    )
                }
                self.managed = True
            else:
                self.managed = False
                self.catalog_rows = {
                    s[5:]: (s[5:], "open")
                    for (s,) in db.execute(
                        "SELECT DISTINCT stream FROM input WHERE stream LIKE 'live/%'"
                    )
                }
            self.last_version = version
        if self.managed:
            return self.catalog_rows
        return {
            s: (
                g,
                "closed"
                if s in self.closed or (self.run.exclusive and s != self.active)
                else "open",
            )
            for s, (g, _) in self.catalog_rows.items()
        }

    def lock(self, sid, feed, info):
        """Freeze automatic output before any decisions, even on restart."""
        record = dict(
            version=1,
            session=sid,
            source=digest(canonical(list(feed.samples.values()))),
            gold_session=info["gold_session"],
            events=feed.events,
            predictions=predictions(feed.events),
            quiet_sample=info["quiet_sample"],
            settlement=info["settlement"],
        )
        raw = canonical(record)
        key = digest(raw)
        path = self.shadow.directory / "predictions" / (key + ".json")
        if not path.exists():
            atomic(path, raw.encode())
        require(
            digest(path.read_text(encoding="utf8")) == key, "prediction lock mismatch"
        )
        info["lock"] = key

    def read(self, sid, gold, state):
        old = self.streams.get(sid, {})
        if (
            old.get("state") == "closed"
            and state == "closed"
            and sid not in self.feeds
            and not (self.first and sid == self.active)
        ):
            return
        feed = self.feeds.get(sid)
        if feed is None:
            feed = self.feeds[sid] = LiveFeed(self.run.archive, sid, self.shadow)
        changed = feed.refresh()
        if (
            not changed
            and old.get("producer") == state
            and sid not in self.failures
            and not self.first
        ):
            return
        samples = list(feed.samples.values())
        info = coverage(samples, feed.events)
        info.update(
            gold_session=gold,
            producer=state,
            settlement=settlement_evidence(samples, feed.events),
        )
        info["state"] = (
            "deferred"
            if feed.pending
            else "unavailable"
            if not samples
            else "finalizing"
            if state == "closed"
            else state
        )
        if state == "closed" and samples and not feed.pending:
            info["state"] = "closed"
            self.lock(sid, feed, info)
            require(
                feed.finish(producer_closed=True, coverage=info) is not None,
                "producer changed after completion",
            )
            self.finalized = True
            self.feeds.pop(sid).close()
            self.previews.pop(sid, None)
        else:
            self.previews[sid] = feed.events
        self.streams[sid] = info
        self.dirty = True
        self.failures.pop(sid, None)

    def history(self, events, wanted, now, refresh):
        # Historical review can be much more expensive than reading new facts.
        # Keep the last successful snapshots in memory and refresh only on changes.
        from earnings_history import collect

        wallet = self.run.folder / "live" / "wealth_log.csv"
        stamp = _signature(wallet)
        current = self.streams.get(self.active, {}).get("gold_session", self.active)
        targets = wanted - self.cache.keys()
        if refresh or now >= self.next_history or stamp != self.last_pricing:
            targets = set(targets) | {current} | self.failed_history
        if not targets:
            return
        if (
            now < self.next_history
            and self.failed_history.issuperset(targets)
            and not refresh
        ):
            return
        self.next_history = now + HISTORY_SECONDS
        self.last_pricing = stamp
        try:
            data = collect(
                self.run.folder,
                *self.shadow.wallet,
                events,
                selected=targets,
                measurement=self.run.measurement,
            )
            found = {s["id"] for s in data["sessions"]}
            for sid in found:
                self.cache[sid] = {
                    k: [r for r in rows if r.get("session", r.get("id")) == sid]
                    for k, rows in data.items()
                }
            self.failed_history.difference_update(found)
            self.failed_history.update(targets - found)
        except Exception as exc:
            LOG.warning("Earnings history deferred (%s)", type(exc).__name__)
            self.failed_history.update(targets)
        self.dirty = True

    def report(self, events, decisions, stopping):
        from earnings_history import assemble

        combined = {
            k: [r for snap in self.cache.values() for r in snap[k]]
            for k in ("sessions", "observations", "marks")
        }
        try:
            result = assemble(events, **combined)
        except ValueError:
            # Never let an overlapping or incomplete wallet chain manufacture
            # two credits, or prevent the independent merchant report.
            result = assemble(events, observations=[], sessions=[], marks=[])
            self.failed_history.update(self.cache)
        by_id = {r["id"]: r for r in result["sessions"]}
        active = self.streams[self.active]["gold_session"]
        for sid, info in self.streams.items():
            gold = info["gold_session"]
            session = by_id.setdefault(
                gold,
                dict(
                    id=gold,
                    start=info.get("first"),
                    end=info.get("last"),
                    ended=None,
                    warnings=[],
                ),
            )
            session = session.copy()
            session["streams"] = {
                **session.get("streams", {}),
                sid: {
                    k: v
                    for k, v in info.items()
                    if k not in ("quiet_sample", "settlement")
                },
            }
            by_id[gold] = session
        for s in by_id.values():
            sid = s["id"]
            s["warnings"] = list(s["warnings"])
            if sid in self.failed_history:
                s["warnings"].append(
                    "Wallet history unavailable or stale. Recheck after the next sync."
                )
            states = {info["state"] for info in s.get("streams", {}).values()}
            if "conflict" in states:
                phase = "Review capture"
            elif any(
                info.get("producer") == "paused"
                for info in s.get("streams", {}).values()
            ):
                phase = "Paused"
            elif states == {"closed"}:
                phase = (
                    "Complete"
                    if s.get("ended") and sid not in self.failed_history
                    else "Wallet incomplete"
                )
            elif "deferred" in states or "drained" in states or stopping:
                phase = "Deferred"
            else:
                phase = "Provisional" if states else "No capture"
            if phase == "Complete" and not any(
                info.get("counts", {}).get(k)
                for info in s["streams"].values()
                for k in ("quiet", "notices", "panels")
            ):
                phase = "No usable samples"
            s["phase"] = phase
            s["summary"] = aggregate(result, sid)
        result["sessions"] = sorted(by_id.values(), key=lambda r: r.get("start") or 0)
        result.update(
            runtime=True,
            session=active,
            provisional=by_id[active]["phase"] != "Complete",
        )
        # A completed generation keeps its original predictions regardless of later decisions.
        self.shadow.publish(
            result, events, decisions, persist=self.finalized or stopping
        )
        self.last_success = by_id[active]["phase"]
        self.dirty = self.finalized = False

    def cycle(self, *, stopping=False):
        while True:
            try:
                self.closed.add(self.run.signals.get_nowait())
            except Empty:
                break
        now = time.monotonic()
        catalog = self.catalog_state()
        if self.active not in catalog and self.active not in self.streams:
            self.streams[self.active] = dict(
                gold_session=self.active, state="unavailable"
            )
        for sid, (gold, state) in catalog.items():
            try:
                self.read(sid, gold, state)
            except Exception as exc:
                if sid not in self.failures:
                    LOG.warning("Merchant stream held (%s)", type(exc).__name__)
                self.failures[sid] = type(exc).__name__
                self.previews.pop(sid, None)
                self.streams[sid] = dict(gold_session=gold, state="conflict")
                self.dirty = True
        if not (
            self.dirty
            or stopping
            or now >= self.next_history
            or self.last_pricing
            != _signature(self.run.folder / "live" / "wealth_log.csv")
        ):
            return
        events, decisions = self.shadow.inputs(self.previews)
        events = project(events, self.streams, self.shadow.wallet)
        wanted = {r["gold_session"] for r in self.streams.values()}
        self.history(events, wanted, now, stopping or self.finalized or self.first)
        if self.dirty or stopping:
            self.report(events, decisions, stopping)
        self.first = False


class EarningsRuntime:
    def __init__(
        self,
        archive,
        session,
        league_folder,
        *,
        account,
        output,
        exclusive,
        closed_sessions,
    ):
        self.archive = Path(archive)
        self.session = session
        self.folder = Path(league_folder)
        self.output = (
            Path(output) if output is not None else report_directory(self.folder)
        )
        self.measurement = (
            self.output.parent.parent / "Measurement" if output is None else None
        )
        self.account = account
        self.exclusive = exclusive
        self.closed_sessions = tuple(closed_sessions)
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.signals = SimpleQueue()
        self.thread = threading.Thread(
            target=self._work, name="Merchant earnings", daemon=True
        )
        self.last_error = None
        self.status = None

    def _work(self):
        try:
            with closing(Shadow(self.output, self.account, self.folder.name)) as shadow:
                with closing(_Consumer(self, shadow)) as worker:
                    while True:
                        stopping = self.stop.is_set()
                        self.changed.clear()
                        try:
                            worker.cycle(stopping=stopping)
                            self.status = worker.last_success
                            self.last_error = None
                        except Exception as exc:
                            self.last_error = type(exc).__name__
                            LOG.warning(
                                "Earnings snapshot deferred (%s)", self.last_error
                            )
                            worker.dirty = True
                        if stopping:
                            break
                        if not self.stop.is_set():
                            self.changed.wait(POLL_SECONDS)
        except Exception as exc:
            self.last_error = type(exc).__name__
            LOG.warning("Earnings worker stopped (%s)", self.last_error)

    def wake(self):
        self.changed.set()

    def producer_closed(self, session_id=None):
        self.signals.put(session_id or self.session)
        self.wake()

    def close(self, *, producer_closed=False, timeout=5.0):
        if producer_closed is True:
            self.signals.put(self.session)
        self.stop.set()
        self.wake()
        self.thread.join(timeout=max(0, timeout))
        return not self.thread.is_alive()


def start(
    archive,
    session,
    league_folder,
    *,
    account="desktop",
    output=None,
    exclusive=False,
    closed_sessions=(),
):
    """Return immediately. All opening, querying, rendering and retries run off-thread."""
    require(name(session) and name(account), "missing wallet or session")
    runtime = EarningsRuntime(
        archive,
        session,
        league_folder,
        account=account,
        output=output,
        exclusive=exclusive,
        closed_sessions=closed_sessions,
    )
    runtime.thread.start()
    return runtime
