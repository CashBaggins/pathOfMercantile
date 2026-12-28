"""Local discovery choices. Never issue commands to the navigator or the exchange."""
from copy import deepcopy
from datetime import datetime
from queue import SimpleQueue
from threading import Thread
from typing import NamedTuple
import time

import market_search as search
import scan_planner as planner
import scan_protocol as protocol

DEFAULT = "Intelligent"
POLICY = "adaptive"
MODES = (DEFAULT, "Broad", "Last discovery", planner.LEGACY_BASKET)
HOUR = 3600
SLOW_AFTER = 8
MAX_AGE = 600


class Context(NamedTuple):
    league: str
    session: str
    previous: int
    hour: int
    revision: int
    base: dict | None
    result: tuple | None


def checked(doc, desk):
    """The desktop owns availability, dependencies, grouping and final timing."""
    clean = search.document(**doc)
    chosen, marks, pins = planner.draft_pairs(clean)
    missing = next(search.issues(chosen | marks, desk.selectors, desk.fees), None)
    if missing:
        raise ValueError(missing)
    groups = planner.ordered_groups(chosen | marks, pins)
    return clean, len(chosen | marks), planner.estimate(groups)


def name(row):
    kind = row.get("kind")
    if kind and kind != "continue":
        return {
            "craft": "Crafting", "explore": "Open catalog", "Open catalog": "Open catalog",
            "expand": "Broad", "lean": "Shorter", "probe": "Explore",
        }.get(kind, kind.replace("_", " ").title())
    return row["draft"]["title"]


def selected_title(doc):
    title = doc["title"]
    if title == "Broader research":
        return "Broad"
    return name(dict(kind=title[7:], draft=doc)) if title.startswith("Next · ") else title


def local_last(profile, league, through):
    """Recover a completed search locally even after focused checks or a desk restart."""
    stored = protocol.read(profile / "live" / "last-discovery.json", {})
    last = None
    if (
        stored.get("league") == league
        and isinstance(stored.get("scan"), int)
        and 0 <= stored["scan"] <= through
    ):
        last = dict(stored, draft=search.document(**stored["draft"]))
        if last["scan"] == through:
            return last
    # Older clients persisted plans without the editor filters. Only paired successful
    # discovery results may supersede our local copy. Never use a bare capture request.
    floor = last["scan"] if last else -1
    plans = (profile / "live" / "plans").glob("desk-*-*.result.json")
    recent = []
    for path in plans:
        session, raw = path.name.removesuffix(".result.json").rsplit("-", 1)
        if raw.isdecimal() and floor < int(raw) <= through:
            recent.append((int(raw), session, path))
    for scan, session, path in sorted(recent, reverse=True):
        try:
            record = protocol.read(path)
            plan = record["plan"]
            if (
                record.get("problem")
                or (record.get("coverage") or {}).get("status") == "partial"
                or record.get("waiting_balance")
                or plan["mode"] != "discovery"
                or record["session"] != session
                or record["scan_id"] != scan
            ):
                continue
            request = planner.snapshot(profile, session, scan)
            if request["mode"] != "discovery" or plan["count"] != len(request["pairs"]):
                continue
            doc = search.document(
                f"Discovery {scan}", request["pairs"], (request.get("draft") or {}).get("pinned", ())
            )
            return dict(league=league, session=session, scan=scan, draft=doc)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return last


def brief(row):
    reason = row["draft"]["reason"]
    parts = reason.split(" · ")
    if len(parts) >= 4 and parts[2].endswith(" qualifying hours"):
        return "   ·   ".join((parts[0], parts[2], parts[3]))
    if len(parts) >= 4 and "hour" in parts[1] and parts[-1].endswith(" untested"):
        new = parts[-1].split()[0]
        count = f"{new} untested " + ("material" if new == "1" else "materials")
        if parts[1].startswith("0/"):
            return f"{count}   ·   {parts[0]} had no qualifying hours"
        if parts[1].endswith(" qualifying hours"):
            return f"{parts[0]} met volume checks in {parts[1].split()[0]} hours   ·   {count}"
        return " · ".join((parts[0], parts[1], count))
    return reason or "Reopen these markets with fresh books."


def timestamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("Missing research clock")
    return t.timestamp()


def broad(report):
    """Open catalog competes on efficiency. Only the provider's expansion is Broad."""
    return report.get("pooled") if report else None


