"""Offline discovery UI tests. No shared folders, configured users or game capture."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import desk_sequence as seq
import market_search as search
import market_sequence as engine
import market_themes
import scan_desk
import scan_planner as planner
import scan_protocol as files
import sequence_panel as panel
from test_market_sequence import observation, T, board, ITEMS, D, E, C, A, V, N
from test_scan_planner import BASE, SESSION


class Immediate:
    """Let tests control delivery at the next GUI tick."""

    def __init__(self, *, target, args, daemon):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class Discovery(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "live").mkdir()
        self.settings = SimpleNamespace(session=SESSION)
        files.write(self.root / "league.json", dict(league="Test"))
        self.pool = market_themes.RECIPES["craft"]
        names = ITEMS | self.pool
        self.inputs = dict(
            catalog={},
            selectors=names,
            fees={n: 10 for n in names},
            samples=[observation(7, when=T - 60)],
            board=board(),
        )
        self.enterContext(patch("scan_planner.coverage", return_value=(names, names)))
        self.clock = self.enterContext(patch("desk_sequence.time.time", return_value=T + 100))
        self.resources = self.enterContext(patch("desk_sequence.resource_key", return_value="a"))
        self.worker = patch("desk_sequence.Thread", Immediate)
        self.worker.start()
        self.addCleanup(self.worker.stop)
        self.recommend = engine.recommend
        self.api = self.enterContext(patch("market_sequence.recommend", side_effect=self.report))
        self.d = scan_desk.Desk()
        self.d.baseline = deepcopy(BASE)
        self.d.block = ""
        self.advance(7)
        self.d.prepare()
        self.reload()
        self.doc = search.document("Custom", [(E, A)], [(E, A)], "My search", [V], [(C, N)])

    def reload(self):
        self.feed = self.d.sequence = seq.Feed(self.root, self.settings)

    def advance(self, number):
        self.d.previous = number
        files.write(self.root / "live" / "last_processed.json", dict(last_processed_id=number))

    def report(self, *, profile, settings, session, base):
        self.assertEqual((profile, settings, session), (self.root, self.settings, SESSION))
        answer = engine.sequence(
            inputs=self.inputs,
            now=self.clock.return_value,
            session=session,
            base=base,
            include=["craft"],
            prefer=sorted(self.pool),
        )
        return dict(answer, league="Test", previous=self.d.previous, notices=[], resources={})

    def tick(self, n=1):
        for _ in range(n):
            self.feed.poll(self.d)

    def test_live_contract_and_grouped_timing(self):
        selected = deepcopy(self.d.request)
        self.tick(2)
        row = panel.primary(self.feed)
        self.assertEqual(self.feed.error, "")
        self.assertEqual(seq.name(row), "Crafting")
        self.assertEqual(seq.checked(row["draft"], self.d)[1:], (21, 172))
        _, hits = scan_desk.render(self.d, T + 100)
        self.assertIn(panel.action(self.feed, "use"), [t for _, t in hits])
        self.assertEqual(self.d.request, selected)
        self.assertIsNone(self.d.active)
        self.assertFalse(self.feed.path.exists())
        self.assertFalse(self.feed.last_path.exists())

    def test_end_to_end_provider_with_local_library_and_fixture_inputs(self):
        search.Library(self.root).save(self.doc)
        self.api.side_effect = self.recommend
        self.inputs["board"]["missing_hours"] = [T - 3600]
        meta = dict(league="Test", previous=7, notices=["Hourly observation missing"], resources={})
        with (
            patch.object(market_themes, "context", return_value=(self.inputs, meta, {})) as inputs,
            patch("market_discovery.now", return_value=datetime.fromtimestamp(T + 100, timezone.utc)),
        ):
            self.tick(2)
        inputs.assert_called_once_with(self.root, self.settings, full_history=True)
        self.assertEqual(self.feed.error, "")
        report = self.feed.report
        self.assertEqual(report["saved"][0]["draft"]["title"], self.doc["title"])
        self.assertIn("Partial", panel.sources(report))
        self.assertIn("Hourly observation missing", list(panel.audit(report)))
        self.assertEqual(self.feed.until, T + 220)
        self.assertIsNone(self.d.draft)

    def test_hour_boundary_discards_old_answer_while_manual_plan_remains(self):
        self.tick(2)
        old = self.feed.report
        self.clock.return_value = T + 3601
        self.inputs["board"] = None
        self.tick()
        self.assertIsNone(self.feed.report)
        with self.assertRaises(ValueError):
            self.feed.require(self.d, old)
        self.tick()
        self.assertIsNone(self.feed.report["data_through"])
        self.assertEqual(self.api.call_count, 2)
        self.assertEqual(self.d.request["mode"], "discovery")

    def test_targeted_offers_include_valuation_books_preserve_filters_and_retime(self):
        self.d.use_search(self.doc)
        self.tick(2)
        r = self.feed.report
        self.assertEqual(r["editor"], self.doc)
        self.assertTrue(r["repeat"])
        self.assertEqual(seq.addition_base(r, self.d), r["repeat"]["draft"])
        offers = [row for row in r["markets"] if N in row["pair"]]
        selected = [next(row for row in r["additions"] if row["item"] == N), offers[0]]
        doc = seq.extend(r, selected)
        actual, count, t = seq.checked(doc, self.d)
        self.assertIn([D, N], actual["pairs"])
        self.assertNotIn([C, N], actual["pairs"])
        self.assertEqual(search.preferences(actual), search.preferences(self.doc))
        self.assertEqual(r["editor"], self.doc)
        request = planner.prepare(BASE, 7, [], draft=actual)
        self.assertEqual(count, len(request["pairs"]))
        self.assertEqual(t, planner.estimate(planner.effective(request, BASE)["trade_sessions"]))
        self.assertIn("Added", "\n".join(panel.detail(r, selected, actual)))
        self.assertIn("Retained", "\n".join(panel.detail(r, selected, actual)))
        self.assertFalse(self.d.active)

    def test_first_addition_preserves_staged_books_when_there_is_no_previous_scan(self):
        self.inputs["samples"] = []
        self.tick(2)
        base = seq.addition_base(self.feed.report, self.d)
        self.assertEqual(planner.normalize(base["pairs"]), planner.normalize(self.d.request["pairs"]))

    def test_startup_is_opt_in_and_respects_missing_saved_presets(self):
        lib = search.Library(self.root)
        lib.save(self.doc)
        original = lib.path.read_bytes()
        self.feed.save_mode("Saved / Custom")
        self.assertIsNone(self.d.draft)
        self.reload()
        self.tick(2)
        self.assertEqual(self.d.draft, self.doc)
        self.assertEqual(lib.path.read_bytes(), original)
        lib.save(dict(self.doc, title="Renamed"), self.doc)
        self.d.draft = None
        self.d.prepare()
        self.reload()
        self.tick()
        self.assertIn("unavailable", self.feed.note)
        self.assertEqual(len(self.d.request["pairs"]), 10)

    def test_intelligent_once_then_updates_do_not_replace_choice(self):
        self.feed.save_mode("Intelligent")
        self.reload()
        self.tick(2)
        self.assertEqual(len(self.d.request["pairs"]), 21)
        self.assertFalse(self.d.active)
        self.d.use_search(self.doc)
        self.tick(2)
        self.assertEqual(self.d.draft, self.doc)
        self.assertEqual(self.feed.report["editor"], self.doc)

    def test_late_answers_never_take_over(self):
        self.feed.save_mode("Intelligent")
        self.reload()
        self.tick()
        self.feed.touch()
        self.tick()
        self.assertTrue(self.feed.report)
        self.assertIsNone(self.d.draft)
        self.reload()
        self.tick()
        self.clock.return_value += 17
        self.tick()
        self.assertIsNone(self.d.draft)
        old = self.feed.report
        self.feed.change_base(self.doc)
        self.tick()
        self.feed.change_base()
        self.tick()
        self.assertIsNone(self.feed.report)
        with self.assertRaises(ValueError):
            self.feed.require(self.d, old)
        self.tick()
        self.assertNotEqual(self.feed.report["editor"], self.doc)

    def test_discard_superseded_league_session_hour_counter_and_draft(self):
        self.tick(2)
        result = self.feed.report
        for key, value in (
            ("league", "Other"),
            ("schema", "old"),
            ("session", "desk-other"),
            ("previous", 8),
            ("generated", "2020-01-01T00:00:00+00:00"),
            ("data_through", "2020-01-01T00:00:00+00:00"),
        ):
            self.assertFalse(self.feed.valid(self.d, dict(result, **{key: value}), T + 100))
        self.assertFalse(self.feed.valid(self.d, result, T + 3600))
        self.d.use_search(self.doc)
        self.assertFalse(self.feed.valid(self.d, result, T + 100))
        self.tick(2)
        broken = deepcopy(self.feed.report)
        broken["recommendations"][0]["draft"]["pinned"] = []
        with self.assertRaises(ValueError):
            seq.validate_choices(broken, self.d)

    def test_discovery_persists_only_with_matching_result_and_refresh_does_not_overwrite(self):
        self.tick(2)
        self.d.use_search(self.doc)
        request = self.d.start()
        path = planner.path(self.root, SESSION, 8)
        path.parent.mkdir()
        files.write(path, dict(scan_id=8, session=SESSION, request=request))
        self.d.record = dict(
            scan_id=8, session=SESSION, plan=dict(count=len(request["pairs"]), mode="discovery")
        )
        self.advance(8)
        self.tick()
        self.assertFalse(self.feed.last_path.exists())
        self.d.active = None
        self.d.progress = ""
        self.d.record["waiting_balance"] = True
        self.tick()
        self.assertFalse(self.feed.last_path.exists())
        self.d.record.pop("waiting_balance")
        self.tick(2)
        stored = files.read(self.feed.last_path)
        self.assertEqual(search.preferences(stored["draft"]), search.preferences(self.doc))
        self.assertEqual(self.feed.report["previous"], 8)
        self.d.draft = None
        self.d.record = {}
        self.feed.save_mode("Last discovery")
        self.reload()
        self.tick()
        self.assertEqual(self.d.draft, stored["draft"])
        self.feed.triggered(self.d, dict(mode="refresh"))
        self.advance(9)
        self.d.record = dict(scan_id=9, session=SESSION, plan=dict(mode="refresh"))
        self.tick(2)
        self.assertEqual(self.feed.report["previous"], 9)
        self.assertEqual(files.read(self.feed.last_path), stored)

    def test_never_remember_bad_scans(self):
        request = self.d.start()
        self.d.progress = ""
        self.d.active = None
        self.advance(8)
        self.d.record = dict(
            scan_id=8,
            session=SESSION,
            problem="Incomplete",
            plan=dict(mode="discovery", count=len(request["pairs"])),
        )
        self.tick(2)
        self.assertFalse(self.feed.last_path.exists())

    def test_local_repeat_after_focus_checks_with_research_offline(self):
        req = planner.prepare(BASE, 6, [], draft=self.doc)
        path = planner.path(self.root, SESSION, 7)
        path.parent.mkdir()
        files.write(path, dict(scan_id=7, session=SESSION, request=req))
        files.write(
            path.with_suffix(".result.json"),
            dict(scan_id=7, session=SESSION, plan=dict(mode="discovery", count=len(req["pairs"]))),
        )
        files.write(
            planner.path(self.root, SESSION, 8).with_suffix(".result.json"),
            dict(scan_id=8, session=SESSION, plan=dict(mode="refresh")),
        )
        self.advance(8)
        self.feed.save_mode("Last discovery")
        self.api.side_effect = OSError("offline")
        self.reload()
        self.tick(2)
        self.assertEqual(self.d.draft["pinned"], self.doc["pinned"])
        self.assertEqual(self.d.request["pairs"], req["pairs"])
        self.assertEqual(self.d.request["previous"], 8)
        self.assertFalse(self.d.active)

    def test_advice_does_not_change_candidate_or_turn_a_refresh_into_discovery(self):
        from test_desk_integration import replay

        self.d.record = replay()[3]
        self.d.record.update(scan_id=7, session=SESSION)
        self.d.ideas = self.d.record["plan"]["candidates"]
        self.d.choice = 1
        self.d.prepare()
        original = deepcopy(self.d.request)
        self.assertEqual(original["mode"], "refresh")
        self.inputs["samples"] = [dict(observation(7, T - 60, True), session=SESSION)]
        self.feed.save_mode("Intelligent")
        self.reload()
        self.tick(2)
        _, hits = scan_desk.render(self.d, T + 100)
        self.assertIn(panel.action(self.feed, "open"), [t for _, t in hits])
        self.assertTrue(self.feed.report["review"])
        self.assertEqual(self.d.request, original)
        self.assertIsNone(self.d.active)
        self.assertIsNone(self.d.draft)

    def test_resource_change_invalidates_before_replacement(self):
        self.tick(2)
        old = self.feed.report
        self.clock.return_value += 61
        self.resources.return_value = "b"
        self.tick(2)
        self.assertFalse(self.feed.report)
        self.tick()
        self.assertTrue(self.feed.report)
        self.assertIsNot(self.feed.report, old)
        self.assertEqual(self.api.call_count, 2)

    def test_offline_or_partial_never_blocks_manual_discovery(self):
        self.feed.save_mode("Intelligent")
        self.reload()
        self.api.side_effect = OSError("offline")
        self.tick(2)
        self.assertIn("offline", self.feed.error)
        self.assertIsNone(self.d.draft)
        self.assertTrue(self.d.request)
        self.api.side_effect = self.report
        self.inputs["board"] = None
        self.reload()
        self.tick(2)
        self.assertIsNone(self.d.draft)
        self.assertIn("unavailable", panel.sources(self.feed.report))
        self.assertIsNotNone(self.d.start())

    def test_slow_network_worker_does_not_block_or_spawn_parallel_requests(self):
        self.worker.stop()
        gate, started = Event(), Event()
        main = get_ident()

        def delay(**kwargs):
            started.set()
            gate.wait(2)
            self.assertNotEqual(get_ident(), main)
            return self.report(**kwargs)

        self.api.side_effect = delay
        self.tick()
        try:
            self.assertTrue(started.wait(1))
            self.tick(5)
            self.assertEqual(self.api.call_count, 1)
            self.assertIsNotNone(self.d.request)
            self.d.use_search(self.doc)
        finally:
            gate.set()
        job = self.feed.jobs.get(timeout=2)
        self.assertIsNone(job[-1])
        self.feed.jobs.put(job)
        self.d.progress = "busy"
        self.tick()
        self.assertIsNone(self.feed.report)
