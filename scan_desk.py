"""Display and select one manual request in the existing desktop alert."""
from datetime import datetime, timezone
import json
import time
import sqlite3
import csv
from typing import NamedTuple

from PIL import Image, ImageDraw

import alert_panel
import desk_decision
import desk_assessment
import desk_review
import desk_choice_panel
import desk_choices
import desk_feedback
import desk_journal
import desk_completion
import desk_holdings
import desk_observer
import desk_progress
import desk_orders
import desk_routes
import desk_poll
import desk_route_panel
import sequence_panel
import desk_catalog
import discovery_panel
import desk_quotes
import desk_pages
import desk_shortlist
import market_search
import scan_planner as planner
import scan_pause
import scan_protocol as protocol
from ascan_settings import expected_pairs
from desk_poll import desktop_file as read_json
from wallet_panel import WIDTH, BG, HEADER, TEXT, MUTED, RULE, TEAL, AMBER, GOLD, BLUE, SANS, BOLD, SERIF, font


HEIGHT = 366
EXEC_HEIGHT = 440


def names(items):
    return " → ".join(planner.label(c) for c in items)


def compact(pairs):
    return "   ".join(" / ".join(planner.label(c) for c in p) for p in pairs)


def scope(crosses):
    for label, n in planner.OPTIONS.items():
        if set(crosses) == set(planner.CROSSES[:n]):
            return label
    return "Custom"


def saved_crosses(config):
    pairs = expected_pairs(config)
    crosses = pairs.intersection(planner.CROSSES)
    return crosses if crosses and planner.markets(crosses) == pairs else None


class InterruptedChoice(NamedTuple):
    session: str
    result: tuple
    ideas: list
    choice: int | None
    awaiting: bool


def read_journal(reader, profile, identity, wallet):
    current, displayed, details = identity[:3]
    if reader:
        reader.stage("route")
    plans = desk_routes.Plans.snapshot(profile, current, displayed)
    if reader:
        reader.stage("journal")
    paired, free = 0, {}
    try:
        journal, health = desk_journal.read(profile)
        if details == "holdings":
            if reader:
                reader.stage("balances")
            desk_holdings.warm_icons(wallet)
            free = desk_journal.free_balances(profile, wallet)
        elif journal and details:
            if reader:
                reader.stage("balances")
            paired = desk_journal.latest_pair(profile)
            free = desk_journal.free_balances(profile, wallet)
    except (OSError, sqlite3.Error, csv.Error, KeyError, ValueError, TypeError, AttributeError):
        journal, health, paired = None, {"errors": ["Last reading only"]}, 0
    answer = profile, identity, wallet, plans, journal, health, paired, free
    report = desk_completion.current(profile, identity[6]) if len(identity) > 6 else None
    return (*answer, report) if report is not None else answer


class Calculation:
    """Display only. A new accepted run gets its own counter and callbacks."""
    def __init__(self, profile, state):
        self.scan = state["last_scan_id"]
        self.path = planner.path(profile, state["session"], self.scan).with_suffix(".progress.json")
        self.identity = self.key(profile, state)
        self.counts = self.missed = None
        self.waiting = self.logged = False
        self.partial = ""

    @staticmethod
    def key(profile, state):
        return profile, tuple(state.get(k) for k in ("session", "last_scan_id", "capture_id", "started", "service"))

    def accept(self, counts, error=None):
        old = self.counts
        if old and counts and (counts[1] != old[1] or counts[0] < old[0] or counts[2] < old[2]):
            counts, error = None, "inconsistent counters"
        if counts:
            self.counts, self.missed = counts, None
        elif error or old:
            if self.missed is None:
                self.missed = time.monotonic()
            if not self.logged:
                print(f"[DESK] Scan {self.scan} local update unavailable ({error or 'missing progress'}).", flush=True)
                self.logged = True

    @property
    def label(self):
        if not self.counts:
            return f"Scan {self.scan}    ·    Verifying captures and market depth"
        route, total, sizes = self.counts
        return f"Funding and sizing   ·   Route {route}/{total}   ·   {sizes:,} sizes tested"

    @property
    def delayed(self):
        return self.missed is not None and time.monotonic() - self.missed >= desk_poll.STALE_SECONDS


