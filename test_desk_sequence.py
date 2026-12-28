"""Offline discovery UI tests. No shared folders, configured users or game capture."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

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

    def report(self, *, profile, settings, session, base, policy="adaptive"):
        self.assertEqual(policy, "adaptive")
        self.assertEqual((profile, settings, session), (self.root, self.settings, SESSION))
        answer = engine.sequence(
            inputs=self.inputs,
            now=self.clock.return_value,
            session=session,
            base=base,
            include=["craft"],
            policy=policy,
            prefer=sorted(self.pool),
        )
        return dict(answer, league="Test", previous=self.d.previous, notices=[], resources={})

    def tick(self, n=1):
        for _ in range(n):
            self.feed.poll(self.d)

    def test_staged_uneven_coverage_and_stopped_discovery_are_distinct(self):
        self.tick(2)
        doc = search.document("Open catalog", [(D, E), (D, C), (E, C), (C, A), (D, A)])
        self.d.use_search(doc)
        self.d.record = dict(scan_id=7, handoff={"boundary": 3}, profitable=False,
                             plan=dict(mode="early_stop", candidates=[]))
        self.d.note = "History only"
        import PIL.ImageDraw
        draw = PIL.ImageDraw.ImageDraw.text
        labels = []

        def observe(obj, point, title, *args, **kw):
            labels.append(title)
            return draw(obj, point, title, *args, **kw)

        with patch.object(PIL.ImageDraw.ImageDraw, "text", observe):
            scan_desk.render(self.d)
            self.assertIn("SELECTED SEARCH", labels)
            self.assertTrue(any(s.endswith("Div/Chaos") and A in s for s in labels))
            self.assertTrue(any("No focused result" in s for s in labels))
            self.assertFalse(any("No positive quote" in s for s in labels))
            labels.clear()
            self.d.poll(self.root, self.root, {}, None, None, False, failure="Shared files slow")
            scan_desk.render(self.d)
            self.assertIn("Open catalog", labels)
            self.assertTrue(any(s.endswith("Div/Chaos") for s in labels))
            self.assertIsNone(self.d.request)
            self.assertIsNone(self.d.start())

    def test_previous_suggestions_remain_visible_but_not_actionable(self):
        self.tick(2)
        review = SimpleNamespace(report=self.feed.report, feed=self.feed, follow=True, editing=False,
                                 apply=Mock(), edit=Mock(), status=Mock(), tab=Mock(), finish=Mock())
        self.feed.invalidate()
        panel.Review.sync(review)
        self.assertFalse(review.follow)
        review.tab.assert_not_called()
        self.assertTrue(review.report)
        review.apply.config.assert_called_with(state="disabled")
        panel.Review.accept(review, False)
        review.finish.assert_not_called()

    def test_refresh_of_loading_research_preserves_the_inflight_request(self):
        self.tick()
        original = self.feed.token
        review = SimpleNamespace(report=None, feed=self.feed, follow=True, sync=Mock())
        panel.Review.refresh(review)
        self.assertIs(self.feed.token, original)
        self.tick()
        self.assertTrue(self.feed.report)
        self.assertEqual(self.api.call_count, 1)

    def test_local_previous_search_available_while_advice_loads(self):
        self.tick()
        self.feed.last = dict(league="Test", scan=6, draft=self.doc)
        self.d.use_search(self.doc)
        _, hits = scan_desk.render(self.d)
        self.assertIn(panel.action(self.feed, "local"), [action for _, action in hits])
        self.assertIsNone(self.d.active)

    def test_real_late_recommendation_cannot_override_a_local_favorite(self):
        search.Library(self.root).save(self.doc)
        self.tick()
        queued = self.feed.jobs.get_nowait()
        self.assertTrue(self.feed.valid(self.d, queued[2], self.clock.return_value))
        self.d.action(("library", "Favorites"))
        self.d.action(("library", "stage", self.d.shelf, self.d.shelf.rows[0]))
        staged = deepcopy(self.d.request)
        self.feed.jobs.put(queued)
        self.tick()
        self.assertIsNone(self.feed.report)
        self.tick()
        self.assertTrue(self.feed.report)
        self.assertEqual(self.feed.report["editor"], self.doc)
        self.assertEqual(self.d.draft, self.doc)
        self.assertEqual(self.d.request, staged)
        self.assertIsNone(self.d.active)

    def test_cancel_visible_while_waiting_between_runs_and_during_capture(self):
        self.tick(2)
        self.d.start()
        self.d.can_cancel = True
        _, hits = scan_desk.render(self.d)
        self.assertIn("stop_capture", [action for _, action in hits])
        self.d.queued = dict(item=dict(index=0, candidate=dict(route=[D, C, E], profit=0.1, gold=500, funding=0)))
        _, hits = scan_desk.render(self.d)
        self.assertIn("stop_capture", [action for _, action in hits])
        self.d.cancelling = True
        _, hits = scan_desk.render(self.d)
        self.assertNotIn("stop_capture", [action for _, action in hits])
        self.assertIsNone(self.d.rendered_preview)

    def test_live_contract_and_grouped_timing(self):
        self.tick()
        self.assertIsNone(self.d.request)
        self.assertIsNone(self.d.start())
        self.tick()
        row = panel.primary(self.feed)
        self.assertEqual(self.feed.error, "")
        self.assertEqual(seq.name(row), "Crafting")
        self.assertEqual(seq.checked(row["draft"], self.d)[1:], (21, 172))
        _, hits = scan_desk.render(self.d, T + 100)
        self.assertIn(panel.action(self.feed, "edit"), [t for _, t in hits])
        self.assertEqual(self.feed.mode, "Intelligent")
        self.assertEqual(self.d.draft, row["draft"])
        self.assertEqual(len(self.d.request["pairs"]), 21)
        self.assertTrue(self.feed.valid(self.d, self.feed.report, T + 100))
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
        self.assertEqual(self.api.call_args.kwargs["policy"], "adaptive")
        self.assertEqual(self.feed.error, "")
        report = self.feed.report
        self.assertEqual(report["policy"], "adaptive")
        self.assertEqual(report["saved"][0]["draft"]["title"], self.doc["title"])
        self.assertIn("Partial", panel.sources(report))
        self.assertIn("Hourly observation missing", list(panel.audit(report)))
        self.assertEqual(self.feed.until, T + 220)
        self.assertEqual(self.d.draft, panel.primary(self.feed)["draft"])

    def test_adaptive_alternatives_reach_the_real_desktop_worker(self):
        from test_market_policy import receipt
        from test_market_discovery import FEES

        inputs = dict(self.inputs, samples=[], selectors=ITEMS, fees=FEES, gold=50000,
                      capital=10, marks={A: .1, V: .1, N: .1})
        for row in inputs["board"]["rows"]:
            if row["name"] in (A, V, N):
                row.update(flow=1 if row["name"] == A else 40, priority=.04, share_ratio=1)
        meta = dict(league="Test", previous=7, notices=[], resources={})
        self.api.side_effect = self.recommend
        with (
            patch.object(market_themes, "context", return_value=(inputs, meta, {})),
            patch("market_discovery.now", return_value=datetime.fromtimestamp(T + 100, timezone.utc)),
            patch("trade_log.history", return_value=[receipt()]),
        ):
            self.tick(2)
        self.assertFalse(self.feed.error)
        report = self.feed.report
        top = panel.primary(self.feed)
        self.assertEqual(seq.name(top), "Open catalog")
        self.assertEqual(panel.selected_title(self.d.draft), "Open catalog")
        self.assertIsNot(seq.broad(report), top)
        self.assertIsNone(seq.broad(dict(report, pooled=None)))
        self.assertEqual(self.d.draft, top["draft"])
        offered = panel.options(report, "Searches")
        for key, label in (("lean", "Shorter"), ("pooled", "Broad"),
                           ("exploration", "Explore"), ("revisit", "Revisit")):
            row = report[key]
            self.assertIn(row, offered)
            self.assertEqual(seq.name(row), label)
            draft, n, _ = seq.checked(row["draft"], self.d)
            self.assertEqual(n, len(draft["pairs"]))
            view = "\n".join(panel.detail(report, [row], draft))
            self.assertIn("Prior outcomes", view)
            if key == "lean":
                self.assertIn("Omitted comparisons", view)
                self.assertLess(n, len(self.d.request["pairs"]))
            if key == "pooled":
                self.assertGreater(n, len(self.d.request["pairs"]))
        broken = deepcopy(report)
        broken["lean"]["draft"]["pairs"].append([D, "Uninstalled"])
        with self.assertRaises(ValueError):
            seq.validate_choices(broken, self.d)
        self.assertFalse(self.d.active)
        self.assertFalse((self.root / "run_state.json").exists())

    def test_optional_follow_up_keeps_the_ranked_plan(self):
        for row in self.inputs["board"]["rows"]:
            if row["name"] in (A, V, N):
                row.update(flow=40, priority=0 if row["name"] == A else .04, share_ratio=1)
        self.inputs["samples"] = [dict(observation(hit=True), session=SESSION)]
        report = engine.sequence(inputs=self.inputs, now=T+100, session=SESSION, policy="adaptive")
        self.assertIsNotNone(report["related"])
        self.assertIn(report["related"], panel.options(report, "Searches"))
        self.assertIs(panel.primary(SimpleNamespace(report=report, automatic=None)), report["recommendations"][0])
        self.assertNotIn(A, report["recommendations"][0]["items"])
        self.assertIn(A, report["related"]["items"])
        self.assertFalse(self.d.active)

    def test_real_provider_waits_for_current_hour_and_recovers_without_a_trigger(self):
        from test_market_discovery import CONFIG, save, save_once, series, stamp

        self.settings.archive_share = self.root
        self.settings.league_share = self.root / "books"
        save(self.root / "league.json", CONFIG)
        folder = series(self.root / "automation" / "markets", CONFIG)
        save_once(folder, board())
        status = folder / "status.json"
        self.api.side_effect = self.recommend
        with patch("market_discovery.now", return_value=datetime.fromtimestamp(T + 100, timezone.utc)):
            save(status, dict(heartbeat=stamp(T - 1000), forecast=T, league="Fixture"))
            self.tick(2)
            self.assertIsNone(self.d.request)
            self.assertIn("unavailable", self.feed.note)
            self.assertIsNone(self.d.start())
            self.clock.return_value += 121
            save(status, dict(heartbeat=stamp(T + 1), forecast=T, league="Fixture"))
            self.tick(2)
            self.assertEqual(self.feed.error, "")
            self.assertEqual(self.feed.report["data_through"], stamp(T))
            self.assertEqual(self.d.draft, self.feed.report["recommendations"][0]["draft"])
            self.assertEqual(self.d.request["mode"], "discovery")
            self.assertIsNone(self.d.active)
            self.assertFalse((self.root / "run_state.json").exists())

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

    def test_explicit_startup_respects_saved_presets_and_does_not_substitute_for_missing(self):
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
        self.tick()
        self.assertIsNone(self.d.request)

    def test_broad_is_the_current_cross_theme_proposal_at_different_widths(self):
        self.assertNotIn("Broad", planner.OPTIONS)
        self.feed.save_mode("Broad")
        for materials, count in (({N}, 6), ({N, V, A}, 12)):
            with self.subTest(materials=materials):
                self.d.draft = None
                self.d.prepare()
                self.reload()
                report = self.report(profile=self.root, settings=self.settings, session=SESSION, base=None)
                answer = engine.sequence(
                    inputs=dict(self.inputs, selectors=materials | {C, E, D}),
                    now=T + 100,
                    session=SESSION,
                    include=["craft", "explore"],
                    prefer=sorted(materials),
                )
                pooled = answer["pooled"]
                report["pooled"] = dict(pooled, kind="expand", draft=dict(pooled["draft"], title="Broader research"))
                self.api.side_effect = None
                self.api.return_value = report
                self.tick(2)
                self.assertIs(panel.primary(self.feed), report["pooled"])
                self.assertEqual(panel.selected_title(self.d.draft), "Broad")
                self.assertEqual(self.d.draft, report["pooled"]["draft"])
                self.assertEqual(len(self.d.request["pairs"]), count)
                self.assertIsNone(self.d.active)

    def test_broad_never_substitutes_a_theme_or_fixed_preset(self):
        self.feed.save_mode("Broad")
        self.reload()
        self.tick(2)
        self.assertIsNone(self.d.start())
        self.assertIn("No Broad", self.feed.note)
        self.assertEqual(seq.name(panel.primary(self.feed)), "Crafting")
        self.feed.save_mode(planner.LEGACY_BASKET)
        self.reload()
        self.api.side_effect = OSError("offline")
        self.tick(2)
        self.assertEqual(self.d.draft["title"], planner.LEGACY_BASKET)
        self.assertEqual(planner.normalize(self.d.request["pairs"]), planner.markets(planner.CROSSES))
        self.assertEqual(len(self.d.request["pairs"]), 10)

    def test_stale_response_no_request_and_editor_protected_on_recovery(self):
        def stale(**kwargs):
            return dict(self.report(**kwargs), data_through="2020-01-01T00:00:00+00:00")

        self.api.side_effect = stale
        self.tick(2)
        self.assertIsNone(self.feed.report)
        self.assertIsNone(self.d.start())
        self.api.side_effect = self.report
        self.clock.return_value += 11
        self.d.action("markets")
        self.tick(2)
        self.assertTrue(self.feed.report)
        self.d.action("cancel")
        self.tick()
        self.assertIsNone(self.d.request)

    def test_portfolio_inclusion_survives_reopening_and_research(self):
        self.d.use_search(self.doc)
        self.d.action("portfolio")
        self.d.action(("asset", E))
        self.d.action(("convert", None))
        before = deepcopy(self.d.request["pairs"])
        self.assertIn(planner.book(E, C), planner.normalize(before))
        self.d.action("markets")
        copy = self.d.discovery_document()
        self.tick(2)
        self.assertEqual(self.feed.report["editor"], copy)
        self.assertEqual(search.preferences(copy), search.preferences(self.doc))
        self.d.use_search(copy)
        self.assertEqual(planner.normalize(self.d.request["pairs"]), planner.normalize(before))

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
        self.assertEqual(self.d.draft, panel.primary(self.feed)["draft"])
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
            ("policy", "classic"),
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
        self.tick(2)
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
        self.assertIsNone(self.d.request)
        self.assertIsNone(self.d.start())
        self.api.side_effect = self.report
        self.inputs["board"] = None
        self.reload()
        self.tick(2)
        self.assertIsNone(self.d.draft)
        self.assertIn("unavailable", panel.sources(self.feed.report))
        self.assertIsNone(self.d.start())
        self.d.use_search(self.doc)
        self.tick(2)
        self.assertEqual(self.d.draft, self.doc)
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
            self.clock.return_value += 25
            self.tick(5)
            self.assertEqual(self.api.call_count, 1)
            self.assertIsNone(self.d.request)
            self.assertIn("loading", self.feed.note)
            self.d.use_search(self.doc)
        finally:
            gate.set()
        job = self.feed.jobs.get(timeout=2)
        self.assertIsNone(job[-1])
        self.feed.jobs.put(job)
        self.d.progress = "busy"
        self.tick()
        self.assertIsNone(self.feed.report)