def choices(report):
    if not report:
        return []
    ranked = report["recommendations"]
    return [
        *ranked[:1],
        *(report[key] for key in ("lean", "pooled", "exploration", "related", "revisit") if report.get(key)),
        *ranked[1:],
        *([report["repeat"]] if report.get("repeat") else []),
        *report["saved"],
    ]


def validate_choices(report, d):
    """Reject a mismatched response before any part of it becomes a desk action."""
    original = search.document(**report["editor"])
    for row in choices(report):
        doc, _, _ = checked(row["draft"], d)
        for key in ("pinned", "excluded", "exclude_pairs"):
            if any(item not in doc.get(key, ()) for item in original.get(key, ())):
                raise ValueError("Search filters changed. Refresh suggestions.")
        if not isinstance(row["added"], list) or not isinstance(row["removed"], list):
            raise ValueError("Invalid comparison")
    for key in ("markets", "additions", "missing_hours"):
        if not isinstance(report[key], list):
            raise ValueError("Incomplete research result")


def addition_base(report, desk):
    if report.get("repeat"):
        return report["repeat"]["draft"]
    base = report["editor"]
    if not base["pairs"] and desk.request and desk.request["mode"] == "discovery":
        return search.document(
            "Current discovery",
            desk.request["pairs"],
            **{k: base[k] for k in ("excluded", "exclude_pairs") if k in base},
        )
    return base


def extend(report, rows):
    import market_sequence

    extra = planner.normalize(pair for row in rows for pair in row["add"])
    doc = market_sequence.extend(report, sorted(extra))
    title = report["editor"]["title"]
    doc["title"] = (title[:80] + " + additions")[:96]
    doc["reason"] = f"Added {len(extra)} markets to {title}. Review before scanning."
    return doc


def research(profile, settings, base):
    import market_sequence

    return market_sequence.recommend(
        profile=profile, settings=settings, session=settings.session, base=base, policy=POLICY
    )


def resource_key(profile):
    # Probe only local files and the existing read-only gold checkpoint off the UI thread.
    from trade_gold import confirmed

    try:
        balance = confirmed(profile, time.time(), manual_age=True)["balance"]
    except ValueError:
        balance = None
    times = []
    for path in (
        profile / "my_currency.json",
        profile / "snapshots",
        profile / "live" / "wealth_log.csv",
        profile / "live" / "executed_trades.csv",
        profile / "live" / "discovery" / "manual",
        search.Library(profile).path,
        planner.ROOT / "game_config.json",
        planner.ROOT / "currency_gold_lookup.json",
    ):
        try:
            times.append(path.stat().st_mtime_ns)
        except FileNotFoundError:
            times.append(None)
    return balance, tuple(times)


def query(profile, settings, base, token, old_key, output):
    try:
        key = resource_key(profile)
        answer = None if old_key is not None else research(profile, settings, base)
        output.put((token, key, answer, None))
    except Exception as exc:
        # Optional offline research can fail to import or encounter incomplete local files.
        output.put((token, None, None, str(exc) or type(exc).__name__))