class Desk:
    def __init__(self, session=None):
        self.session = session
        # Only a deliberate fixed-basket selection populates crosses. A checklist
        # on the laptop is a capture baseline, never a desktop discovery choice.
        self.crosses = set()
        self.draft = self.search_view = None
        self.shelf = None
        self.catalog = desk_catalog.Browser()
        self.recalled = None
        self.discovery_selected = False
        self.sequence = None
        self.shortlist = None
        self.extras = {}
        self.option_source = {}
        self.variant = None
        self.staged = False
        self.return_view = "main"
        self.pause = None
        self.edit = None
        self.choice = None
        self.awaiting_choice = False
        self.show_outcome = False
        self.section = "Summary"
        self.result = None
        self.interrupted_choice = None
        self.record = {}
        self.ideas = []
        self.saved = self.request = self.active = None
        self.baseline = {}
        self.previous = -1
        self.wallet = {}
        self.wallet_report = lambda: None
        self.funds_for = None
        self.holdings_revision = 0
        self.goal = None
        self.source = self.target = self.picker = None
        self.page = 0
        self.refresh_coverage()
        self.gaps = False
        self.sale = 0
        self.detail = False
        self.note = self.progress = self.gold = ""
        self.calculation = self.local_error = None
        self.on_calculation = None
        self.block = "Checking laptop OCR"
        self.notice = ""
        self.notice_until = 0
        self.view = "main"
        self.offset = 0
        self.leg = 0
        self.evidence = {}
        self.editor_feed = None
        self.capture_state = {}
        self.can_cancel = self.cancelling = False
        self.queued = self.rendered_preview = None
        self.rendered_check = None
        self.attempt_key = None
        self.plans = desk_routes.Plans()
        self.marks = desk_progress.Marks()
        self.marked = None
        self.mark_problem = ""
        self.mark_history = []
        self.journal = []
        self.attempt = None
        self.health = {}
        self.paired = 0
        self.free = {}
        self.journal_at = 0
        self.journal_reader = None
        self.model = None
        self.tested = ""
        self.posting = None

    def refresh_coverage(self):
        self.selectors, self.fees = planner.coverage()
        self.supported = self.selectors & self.fees

    @property
    def review_only(self):
        return self.shelf is not None or self.view in (
            "route", "marks", "journal", "posting", "exits", "model", "sizes", "coverage", "changes", "review")

    @property
    def waiting_recheck(self):
        return self.interrupted_choice is not None and self.interrupted_choice.choice is not None

    @property
    def partial(self):
        report = self.record.get("coverage") or {}
        return report if report.get("status") == "partial" and not self.saved else None

    def warn(self, message):
        self.notice, self.notice_until = message, time.monotonic() + 10

    def observations(self, profile, changed):
        self.plans.profile = profile
        if changed:
            self.option_source = {}
            self.extras = desk_choices.options(profile, self.record, restore=self.option_source)
            self.evidence = {}
            self.attempt_key = None
            self.journal_at = 0
            try:
                self.attempt_key = desk_observer.attempt(profile, self.record)
                self.evidence = desk_quotes.load(profile, self.record)
            except (OSError, KeyError, ValueError, TypeError, IndexError, ArithmeticError, AttributeError):
                self.warn("Depth unavailable · Recheck before posting")
        if time.monotonic() < self.journal_at:
            return
        self.journal_at = time.monotonic() + (1 if self.attempt_key or self.plans.key else 5)
        identity = self.journal_identity()
        if self.journal_reader:
            if not self.journal_reader.request(profile, identity, self.wallet):
                self.journal_at = 0
        else:
            self.apply_journal(read_journal(None, profile, identity, self.wallet))

    def start_journal(self):
        self.journal_reader = desk_poll.Reader("Desk journal", read_journal)

    def journal_identity(self):
        # Reject a read begun before a local choice, even at the same result revision.
        details = "holdings" if self.picker is not None else self.view in ("journal", "exits")
        quote = None
        if self.view == "marks" and self.marked:
            quote = self.marked[1]
        elif self.view in ("route", "prices") and self.plans.key in self.plans.rows:
            quote = self.plans.rows[self.plans.key][0]
        elif self.attempt_key and (self.record.get("plan") or {}).get("mode") == "refresh":
            quote = self.record
        return (self.attempt_key, self.plans.key, details, self.result, dict(self.plans.queued),
                self.holdings_revision, quote)

    def receive_journal(self):
        reply = self.journal_reader.take()
        if reply is None:
            started = self.journal_reader.started
            if started is None or time.monotonic() - started < desk_poll.STALE_SECONDS:
                return False
        if reply is not None and reply.error is None and reply.value is not None:
            changed = self.apply_journal(reply.value)
        else:
            # A late reply (including a delayed Tk dispatch) is not order evidence.
            # Keep the last rows for review, without authorizing a saved-plan action.
            problem = "Journal delayed. Last reading only."
            changed = self.plans.problem != problem or self.funds_for is not None
            self.funds_for = None
            self.plans.problem = problem
            self.paired, self.free, self.health = 0, {}, {"errors": ["Last reading only"]}
        if changed and self.view == "prices":
            # This request alone depends on the asynchronously updated route.
            # The next normal poll can prepare it again once verified.
            if self.plans.reference_only(self.plans.key) or self.plans.key not in self.plans.available():
                self.request = None
        return changed

    def apply_journal(self, data):
        profile, identity, wallet, plans, journal, health, paired, free, *reports = data
        if identity != self.journal_identity():
            self.journal_at = 0
            return False
        def displayed():
            return (self.plans.key, self.plans.rows, self.plans.queued, self.plans.problem,
                    self.journal, self.health, self.paired, self.free, self.funds_for, self.marks.report)

        previous = displayed()
        if reports:
            self.marks.receive(reports[0])
        self.plans.apply(self, profile, plans)
        if journal is not None:
            self.journal = journal
        self.health = health
        self.paired, self.free = (paired, free) if wallet == self.wallet else (0, {})
        self.funds_for = wallet if identity[2] == "holdings" and journal is not None and wallet == self.wallet else None
        return displayed() != previous

    def journal_index(self):
        return next((i for i, v in enumerate(self.journal) if v["attempt_id"] == self.attempt), 0)

    def poll(self, profile, shared, record, saved, dismissed, capturing, *, inputs=None, failure=""):
        """Read only. A service recovery, new alert or click never starts capture."""
        watching = (desk_observer.showing_orders(self) and self.plans.key == self.attempt_key
                    and self.attempt_key in self.plans.available() and self.plans.pinned(self.attempt_key))
        # A transient share read can look like an empty alert. Keep only
        # intent. Never fall through to the discovery shortcut in the gap.
        if dismissed or saved or capturing:
            self.interrupted_choice = None
        elif not record and self.ideas:
            self.interrupted_choice = InterruptedChoice(self.record.get("session"), self.result, self.ideas,
                                                        self.choice, self.awaiting_choice)
        prior_session = self.record.get("session")
        self.saved = None if dismissed else saved
        self.record = {} if dismissed else record
        key = (self.record.get("scan_id"), self.record.get("timestamp"))
        changed = key != self.result or prior_session != self.record.get("session")
        self.result = key
        self.observations(profile, changed)
        assessment = desk_assessment.read(self.record) or {}
        invalid = assessment.get("status") == "invalid"
        self.ideas = self.record.get("plan", {}).get("candidates", []) if not saved and not invalid else []
        if changed:
            if watching and not self.record:
                self.view, self.offset = "route", 0
            keep_shortlist = (self.view == "shortlist" and self.shortlist and not (saved or dismissed or capturing)
                              and (not self.record or (self.shortlist.picked
                                   and self.shortlist.picked[0][-2:] == key)))
            keep_option = self.view == "options" and not (saved or dismissed or capturing) and (
                not self.record or self.variant and self.variant[1] == key)
            if not keep_option:
                self.variant, self.staged = None, False
            if not keep_option and not keep_shortlist and self.view not in ("journal","posting","exits","route","prices","marks"):
                self.view,self.offset,self.leg="main",0,0
            self.tested = ""
            if self.model and key[0] is not None and self.model[0] != key and not self.record.get("waiting_balance"):
                self.tested=desk_quotes.verify_model(self.model,self.record,self.evidence)
                self.model=None
            # A new result (including automatic re-sizing) must not discard edits.
            self.sale = 0
            self.detail = False
            # Preview the first replacement, but never silently repurpose the scan shortcut.
            self.awaiting_choice = bool(self.ideas and assessment.get("status") == "selection_unavailable")
            self.show_outcome = bool(assessment and not self.ideas and not saved)
            self.choice = 0 if self.ideas else None
            if self.record and self.interrupted_choice:
                session, prior, ideas, choice, awaiting = self.interrupted_choice
                if (self.record.get("session"), key, self.ideas) == (session, prior, ideas):
                    self.choice, self.awaiting_choice = choice, awaiting
                self.interrupted_choice = None
            # A delayed alert is still available for review. It must not turn an
            # explicit new search back into a recheck when the share reconnects.
            if self.discovery_selected:
                self.choice = None
                self.awaiting_choice = self.show_outcome = False
            elif self.partial and not self.ideas and self.view == "main" and not self.record.get("waiting_balance"):
                self.view = "coverage"
        if not self.ideas:
            self.awaiting_choice = False
            self.choice = None
        self.progress = self.block = self.note = self.gold = ""
        self.pause = None
        self.request = None
        previous, self.calculation = self.calculation, None
        if previous and (capturing or (inputs and previous.identity != Calculation.key(profile, inputs.state))):
            previous = None
        stage = "Local wallet"
        try:
            try:
                current = read_json(profile / "my_currency.json")
            except (OSError, ValueError):
                if self.picker is not None:
                    self.funds_for = None
                    self.holdings_revision += 1
                    self.journal_at = 0
                raise
            if self.picker is not None and current != self.wallet:
                self.funds_for = None
                self.holdings_revision += 1
                self.journal_at = 0
            self.wallet = current
            if failure:
                self.block = failure
                self.calculation = previous
                self.progress = previous.label if previous else "Capture active" if capturing else ""
                if self.shortlist:
                    self.pause_preview(capturing and failure not in (
                        "Updating scan state", "Waiting for coherent result"))
                if capturing and self.active:
                    state = self.capture_state
                    self.check_pause(profile, state, state.get("last_scan_id"))
                return
            if inputs is None:
                stage = "Shared files"
                # Synchronous entry point for offline replays. Tk supplies a snapshot.
                inputs = desk_poll.desk_inputs(profile, shared, protocol.read(shared / "run_state.json", {}))
                if previous and previous.identity != Calculation.key(profile, inputs.state):
                    previous = None
            stage = "Scan state"
            config = inputs.config
            if self.baseline and config != self.baseline:
                self.warn("Shared checklist changed · Selection kept")
            self.baseline = config
            state = inputs.state
            self.capture_state = state
            if (self.queued and state.get("session") == self.queued["session"]
                    and state.get("last_scan_id") == self.queued["scan_id"] + 1
                    and not (self.active or {}).get("preview_ref")):
                focused = planner.snapshot(profile, state["session"], state["last_scan_id"])
                if focused.get("preview_ref"):
                    self.active = focused
            if self.shortlist:
                self.shortlist.poll(state, self.record if not invalid else {})
                if self.option_source and not invalid:
                    self.shortlist.restore_choices(state, self.record, self.option_source)
            done = inputs.done
            self.previous = state.get("last_scan_id", -1)
            if state and self.interrupted_choice:
                held = self.interrupted_choice
                if self.previous != held.result[0] or state.get("session", held.session) != held.session:
                    self.interrupted_choice = None
            stage = "Local analysis status"
            last = desk_poll.processed(profile)
            stage = "Scan result"
            complete = done.get("latest_complete_scan", -1) == self.previous
            # Incomplete OCR can still produce a ranked partial discovery.
            # Only the watcher's terminal record establishes accepted coverage.
            partial_work = (complete and done.get("status") == "incomplete"
                            and done.get("session") == state.get("session")
                            and done.get("service") == state.get("service")
                            and state.get("phase") == "finished" and not state.get("handoff")
                            and (not self.active or planner.discovery(self.active))
                            and type(done.get("processed")) is int and type(done.get("expected")) is int
                            and 0 < done["processed"] < done["expected"])
            if state.get("handoff") and complete:
                self.note = f"Scan {self.previous}   ·   Early stop   ·   History only"
            elif self.partial and key[0] == self.previous:
                self.note = f"Scan {self.previous}   ·   Partial discovery"
            elif partial_work and last < self.previous:
                self.note = f"Scan {self.previous}   ·   OCR {done['processed']}/{done['expected']}   ·   Partial"
            elif done.get("status") in ("recovered", "incomplete") and complete:
                self.note = (f"Scan {self.previous}   ·   {done['status'].capitalize()} "
                             f"{done.get('processed', 0)}/{done.get('expected', 0)}   ·   History only")
            elif self.previous >= 0:
                self.note = f"Last scan   {self.previous}"
            self.block = inputs.block
            # The watcher can retire a failed run before the child creates
            # its event. Relay only its committed cursor for this exact pick.
            # A blocked desk or a transient read error is never a receipt.
            if (capturing and self.queued and state.get("handoff") and last == self.previous
                    and state.get("capture_id") == self.queued.get("capture_id")):
                import early_check
                early_check.notify(state)
            if capturing or not complete or last != self.previous:
                self.shelf = None
                self.progress = "Preparing capture"
                if state.get("handoff") and complete:
                    self.progress = f"Scan {self.previous}    ·    Saving history" if last != self.previous else "Preparing focused check"
                elif not complete and previous and state.get("phase") == "finished" and not state.get("handoff"):
                    # A missing receipt cannot revive capture or authorize a
                    # result. Preserve only the same run's local counter.
                    self.calculation, self.progress = previous, previous.label
                    self.block = self.block or "Waiting for OCR status"
                elif not complete:
                    size = len(state.get("pairs", ()))
                    processed, captured = inputs.processed, inputs.captured
                    self.progress = (f"Scan {self.previous}    ·    Captured {min(captured, size)}/{size}"
                                     f"    ·    OCR {processed}/{size}")
                    if capturing and self.active:
                        self.check_pause(profile, state, self.previous)
                elif last != self.previous:
                    self.progress = f"Scan {self.previous}    ·    Verifying captures and market depth"
                    if (not capturing and last < self.previous and planner.planned(state.get("session"))
                            and state.get("phase") == "finished" and (done.get("status") == "complete" or partial_work)
                            and (self.session is None or self.session == state["session"])):
                        self.show_calculation(profile, state, previous)
                        self.calculation.partial = self.note if partial_work else ""
                return
            self.active = None
            if self.view == "shortlist" and self.shortlist and not self.shortlist.key:
                if not self.record and self.shortlist.source:
                    self.block = "Waiting for scan result"
                    return
                self.view = "main"
            # The result may arrive one poll before capture finishes, or the
            # saved shortlist may arrive after the terminal result.
            if (self.shortlist and self.shortlist.key and self.shortlist.presented != self.shortlist.key
                    and self.view == "main"
                    and not (self.ideas or saved or self.edit is not None or self.record.get("profitable"))
                    and not self.option_source and self.show_outcome
                    and assessment.get("status") == "selection_unavailable"):
                self.shortlist.presented = self.shortlist.key
                self.view = "shortlist"
            if self.record and self.record.get("scan_id") != self.previous:
                self.record, self.ideas, self.choice = {}, [], None
                self.block = "Updating scan result"
            if saved and saved.get("Status") == "Pending" and not dismissed:
                self.block = "Check pending trade amounts or close quote"
            if self.record.get("reserved"):
                self.gold = self.evidence.get("reservation") or "Some balances unavailable for sizing"
            elif self.record.get("search") and self.record["plan"]["mode"] != "consolidate":
                stats = self.record["search"]
                self.gold = f"{stats['routes']} routes   ·   {stats['sizes']:,} sizes   ·   {stats['funded']:,} prep plans"
            self.prepare()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            if self.shortlist:
                self.pause_preview(capturing and isinstance(exc, (OSError, json.JSONDecodeError)))
            error = (stage, type(exc).__name__, getattr(exc, "winerror", None) or getattr(exc, "errno", None))
            if self.local_error != error:
                print(f"[DESK] Unavailable {error}", flush=True)
                self.local_error = error
            self.block = failure or f"{stage} unavailable"
            if previous and stage in ("Local wallet", "Local analysis status"):
                self.calculation, self.progress = previous, previous.label
            self.request = None
            if capturing and not self.progress:
                self.progress = "Capture active"

    def pause_preview(self, same_run):
        # A missing desk read may keep the last confirmed run for display.
        # The worker checks that run independently. A conflict retires it.
        state = self.capture_state
        if (same_run and planner.discovery(self.active) and state.get("phase") == "capturing"
                and state["last_scan_id"] == self.active["previous"] + 1):
            self.shortlist.poll(state, {})
        else:
            self.shortlist.poll({}, {})

    def show_calculation(self, profile, state, previous):
        self.calculation = previous or Calculation(profile, state)
        if self.on_calculation:
            if previous is None:
                self.on_calculation(self.calculation)
        else:  # Offline replay without a Tk event loop.
            try:
                _, counts = desk_poll.sizing_sample(None, profile, self.calculation.path, self.previous)
                self.calculation.accept(counts)
            except (OSError, ValueError) as exc:
                self.calculation.accept(None, type(exc).__name__)
        self.progress = self.calculation.label

    def check_pause(self, profile, state, number):
        if number is None or not planner.planned(state.get("session")):
            return
        path = scan_pause.marker(profile, state["session"], number)
        pause = protocol.read(path, {})
        if pause:
            self.pause = (path, pause["token"])
            reason = "Book unverified" if pause.get("book") else "Paused"
            self.progress = f"{reason}    ·    {pause['count']}/{len(state.get('pairs', ()))} saved"

    def prepare(self):
        self.request = self.search_view = None
        if self.view == "marks":
            return
        if self.view == "options":
            desk_choice_panel.prepare(self)
            return
        if self.view == "shortlist":
            if self.shortlist and self.baseline and not self.progress and self.edit is None:
                self.request = self.shortlist.request(self.baseline, self.previous)
            return
        if self.view == "prices":
            # Only the route enters a fresh, independently verified request.
            # Do not replace the selected plan, latest result or discovery draft.
            if self.baseline and not self.progress and self.edit is None and self.plans.key in self.plans.available():
                record, view = self.plans.rows[self.plans.key]
                if not self.plans.reference_only(self.plans.key) and not self.plans.problem:
                    self.request = planner.prepare(self.baseline, self.previous, (), record["plan"]["candidates"][0],
                                                   recheck=desk_routes.recheck_source(record, view))
            return
        if self.progress or not self.baseline or self.edit is not None or self.awaiting_choice:
            return
        if self.waiting_recheck:
            return
        if self.show_outcome and (desk_assessment.read(self.record) or {}).get("status") == "invalid":
            return
        selected = self.ideas[self.choice] if self.choice is not None else None
        if not (selected or self.target or self.draft or self.crosses):
            return
        self.request = planner.prepare(self.baseline, self.previous, self.crosses, selected,
                                       source=None if selected else self.source,
                                       target=None if selected else self.target,
                                       draft=None if selected or self.target else self.draft)
        self.search_view = self.request if planner.discovery(self.request) else None

    def discovery_document(self):
        """Keep a holding added from Sell holdings when reopening or extending discovery."""
        doc = self.draft or market_search.document("Discovery", self.crosses)
        if self.source and not self.target:
            expanded = planner.prepare(self.baseline, self.previous, self.crosses,
                                       source=self.source, draft=self.draft)
            return market_search.document(**dict(doc, pairs=expanded["pairs"]))
        return doc

    def _override_recheck(self):
        if self.interrupted_choice:
            self.interrupted_choice = self.interrupted_choice._replace(choice=None, awaiting=False)

    def use_search(self, doc, *, manual=True):
        """Stage discovery. A draft never carries live eligibility, a quote or a trigger."""
        planner.draft_pairs(doc)
        self.discovery_selected = manual
        self.recalled = None
        self._override_recheck()
        if self.sequence:
            if manual:
                self.sequence.touch()
            self.sequence.automatic = None
        self.crosses.clear()
        self.awaiting_choice = False
        self.show_outcome = False
        self.draft = doc
        # A saved or asynchronously suggested startup search may stage behind
        # a restored plan. It must never take over the display.
        self.model = None
        if self.view != "route":
            self.view = "main"
        self.edit = self.choice = self.source = self.target = self.picker = None
        self.detail = False
        self.prepare()

    def available(self, name):
        if self.funds_for != self.wallet:
            return None
        return self.free.get(name, 0)

    def offer_refresh(self):
        return self.ideas and self.choice is None and not self.target

    def open_marks(self, index):
        profile = self.plans.profile
        try:
            if self.view == "journal":
                self.mark_history = desk_progress.history(profile)
            if not self.mark_history:
                self.warn("No steps marked yet")
                return
            self.marked = desk_progress.reopen(profile, self.mark_history[index])
        except (OSError, TypeError, KeyError, IndexError, ValueError, AttributeError):
            self.mark_problem = "Marked quote unavailable. Check the saved plan."
            self.warn(self.mark_problem)
            return
        self.mark_problem = ""
        self.mark_index, self.offset, self.view = index, 0, "marks"
        self.prepare()

    def mark_step(self, target):
        if self.view == "marks":
            attempt, record = self.marked
        elif self.view in ("route", "prices") and self.plans.key in self.plans.rows:
            attempt = self.plans.key
            record = self.plans.rows[attempt][0]
        elif desk_observer.showing_orders(self):
            attempt, record = self.attempt_key, self.record
        else:
            return
        self.marks.bind(self.plans.profile, attempt, record)
        if self.marks.save(target, datetime.now(timezone.utc)):
            focus = self.marks.next_step
            self.offset = focus if focus is not None else target[2] if target[2] is not None else self.offset
            if self.view == "main":
                self.leg = self.offset

    def action(self, target):
        if self.progress:
            if self.pause and target == "cancel_capture":
                try:
                    scan_pause.request_resume(*self.pause, cancel=True)
                except (OSError, ValueError):
                    self.warn("Could not cancel. Check capture status.")
            return
        if isinstance(target, tuple) and target[0] == "marked" and self.view in ("marks", "journal"):
            self.open_marks(target[1])
            return
        if isinstance(target, tuple) and target[0] == "mark":
            self.mark_step(target)
            return
        if isinstance(target, tuple) and target[0] == "library":
            self.catalog.action(self, target)
            return
        if desk_choice_panel.action(self, target):
            return
        if isinstance(target, tuple) and target[0] == "shortlist":
            feed = self.shortlist
            if (not feed or not feed.key or target[1] != feed.key or self.saved or self.edit is not None
                    or self.picker is not None):
                return
            if len(target) == 3:
                if self.view != "shortlist" or type(target[2]) is not int or not 0 <= target[2] < len(feed.choices):
                    return
                feed.picked = feed.key, target[2]
            feed.presented = feed.key
            self.view = "shortlist"
            self.prepare()
            return
        if target == "latest_result" and self.view == "shortlist":
            self.view = "main"
            self.show_outcome = True
            if self.ideas and self.choice is None:
                self.choice = 0
                self.awaiting_choice = (desk_assessment.read(self.record) or {}).get("status") == "selection_unavailable"
            self.prepare()
            return
        if isinstance(target, tuple) and target[0] in ("route", "choice", "prices", "orders"):
            key = target[1]
            if key not in self.plans.rows or self.edit is not None:
                return
            # Retain the live editor mismatch check and fresh order grid when
            # keeping the displayed quote. An older plan can never use this path.
            live = (target == ("choice", self.attempt_key, "select")
                    and desk_observer.showing_orders(self) and desk_assessment.fresh(self.record))
            self.plans.key, self.offset, self.view = key, 0, "route"
            if target[0] == "choice":
                if not self.plans.choose(key, target[2]):
                    self.warn("Check plan status before trying again")
                elif live:
                    self.view = "main"
                    self.warn("Plan saved   ·   Waiting for the order journal")
                self.journal_at = 0
            elif target[0] == "orders" and any(v["attempt_id"] == key for v in self.journal):
                self.attempt, self.view = key, "journal"
                self.journal_at = 0
            elif target[0] == "prices":
                self.view = "prices"
            self.prepare()
            return
        if target == "repair" and self.view == "coverage" and self.partial:
            self.use_search(market_search.repair(self.partial))
            return
        if target == "detail" and self.record.get("execution_model") == 2:
            target = ("page", "main") if self.view == "review" else ("review", "Risks")
        if isinstance(target, tuple) and target[0] == "review":
            if self.view == "model":
                self.leg = 0
            self.view, self.section, self.offset = "review", target[1], 0
            return
        if isinstance(target, tuple) and target[0] == "page":
            if target[1] == "journal" and desk_observer.showing_orders(self):
                self.attempt = self.attempt_key
            if self.view == "model":
                self.leg = 0
            leaving_plan = self.view in ("route", "prices")
            self.view, self.offset = target[1], 0
            if leaving_plan:
                self.prepare()
            if self.view == "depth" and self.evidence.get("reports"):
                self.leg = self.evidence["reports"][0]["inspect_first"][0]
            if self.view in ("main", "depth"):
                self.offset = (self.leg // 4) * 4
            if self.view in ("journal", "exits"):
                self.journal_at = 0
                self.free = {}
            if self.view == "journal" and self.journal:
                self.attempt = self.journal[self.journal_index()]["attempt_id"]
            return
        if isinstance(target, tuple) and target[0] == "posting":
            self.view, self.posting = "posting", target[1]
            return
        if isinstance(target, tuple) and target[0] in ("offset", "leg"):
            if target[0] == "offset" and self.view in ("main", "depth"):
                self.leg = target[1]
            setattr(self, target[0], target[1])
            return
        if isinstance(target, tuple) and target[0] == "attempt":
            self.attempt, self.offset = target[1], 0
            return
        if isinstance(target, tuple) and target[0] == "model":
            self.view, self.offset = "model", 0
            self.leg = target[1]
            return
        if target == "recheck":
            # Only the original route is eligible for a focused scan. Proposed
            # terms stay in this process, never in the request or matching log.
            self.model = (self.result, self.record["session"], self.evidence["models"][self.leg]["terms"])
            self.view, self.offset, self.leg = "main", 0, 0
            return
        if target == "exit_scan":
            o = self.journal[self.journal_index()]["orders"][-1]
            if o["take"] in planner.ANCHORS:
                self.view, self.model, self.picker = "main", None, o["give"]
                self.action(("convert", o["take"]))
            else:
                self.use_search(market_search.document("Check exit", [(o["give"], o["take"])]))
            return
        if target in ("discover", "markets", "portfolio", "detail", "candidates") or type(target) is int:
            self.view, self.offset, self.leg = "main", 0, 0
            self.model = None
        if target == "markets":
            self.edit = self.crosses.copy()
        elif target == "portfolio":
            self.refresh_coverage()
            self.funds_for = None
            self.holdings_revision += 1
            self.journal_at = 0
            self.edit = self.crosses.copy()
            self.page = 0
            self.gaps = False
            self.picker = self.source or ""
        elif target == "gaps":
            self.page = 0
            self.gaps = not self.gaps
            self.picker = ""
        elif target in ("back", "more"):
            self.picker = ""
            self.page += 1 if target == "more" else -1
        elif isinstance(target, tuple) and target[0] == "asset":
            self.picker = target[1]
        elif isinstance(target, tuple) and target[0] == "convert":
            if self.edit is not None and (self.picker not in self.supported or
                    (target[1] and (target[1] not in planner.ANCHORS or target[1] == self.picker
                                    or not self.wallet.get(self.picker) or self.available(self.picker) == 0))):
                return
            if not target[1] and not (self.draft or self.crosses):
                self.warn("Choose a discovery search first")
                return
            if not target[1] and self.draft:
                extras = planner.prepare(
                    self.baseline, self.previous, self.crosses, source=self.picker, draft=self.draft
                )
                try:
                    market_search.document(
                        "Portfolio",
                        extras["pairs"],
                        excluded=self.draft.get("excluded", ()),
                        exclude_pairs=self.draft.get("exclude_pairs", ()),
                    )
                except ValueError:
                    self.warn("Filters conflict · Restore in Edit search")
                    self.picker = None
                    return
            self.awaiting_choice = False
            self._override_recheck()
            self.source, self.target = self.picker, target[1]
            self.recalled = None
            self.discovery_selected = not self.target
            self.edit = self.picker = self.choice = None
            self.detail = False
        elif isinstance(target, tuple) and target[0] == "sale":
            self.sale = target[1]
        elif target == "detail":
            self.detail = not self.detail
            if self.detail and self.evidence.get("reports"):
                self.leg = self.evidence["reports"][self.choice]["inspect_first"][0]
                self.offset = (self.leg // 4) * 4
        elif target == "cancel":
            self.edit = self.picker = None
        elif target == "apply" and self.edit:
            self._override_recheck()
            self.awaiting_choice = self.show_outcome = False
            self.draft = None
            self.crosses, self.edit, self.choice = self.edit, None, None
            self.target = self.source = None
            self.detail = False
        elif target == "candidates" and self.ideas:
            self.discovery_selected = False
            self.choice = 0
            self.awaiting_choice = (desk_assessment.read(self.record) or {}).get("status") == "selection_unavailable"
        elif target == "discover":
            self.discovery_selected = bool(self.draft or self.crosses)
            self._override_recheck()
            self.show_outcome = False
            self.awaiting_choice = False
            self.choice = self.target = self.source = None
            self.detail = False
        elif target == "shared" and self.edit is not None:
            self.edit = saved_crosses(self.baseline) or self.edit
        elif target in planner.OPTIONS:
            self.edit = set(planner.CROSSES[: planner.OPTIONS[target]])
        elif isinstance(target, tuple) and self.edit is not None:
            self.edit.symmetric_difference_update([target])
        elif type(target) is int and 0 <= target < len(self.ideas):
            self.discovery_selected = False
            self.awaiting_choice = False
            self.choice = target
            self.target = None
        self.prepare()

    def start(self):
        if self.awaiting_choice and self.view not in ("prices", "shortlist", "options"):
            self.warn("Select an alternative to stage its recheck.")
            return None
        if self.review_only:
            self.warn("Return to your plan before scanning")
            return None
        if self.block or self.progress or not self.request or self.edit is not None:
            return None
        self.notice_until = 0
        self.active = self.request
        self.discovery_selected = False
        self.recalled = None
        if self.view in ("prices", "shortlist", "options"):
            self.view = "main"
            self.model = None
        if self.sequence:
            self.sequence.triggered(self, self.request)
        self.progress = "Preparing capture"
        return self.active


def panel(height=HEIGHT):
    """Shared native-size canvas, fonts and hit regions for desk views."""
    image = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(image)
    hits = []

    def text(x, y, content, size=15, color=TEXT, face=SANS, *, right=False, limit=742):
        while size > 11 and draw.textlength(content, font=font(face, size)) > limit:
            size -= 1
        if draw.textlength(content, font=font(face, size)) > limit:
            # The market list can be thousands of characters. Measure only
            # logarithmically many prefixes when redrawing between previews.
            lo, hi = 0, len(content)
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if draw.textlength(content[:mid]+"…", font=font(face, size)) <= limit:
                    lo = mid
                else:
                    hi = mid
            content = content[:lo]+"…"
        draw.text((x, y), content, font=font(face, size), fill=color, anchor="rm" if right else "lm")

    def button(x, y, w, title, action, active=False):
        box = (x, y, x+w, y+32)
        draw.rounded_rectangle(box, radius=4, fill="#343023" if active else HEADER,
                               outline=GOLD if active else RULE)
        size = 14
        while size > 10 and draw.textlength(title, font=font(BOLD, size)) > w-8:
            size -= 1
        draw.text((x+w/2, y+15), title, font=font(BOLD, size),
                  fill=GOLD if active else TEXT if action is not None else MUTED, anchor="mm")
        if action is not None:
            hits.append((box, action))

    def rule(y):
        draw.line((26, y, 774, y), fill=RULE)

    return image, desk_pages.Paint(text, button, rule, draw, hits)


def render(desk, now=None):
    """Return the panel and its actual hit regions in unscaled design coordinates."""
    desk.rendered_preview = desk.submitted_preview = None
    expanded = (not desk.progress and desk.edit is None and desk.picker is None and not desk.shelf
                and (desk_observer.showing_orders(desk) or desk.view == "marks"
                     or desk.view in ("route", "prices") and desk.plans.key in desk.plans.rows))
    image, paint = panel(EXEC_HEIGHT) if expanded else panel()
    text, button, rule, draw, hits = paint

    def market_label(groups):
        n = len(protocol.pairs(dict(trade_sessions=groups)))
        return f"{n} markets   ·   ~{desk_pages.duration(planner.estimate(groups))}"

    if desk.shelf and not desk.progress:
        discovery_panel.library(paint, desk)
        return image, hits
    if desk.picker is not None:
        desk_holdings.render(paint, desk, image, time.time() if now is None else now)
        return image, hits
    if desk.edit is not None:
        text(26, 27, "Discovery markets", 23, GOLD, SERIF)
        if desk.edit:
            groups = planner.sessions(planner.markets(desk.edit))
            text(774, 27, market_label(groups), 18, TEAL, BOLD, right=True)
        for i, (name, n) in enumerate(planner.OPTIONS.items()):
            caption = "Legacy A + V" if name == planner.LEGACY_BASKET else name
            button(26+i*130, 56, 119, f"{caption}  ·  {len(planner.markets(planner.CROSSES[:n]))}",
                   name, name == scope(desk.edit))
        if desk.baseline and (saved_set := saved_crosses(desk.baseline)):
            button(655, 56, 119, f"Shared  ·  {len(planner.markets(saved_set))}", "shared")
        text(26, 113, "CROSS MARKETS    /    BOTH DIRECTIONS", 13, MUTED, BOLD)
        for i, pair in enumerate(planner.CROSSES):
            x, y = 26 + 251*(i%3), 132 + 44*(i//3)
            checked = pair in desk.edit
            button(x, y, 236, compact([pair]), pair, checked)
            if checked:
                draw.line([(x+16, y+16), (x+21, y+21), (x+30, y+11)], fill=GOLD, width=2)
        rule(228)
        text(26, 250, "DIVINE BENCHMARKS    /    INCLUDED AUTOMATICALLY", 13, MUTED, BOLD)
        marks = [c for c in planner.SHORT if any(c in edge for edge in desk.edit)]
        text(26, 277, "     ".join(planner.SHORT[c] for c in marks) or "Select a cross market.", 18)
        text(26, 332, "Use the selected markets without a portfolio add-on.", 15, MUTED)
        button(525, 317, 94, "Cancel", "cancel")
        button(632, 317, 142, "Use selection", "apply" if desk.edit else None, bool(desk.edit))
        return image, hits

    record = desk.record
    current = time.time() if now is None else now
    expired, age = False, ""
    if record.get("oldest_utc"):
        try:
            seconds = current - desk_quotes.stamp(record["oldest_utc"])
        except (ValueError, TypeError, OSError, OverflowError):
            seconds = -1
        expired = not 0 <= seconds < protocol.QUOTE_TTL
        age = f"Oldest quote {desk_pages.duration(seconds)} ago" if seconds >= 0 else "Check quote clock"
    if desk.view == "options" and not desk.progress and not desk.saved:
        desk_choice_panel.draw(paint, desk, current)
        return image, hits
    if desk.view == "shortlist" and desk.shortlist and desk.shortlist.key and not desk.progress and not desk.saved:
        desk_shortlist.draw(paint, desk, current)
        return image, hits
    if expanded and desk.view in ("route", "prices", "marks"):
        desk_route_panel.draw(paint,desk,current)
        return image,hits
    assessment = desk_assessment.read(record)
    if desk.show_outcome and assessment and not desk.progress and not desk.saved and assessment["status"] == "invalid":
        text(26, 38, "Quote unavailable", 22, AMBER, SERIF)
        text(26, 86, "The execution assessment could not be verified. Start a new discovery.", 16)
        button(26, 126, 144, "Discovery", "discover")
        return image, hits
    if desk.view == "review" and assessment and not desk.progress:
        desk_review.details(paint, desk, assessment, age)
        return image, hits
    if desk.view == "changes" and desk_assessment.official(record) and not desk.progress:
        desk_orders.changes(paint, desk)
        return image, hits
    if desk_observer.showing_orders(desk):
        desk_pages.forecast(paint,desk,current,age,expired)
        return image,hits

    plan = desk.active if desk.progress else desk.request
    if (not plan and desk.block and not desk.progress and desk.search_view
            and desk.view == "main" and desk.draft
            and not desk.waiting_recheck
            and desk.choice is None and not desk.target and not desk.show_outcome):
        # Presentation only during an unavailable read. Desk.start still
        # requires a new request from a coherent snapshot.
        plan = desk.search_view
    reviewing = bool(assessment and desk.ideas and desk.choice is not None and not desk.progress
                     and not desk.target and desk.view == "main")
    title = ("Selection lost" if reviewing and assessment["status"] == "selection_unavailable" else
             "Consolidation" if plan and plan.get("target") else
             "Discovery results" if desk.choice is not None and not desk.progress and desk.view == "main" else
             "Focused recheck" if desk.waiting_recheck or (plan and plan["selected"]) else
             sequence_panel.selected_title(desk.draft) if desk.draft else
             scope(desk.crosses)+" discovery" if desk.crosses else "Discovery")
    draw.rectangle((0, 0, WIDTH, 72), fill=HEADER)
    text(26, 24, title, 22, GOLD, SERIF, limit=278)
    if plan:
        markets = market_label(planner.effective(plan, plan["baseline"])["trade_sessions"])
        if reviewing or title == "Discovery results":
            text(251, 25, "Recheck    " + markets, 15, TEXT, BOLD, limit=227)
        else:
            text(320, 25, markets, 16, TEXT, BOLD, limit=173)
    action = "Recheck route" if plan and plan.get("selected") else "Scan sale" if desk.target else "Start discovery"
    status = desk.block or ("Stopping" if desk.cancelling else
                           "Waiting for scan result" if desk.waiting_recheck else
                           "Select a row to stage recheck" if desk.awaiting_choice and reviewing else
                           "Input paused" if desk.pause else "Calculating" if desk.calculation else
                           "Scanning" if desk.progress else
                           "Review only" if desk.review_only else
                           "Ctrl+Shift+F8    " + action if plan else "No search staged")
    text(774, 25, status, 15, AMBER if desk.block or desk.pause else TEAL, BOLD, right=True, limit=286)
    scope_label = "Owned holdings   ·   Full session gold"
    if plan and plan.get("source"):
        scope_label = (names([plan["source"], plan["target"]]) if plan["target"] else
                       "Including " + planner.label(plan["source"]))
    if desk.progress:
        text(26, 55, scope_label, 15, MUTED, limit=290)
        if desk.can_cancel:
            button(309, 37, 207, "Stopping…" if desk.cancelling else "Cancel scan   (Pause key)",
                   None if desk.cancelling else "stop_capture")
    else:
        if desk.sequence:
            title = (
                sequence_panel.label(desk.sequence) if desk.ideas and desk.choice is not None else "Startup"
            )
            button(26, 37, 119, title, sequence_panel.action(desk.sequence, "open"))
        else:
            button(26, 37, 119, "Searches", "markets")
        button(152, 37, 104, "Sell holdings", "portfolio")
        button(263, 37, 162, "Order activity", ("page","journal"),desk.view in ("journal","posting","exits"))
    warning = time.monotonic() < desk.notice_until
    gold = desk.gold
    if reviewing and desk.awaiting_choice and assessment["inventory_comparison"]:
        retained = desk_pages.amounts(assessment["inventory_comparison"]["retained"])
        gold = f"Original model    ·    Unsold    {retained}"
    if plan and plan.get("source"):
        gold = scope_label
    stamp = (desk.record.get("gold_read") or {}).get("confirmed_utc") if plan and plan.get("selected") else None
    if stamp and not desk.progress:
        seconds = max(0, int((now if now is not None else time.time()) - datetime.fromisoformat(stamp).timestamp()))
        if not desk.record.get("reserved"):
            gold = f"Sized with {desk.record['gold_read']['balance']:,} gold   ·   Read {desk_pages.duration(seconds)} ago"
    report = desk.partial
    option = desk_choice_panel.target(desk) if (
        desk.view == "main" and not desk.progress and not warning
        and (desk.choice is not None or desk.show_outcome)) else None
    if option:
        both = "backup" in desk.extras and desk.choice in desk.extras
        label = "Size / Backup" if both else "Backup route" if option[2] == "backup" else "Same route"
        button(432, 37, 144, label, option)
    if report and not desk.progress and (not warning or desk.view == "coverage"):
        summary = f"Partial discovery    {report['verified']}/{report['requested']} verified"
        if option:
            button(584, 37, 190, f"Partial {report['verified']}/{report['requested']}   ·   Gaps", ("page", "coverage"), True)
        else:
            button(444, 37, 330, summary + "    ·    Review gaps", ("page", "coverage"), True)
    elif (desk.shortlist and desk.shortlist.key and desk.view == "main"
          and not (desk.progress or desk.saved or warning)):
        button(584, 37, 190, f"Shortlist    ·    Scan {desk.shortlist.source[0]}",
               ("shortlist", desk.shortlist.key), True)
    elif option:
        if stamp and not desk.record.get("reserved"):
            gold = f"{desk.record['gold_read']['balance']:,} gold  ·  {desk_pages.duration(seconds)} ago"
        text(774, 55, gold, 14, MUTED, right=True, limit=188)
    else:
        text(774, 55, desk.notice if warning else gold, 14, AMBER if warning else MUTED,
             right=True, limit=326)
    result = record.get("plan", {})
    selected = result.get("selected")
    number = record.get("scan_id")
    if desk.progress:
        if desk.cancelling:
            text(26, 128, "Stopping at a safe point", 22, GOLD, BOLD)
            text(26, 174, "Saved captures stay in history. No orders are cancelled.", 16, TEXT)
            text(26, 220, desk.progress, 16, MUTED)
            return image, hits
        if desk.queued and not desk.pause and not (plan or {}).get("preview_ref"):
            item = desk.queued["item"]
            candidate = item["candidate"]
            text(26, 130, f"Focused check queued   ·   {chr(65 + item['index'])}", 22, TEAL, BOLD, limit=343)
            quote = desk_decision.figure(candidate["profit"], 5)
            text(774, 130, f"{quote} Div quoted   ·   {candidate['gold']:,} gold", 17, BLUE, BOLD,
                 right=True, limit=390)
            text(26, 184, desk_shortlist._route(candidate), 18, TEXT, BOLD, limit=748)
            saving = bool(desk.capture_state.get("handoff"))
            text(26, 230, "Keep PoE focused. Waiting for OCR and the saved discovery result." if saving else
                 "Keep PoE focused. Finishing this market and saving the captured books.", 16, MUTED)
            text(26, 309, desk.block or desk.progress, 16, GOLD)
            return image, hits
        if desk.shortlist and not desk.pause and planner.discovery(plan):
            value = desk.shortlist.preview
            if value and value["scan_id"] == plan["previous"] + 1:
                waiting = desk.block or value.get("waiting")
                desk.submitted_preview = value
                if not waiting:
                    desk.rendered_preview = value
                desk_shortlist.progress(paint, desk, value, current, waiting)
                return image, hits
            if desk.shortlist.reason and not desk.block:
                text(26, 128, desk.progress, 22, TEXT, BOLD)
                text(26, 173, f"{desk.shortlist.reason}   ·   Discovery continues", 17, MUTED)
                return image, hits
        text(26, 128, desk.progress, 22, TEXT, BOLD)
        if desk.pause:
            text(26, 173, "Close the exchange. Return to the trader with PoE focused.", 17, TEXT)
            text(26, 220, "Ctrl + Shift + F8    Resume remaining markets", 18, GOLD, BOLD)
            text(26, 323, "Cancelling keeps the saved captures for history only.", 16, MUTED)
            if not desk.can_cancel:
                button(622, 307, 152, "Cancel scan", "cancel_capture")
            return image, hits
        computing = desk.calculation is not None or "Verifying" in desk.progress
        if desk.calculation and desk.calculation.waiting:
            text(26, 173, "Last local update. Waiting for the shared result.", 17, MUTED)
        elif desk.calculation and desk.calculation.delayed:
            text(26, 173, "Local progress delayed. Waiting for a verified result.", 17, AMBER)
        elif desk.calculation and desk.block:
            text(26, 173, "Local progress only. Waiting for a verified result.", 17, MUTED)
        else:
            text(26, 173, "Checking whole quantities, exchange fees and remaining liquidity." if computing else
                 "Keep PoE 2 focused and the controls clear until capture ends.", 17, MUTED)
        if plan:
            text(26, 223, compact(plan["pairs"]), 16, BLUE)
        if desk.calculation and desk.calculation.partial:
            text(26, 323, desk.calculation.partial + "   ·   Verified markets only", 16, MUTED)
        else:
            text(26, 323, "Ranking by quoted Div per million gold." if computing else
                 "Checking each captured order book.", 16, MUTED)
        return image, hits

    if desk.view in ("journal","posting","exits"):
        desk_pages.journal(paint,desk,now if now is not None else time.time(),age,expired)
        return image,hits
    if report and desk.view == "coverage":
        chosen, marks, _ = planner.draft_pairs(market_search.repair(report))
        desk_pages.gaps(paint, record, desk.offset, age, len(chosen | marks))
        return image, hits
    if record.get("waiting_balance"):
        text(26,105,f"Scan {number}   ·   Books saved",19,GOLD,BOLD)
        text(774,105,age,15,AMBER if expired else MUTED,right=True)
        text(26,162,record["problem"],17,TEXT)
        text(26,214,"Sizing resumes when balances are confirmed. No new capture required.",16,MUTED)
        return image,hits
    if (desk_assessment.official(record) and desk.view in ("depth","sizes","model")
            and (desk.choice is not None or (desk.saved or {}).get("Status") == "Pending")):
        desk_pages.forecast(paint,desk,now if now is not None else time.time(),age,expired)
        return image,hits
    if desk.saved and (not desk.discovery_selected or desk.saved.get("Status") == "Pending"):
        feedback = None
        if desk.saved.get("Status") == "Pending" and desk_feedback.saved_for(desk.saved, record):
            feedback = desk_feedback.current(desk, current)
        finished = (desk_feedback.saved_for(desk.saved, record) and desk.attempt_key
                    and record.get("best_loop", {}).get("orders")
                    and desk_orders.bind(desk, desk.attempt_key, record, saved=True))
        image.paste(alert_panel.render(record, desk.saved, now=datetime.fromtimestamp(now).astimezone()
                                       if now is not None else None, feedback=feedback, finished=finished), (0, 76))
        if desk.sequence and desk.saved.get("Status") != "Pending":
            text(26, 337, "Trade history keeps this review. New discovery", 15, MUTED)
            button(488, 321, 130, "Recent", ("library", "Recent"))
            button(626, 321, 148, "Favorites", ("library", "Favorites"))
        else:
            text(26, 343, "Trade history keeps the forecast and observed changes.", 15, MUTED)
        return image, hits

    if desk.target:
        text(26, 99, "Consolidate   ·   "+names([desk.source, desk.target]), 19, GOLD, BOLD, limit=500)
        if (result.get("source"), result.get("target")) != (desk.source, desk.target):
            text(26, 147, record.get("problem") or "Scan for direct and intermediate conversions.", 17, MUTED)
        else:
            text(774, 99, age, 15, AMBER if expired else MUTED, right=True)
            sales = result["sales"]
            if not sales:
                text(26, 160, "No whole-unit conversion fits the available depth, gold and balance.", 17, AMBER)
            for i, sale in enumerate(sales):
                y = 134+35*i
                hits.append(((20,y-15,780,y+15), ("sale", i)))
                draw.rectangle((20,y-15,780,y+15), fill="#20312e" if desk.sale==i else HEADER)
                text(29,y,names(sale["route"]),16,TEAL if desk.sale==i else TEXT,BOLD,limit=320)
                text(770,y,f"Give {sale['spent']:,}     Get {sale['received']:,}     "
                     f"{sale['remaining']:,} left     {sale['gold']:,} gold",16,GOLD,BOLD,right=True,limit=395)
            if sales:
                sale = sales[desk.sale]
                for i, order in enumerate(sale["orders"]):
                    text(26, 243+26*i, f"{i+1}     {order['offered']:,} {planner.label(order['give'])}   →   "
                         f"{order['requested']:,} {planner.label(order['take'])}      {order['fee']:,} gold",17)
                text(26, 304, f"Portfolio mark change {sale['mark_change']:.4f} Div   ·   Alternatives, choose one.",
                     15,MUTED)
        text(26,343,"Verify prices manually. Conversion proceeds stay out of trade income.",15,MUTED)
        return image,hits
    if reviewing:
        desk_review.candidates(paint, desk, assessment, age, expired, warning)
        return image, hits
    if assessment and desk.show_outcome and not desk.ideas and desk.view == "main" and not desk.target:
        desk_review.empty(paint, desk, assessment, age)
        return image, hits
    lost = bool(selected and not desk.ideas and not record.get("problem") and not record.get("profitable"))
    if lost and not assessment and not plan:
        if desk.sequence:
            discovery_panel.tabs(paint)
        text(26, 119, f"Scan {number}    ·    Selected route no longer qualifies", 17, AMBER, BOLD)
        text(26, 139, "No orders to place. Choose a discovery search.", 16, TEXT)
        button(26, 169, 130, "Edit search", "markets", True)
        if desk.sequence:
            sequence_panel.strip(paint, desk)
        return image, hits
    if desk.ideas and desk.choice is not None and desk.detail:
        if desk.evidence.get("reports"):
            desk_pages.depth(paint,desk,now if now is not None else time.time(),discovery=True)
            return image,hits
        c = desk.ideas[desk.choice]
        text(26,104,"Verify manually   ·   Discovery estimate",19,AMBER,BOLD)
        text(774,104,age,15,AMBER if expired else MUTED,right=True)
        preview = result["previews"][desk.choice]
        spacing = min(32, 166/len(preview))
        size = min(16, int(spacing*.78))
        for i, order in enumerate(preview):
            y = 135 + spacing*i
            prep = i < c["funding"]
            if i % 2 == 0:
                draw.rectangle((20,y-spacing/2,780,y+spacing/2-1),fill=HEADER)
            text(29,y,f"{i+1}    "+("Prep" if prep else "Trade"),size,AMBER if prep else MUTED,BOLD)
            text(116,y,f"{order['offered']:,} {planner.label(order['give'])}",size,TEXT,BOLD,limit=219)
            text(345,y,"→",size,MUTED)
            text(391,y,f"{order['requested']:,} {planner.label(order['take'])}",size,TEXT,BOLD,limit=238)
            text(770,y,f"{order['fee']:,} gold",size,GOLD,right=True,limit=130)
        if "portfolio_change" in c:
            text(26,304, f"Quoted change {c['portfolio_change']:.4f} Div    ·    Trade quote {c['profit']:.4f} Div"
                 f"    ·    Prep {c['funding_gold']:,} gold",15,BLUE,limit=610)
        text(26,334,"Refresh for a new quote and automatic trade matching.",15,MUTED)
        button(660,316,113,"Back","detail")
        return image,hits
    if desk.ideas and desk.choice is not None:
        label = ("Selected route lost    ·    Choose another to recheck" if selected else
                 "Discovery estimates    ·    Select a route to recheck")
        if report:
            gap = next(m for m in report["markets"] if m["status"] != "verified")
            label = gap["reason"] + "    ·    " + " / ".join(map(planner.label, gap["pair"]))
        text(26, 98, f"Scan {number}    /    {label}", 17, AMBER if expired or selected or report else TEAL,
             BOLD, limit=530)
        text(774,98,age,15,AMBER if expired else MUTED,right=True,limit=210)
        for x, label in ((26, "CANDIDATE"), (456, "START"), (563, "QUOTE · DIV"),
                         (666, "GOLD"), (770, "DIV / M GOLD")):
            text(x, 136, label, 13, MUTED, BOLD, right=x > 26)
        rule(151)
        for i, c in enumerate(desk.ideas):
            y = 175+i*42
            box = (20, y-19, 780, y+19)
            active = desk.choice == i
            draw.rectangle(box, fill="#20312e" if active else HEADER)
            hits.append((box, i))
            route = c["route"]
            funding = f"   ·   {c['funding']} prep" if c.get("funding") else ""
            path = ("●    " if active else "○    ")+names(route + route[:1])+funding
            ink = TEAL if active else TEXT
            if desk_decision.fits(path, 325):
                text(29, y, path, 17, ink, BOLD, limit=325)
            else:
                first, *rest = desk_decision.split_lines(path, 325)
                text(29, y-9, first, 13, ink, BOLD, limit=325)
                text(29, y+8, " ".join(rest), 13, ink, BOLD, limit=325)
            start = f"{c['investment']:,} {planner.label(route[0])}"
            if desk_decision.fits(start, 93):
                text(456, y, start, 16, TEXT, BOLD, right=True, limit=93)
            else:
                # First currency is already named by the route.
                text(456, y, f"{c['investment']:,}", 16, TEXT, BOLD, right=True, limit=93)
            for x, v, color in ((563, desk_decision.figure(c["profit"], 6), BLUE),
                                (666, f"{c['gold']:,.0f}", GOLD),
                                (770, desk_decision.figure(c["efficiency"], 3), TEXT)):
                text(x, y, v, 16, color, BOLD, right=True, limit=93)
        rule(290)
        risk, color = desk_orders.risk_line(desk.evidence, desk.choice, time.time() if now is None else now)
        text(26, 309, risk, 15, color, BOLD, limit=596)
        if plan:
            ex = desk_decision.equivalent(desk.ideas[desk.choice]["profit"], (record.get("rates") or {}).get(planner.EX))
            text(26, 340, f"Estimate only    ·    {ex} Ex equivalent    ·    Recheck before trading", 15, MUTED, limit=590)
            if plan["selected"] and result.get("previews"):
                button(634,307,140,"Quote details" if report else "Order details","detail")
    elif plan:
        early_stop = result.get("mode") == "early_stop" or bool(record.get("handoff"))
        if early_stop:
            note = f"Scan {number} stopped early   ·   No focused result   ·   History only"
        elif record.get("problem") and "History only" not in desk.note:
            note = f"Scan {number} skipped    ·    {record['problem']}"
        elif report:
            note = f"Scan {number}    ·    " + ("Partial discovery" if desk.ideas else
                    "No independent candidate in the verified markets")
        elif result and not desk.ideas:
            note = f"Scan {number}    ·    " + (
                    "Route lost. Recheck another choice in Shortlist or start discovery."
                    if lost and desk.shortlist and desk.shortlist.key else
                    "Selected route lost. No orders to place. Choose a new discovery." if lost else
                    "No positive quote within available gold" if record.get("over_budget") else "No positive quote")
        else:
            note = desk.note or "Ready for your first discovery"
        groups = planner.effective(plan, desk.baseline)["trade_sessions"]
        if desk.sequence:
            feed = desk.sequence
            hint = sequence_panel.recall_label(desk) or feed.note
            if (
                not hint
                and not record.get("problem")
                and (not result or desk.ideas)
                and "History only" not in desk.note
            ):
                hint = (f"{len(groups)-4} more groups in Edit search" if len(groups) > 4
                        else "Edit search to change markets, pins or exclusions")
                if feed.automatic and desk.draft == feed.automatic[1] and not desk.source:
                    hint = "Startup selection   ·   " + hint
            discovery_panel.tabs(paint)
            if planner.discovery(plan) and (early_stop or record.get("problem") or "History only" in desk.note):
                text(26, 117, "SELECTED SEARCH", 13, TEAL, BOLD, limit=155)
                text(774, 117, note, 14, AMBER, BOLD, right=True, limit=579)
            else:
                text(26, 117, note if lost else hint or note, 15, AMBER if lost or feed.note or record.get("problem") else MUTED, BOLD)
            if sequence_panel.coverage(paint, plan["pairs"]):
                sequence_panel.strip(paint, desk)
                return image, hits
            for x, s in ((26, "HAVE"), (223, "WALLET"), (253, "WANT"), (771, "MARKETS")):
                text(x, 138, s, 12, MUTED, BOLD, right=x in (223, 771))
            rule(148)
            for i, group in enumerate(groups[:4]):
                have, targets = group["base_currency"], group["target_currencies"]
                y = 159 + i * 17
                text(26, y, planner.label(have), 15, TEXT, BOLD, limit=140)
                text(223, y, f"{desk.wallet.get(have,0):,}", 15, BLUE, BOLD, right=True, limit=54)
                summary = "    ".join(planner.label(t) for t in targets[:4])
                if len(targets) > 4:
                    summary += f"    ·    {len(targets)-4} more"
                text(253, y, summary, 15, limit=447)
                text(771, y, str(len(targets)), 15, MUTED, right=True)
            sequence_panel.strip(paint, desk)
            return image, hits
        text(26, 99, note, 17, AMBER if record.get("problem") or (result and not desk.ideas) else TEXT, BOLD)
        for x, s in ((26, "HAVE"), (255, "WALLET"), (300, "WANT"), (771, "MARKETS")):
            text(x, 137, s, 13, MUTED, BOLD, right=x in (255, 771))
        rule(152)
        for i, group in enumerate(groups[:4]):
            have, targets = group["base_currency"], group["target_currencies"]
            y = 172 + i*33
            text(26, y, have, 16, TEXT, BOLD, limit=170)
            text(255, y, f"{desk.wallet.get(have, 0):,}", 16, BLUE, BOLD, right=True)
            text(300, y, "      ".join(planner.label(t) for t in targets), 16, limit=420)
            text(771, y, str(len(targets)), 16, MUTED, right=True)
        rule(297)
        text(26, 319, f"{len(groups)-4} more groups · Edit search shows the full order" if len(groups)>4
             else "Each market covers both directions. Ranking uses quoted Div per million gold.", 15, MUTED)
        text(26, 345, "Stand by Ange with panels closed. Discovery finds candidates. Recheck one to see orders.", 15, TEAL)
    elif desk.sequence:
        sequence_panel.unstaged(paint, desk)
    else:
        text(26, 123, "No scan prepared. Check the desktop and laptop connection.", 18, MUTED)
    return image, hits