class Feed:
    """Coalesce edits and scan results. Discard a late answer even after an edit is undone."""

    def __init__(self, profile, settings):
        self.profile, self.settings = profile, settings
        self.path = profile / "live" / "discovery-startup.json"
        self.last_path = profile / "live" / "last-discovery.json"
        self.jobs = SimpleQueue()
        self.running = False
        self.started = None
        self.token = None
        self.context = None
        self.report = None
        self.revision = 0
        self.error = self.note = ""
        self.link = ""
        self.until = self.probe = 0
        self.resources = None
        self.boot = True
        self.waiting = None
        self.pending = None
        self.override = None
        self.mode = DEFAULT
        self.automatic = None
        self.last = None
        self.loaded = False
        self.league_name = None

    def touch(self):
        """Any deliberate user interaction permanently ends automatic startup selection."""
        if self.waiting:
            self.note = ""
        self.boot = False
        self.waiting = None

    def change_base(self, doc=None):
        self.touch()
        self.override = deepcopy(doc)
        self.invalidate()

    def invalidate(self):
        self.revision += 1
        self.context = self.report = self.token = None
        self.error = ""
        self.until = self.probe = 0
        self.resources = None

    def save_mode(self, mode):
        if mode not in MODES:
            if not mode.startswith("Saved / ") or mode[8:] not in search.Library(self.profile).load():
                raise ValueError("Reopen the saved preset before selecting it.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        protocol.write(self.path, dict(mode=mode, league=self.league()))
        self.mode = mode
        self.note = ""
        self.touch()

    def league(self):
        return protocol.read(self.profile / "league.json")["league"]

    def startup(self, d, now):
        self.boot = False
        try:
            league = self.league()
            pref = protocol.read(self.path, {})
            if pref and pref["league"] != league:
                raise ValueError("Wrong league")
            mode = pref["mode"] if pref else DEFAULT
            if not isinstance(mode, str) or (mode not in MODES and not mode.startswith("Saved / ")):
                raise ValueError("Unknown startup mode")
            self.mode = mode
            if self.busy(d):
                return
            if mode.startswith("Saved / "):
                doc = search.Library(self.profile).load()[mode[8:]]
            elif mode == planner.LEGACY_BASKET:
                doc = search.document(mode, planner.CROSSES)
            elif mode == "Last discovery" and self.last:
                doc = self.last["draft"]
            else:
                self.waiting = (d.previous, now)
                return
            d.use_search(checked(doc, d)[0], manual=False)
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            self.note = "Startup choice unavailable. Choose a search or check the saved preset."

    @staticmethod
    def busy(d):
        return bool(
            d.record
            or d.ideas
            or d.draft
            or d.crosses
            or d.source
            or d.target
            or d.active
            or d.progress
            or d.edit is not None
            or d.saved
        )

    def stage_startup(self, d, now):
        """Only an untouched startup can stage asynchronously. No timer chooses a substitute."""
        index, since = self.waiting
        if index != d.previous or self.busy(d):
            self.touch()
            return
        if not self.report:
            if self.error:
                self.note = "Research unavailable. Retry or choose a search manually."
            elif now - since >= SLOW_AFTER:
                self.note = "Research is still loading. Manual searches are available."
            return
        if self.mode == "Last discovery":
            row = self.report.get("repeat")
        elif not self.report["data_through"]:
            self.note = "Hourly data unavailable. Waiting for fresh research or your selection."
            return
        elif self.mode == "Broad":
            row = broad(self.report)
        else:
            row = next(iter(self.report["recommendations"]), None)
        if not row:
            self.note = f"No {self.mode} search available. Choose another search."
            return
        doc = checked(row["draft"], d)[0]
        d.use_search(doc, manual=False)
        # Staging the initial proposal isn't an edit. Keep its original comparison
        # and avoid a second full history read until the selection or scan changes.
        self.automatic = (index, deepcopy(doc), self.context.base)
        self.note = ""
        self.waiting = None

    def remember(self, d):
        """Persist only the completed discovery matching the manual trigger in this window."""
        r = d.record
        if not self.pending or not r or d.progress or r.get("waiting_balance"):
            return
        request, doc = self.pending
        if (
            r.get("scan_id") != d.previous
            or d.previous != request["previous"] + 1
            or r.get("session") != self.settings.session
        ):
            return
        self.pending = None
        p = r.get("plan") or {}
        if (r.get("problem") or (r.get("coverage") or {}).get("status") == "partial"
                or p.get("mode") != "discovery" or p.get("count") != len(request["pairs"])):
            return
        source = protocol.read(planner.path(self.profile, self.settings.session, r["scan_id"]))
        if (
            source.get("request") != request
            or source.get("session") != r["session"]
            or source.get("scan_id") != r["scan_id"]
        ):
            return
        self.last = dict(league=self.league(), session=self.settings.session, scan=r["scan_id"], draft=doc)
        protocol.write(self.last_path, self.last)

    def triggered(self, d, request):
        self.touch()
        self.automatic = None
        self.pending = None
        if request["mode"] == "discovery":
            try:
                draft = d.draft or {}
                doc = search.document(
                    draft.get("title", "Last discovery"),
                    request["pairs"],
                    draft.get("pinned", ()),
                    draft.get("reason", ""),
                    draft.get("excluded", ()),
                    draft.get("exclude_pairs", ()),
                )
                self.pending = request, doc
            except ValueError:
                self.note = "Could not remember the search. Check exclusions."
        self.invalidate()

    def basis(self, d):
        if self.override is not None:
            return self.override
        if self.automatic and (d.previous, d.draft) == self.automatic[:2] and not d.source:
            return self.automatic[2]
        if d.draft or d.crosses:
            return d.discovery_document()
        if self.last and self.last["scan"] <= d.previous and self.last.get("league") == self.league_name:
            return self.last["draft"]
        return None

    def identity(self, d, now):
        # Any in-flight capture or mismatched shared/accepted counters makes a draft ineligible.
        if d.progress or not d.baseline or d.previous < -1:
            return None
        last = protocol.read(self.profile / "live" / "last_processed.json", {}).get("last_processed_id", -1)
        if last != d.previous:
            return None
        return Context(
            self.league(),
            self.settings.session,
            last,
            int(now) // HOUR,
            self.revision,
            self.basis(d),
            d.result,
        )

    def valid(self, d, report, now):
        if not report or self.context is None or self.context != self.identity(d, now):
            return False
        if (
            report["schema"] != "market-sequence/1"
            or report.get("policy") != POLICY
            or (report["league"], report["session"], report["previous"]) != self.context[:3]
        ):
            return False
        generated = timestamp(report["generated"])
        cutoff = report.get("data_through")
        if not 0 <= now - generated < MAX_AGE or int(generated) // HOUR != self.context.hour:
            return False
        if cutoff and timestamp(cutoff) != self.context.hour * HOUR:
            return False
        base = self.context.base
        return base is None or search.document(**base) == report["editor"]

    def require(self, d, report):
        if not report or report is not self.report or not self.valid(d, report, time.time()):
            raise ValueError("Suggestion changed. Review the current choices.")

    def run(self, check_only=False):
        self.started = time.monotonic()
        self.token = object()
        if not check_only:
            self.report = None
            self.error = ""
        Thread(
            target=query,
            args=(
                self.profile,
                self.settings,
                deepcopy(self.context.base),
                self.token,
                self.resources if check_only else None,
                self.jobs,
            ),
            daemon=True,
        ).start()
        self.running = True

    def receive(self, d, now):
        if self.jobs.empty():
            return
        token, key, answer, error = self.jobs.get_nowait()
        self.running = False
        if token is not self.token or self.context is None:
            return
        self.probe = now + 60
        if not error and answer is None and self.report:
            if self.resources != key:
                self.report = None
                self.until = 0
            return
        self.report = None
        self.resources = key
        self.until = now + 90
        if error:
            self.error = error
        elif self.valid(d, answer, now):
            d.refresh_coverage()
            validate_choices(answer, d)
            self.report = answer
            self.until = timestamp(answer["generated"]) + MAX_AGE
            if not answer.get("data_through") or answer["missing_hours"]:
                self.until = min(self.until, now + 120)
        else:
            self.error = "Research changed during calculation."
            self.until = now + 10

    def poll(self, d, *, link=""):
        now = time.time()
        self.link = link
        if link:
            # Keep the existing single worker slot until its reply arrives. Neither
            # that reply nor a previous proposal is valid across a lost snapshot.
            if self.context is not None or self.token is not None or self.report:
                self.invalidate()
            self.receive(d, now)
            return
        try:
            if not self.loaded and d.baseline and not d.progress:
                self.league_name = self.league()
                self.loaded = True
                # With no local preferences, let the provider choose the latest compatible
                # reference. Reading older plan files is only needed for explicit local recall.
                if self.last_path.exists() or protocol.read(self.path, {}).get("mode") == "Last discovery":
                    self.last = local_last(self.profile, self.league_name, d.previous)
                if self.last and next(
                    search.issues(self.last["draft"]["pairs"], d.selectors, d.fees), None
                ):
                    self.last = None
            if self.boot and d.baseline and not d.progress:
                self.startup(d, now)
            try:
                self.remember(d)
            except (OSError, ValueError, KeyError, TypeError):
                self.note = "Last discovery could not be saved. Check search history."
            key = self.identity(d, now)
            if key != self.context:
                self.invalidate()
                if key:
                    self.context = deepcopy(key._replace(revision=self.revision))
            self.receive(d, now)
            if self.context is None:
                if self.waiting and (d.progress or d.previous != self.waiting[0]):
                    self.touch()
                return
            if now >= self.until:
                self.report = None
            if self.waiting:
                self.stage_startup(d, now)
            if not self.running:
                if now >= self.until:
                    self.run()
                elif self.report and now >= self.probe:
                    self.run(check_only=True)
        except Exception as exc:
            self.report = None
            self.error = str(exc)
            self.until = now + 90
            if self.waiting:
                self.note = "Could not prepare startup. Retry or choose a search manually."
