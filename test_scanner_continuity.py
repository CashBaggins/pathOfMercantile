"""Cross-stage regressions. Only simulated input, temporary profiles and journals."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import desk_quotes
import desk_routes
import execution_evidence
import execution_shadow
import game_gui_navigator as nav
import scan_desk
import scan_pause
import scan_planner as planner
import scan_protocol as protocol
import test_desk_assessment as assessments
import test_exchange_navigation as screens
import test_scan27_picker as rows
import test_scan_planner as helpers
from test_desk_routes import projection
from test_scan28_navigation import obscure, WANT, HAVE
from test_scan_planner import SESSION, E, V, C, A


class Picker(TestCase):
    setUp = screens.FocusTests.setUp

    def test_reflow_does_not_hide_changed_tab_or_side(self):
        before = rows.page(rows.result())
        moved = rows.result(origin=(1303, 500))
        for side, light in ((HAVE, 155), (WANT, 100)):
            bad = moved.copy()
            bad.paste(screens.picker(side=side, light=light).crop((0, 0, 2560, 300)))
            self.screen.side_effect = [moved, bad]
            with self.subTest(side=side), self.assertRaises(nav.FocusLost):
                nav._select_result(rows.EX, WANT, before)
        self.down.assert_not_called()
        self.typewrite.assert_not_called()

    def test_after_interruption_search_icon_is_irrelevant_to_visible_result(self):
        before = rows.result()
        after = before.copy()
        after.paste("black", (1520, 1220, 1600, 1288))
        self.move.side_effect = lambda *a, **kw: self.lost.set()
        self.screen.return_value = after
        self.assertTrue(nav._find_and_click_currency(rows.EX, rows.page(before), side=WANT))
        self.down.assert_called_once()
        self.screen.return_value = screens.picker(side=HAVE)
        with self.assertRaises(nav.FocusLost):
            nav._find_and_click_currency(rows.EX, rows.page(before), side=WANT)
        self.down.assert_called_once()

    def test_result_reflows_then_heading_covered(self):
        old = rows.result()
        moved = rows.result(origin=(1303, 500))
        self.screen.side_effect = [moved, obscure(moved), obscure(moved)]
        self.assertTrue(nav._select_result(rows.EX, WANT, rows.page(old)))
        self.assertEqual(self.move.call_count, 3)
        self.assertGreater(self.move.call_args.args[0], 1280)
        self.down.assert_called_once()
        self.typewrite.assert_not_called()

    def test_focus_flicker_after_reflow_requires_new_picker_evidence(self):
        moved = rows.result(origin=(1303, 500))
        before = rows.page(rows.result())
        with patch.object(nav.time, "sleep", side_effect=lambda *_: self.lost.set()):
            self.screen.side_effect = [moved, obscure(moved)]
            with self.assertRaises(nav.FocusLost):
                nav._select_result(rows.EX, WANT, before)
            self.down.assert_not_called()
            self.screen.side_effect = [moved, moved, obscure(moved)]
            self.assertTrue(nav._select_result(rows.EX, WANT, before))
        self.down.assert_called_once()
        self.typewrite.assert_not_called()

    def test_search_appears_as_heading_disappears(self):
        blank = screens.picker(side=WANT)
        hidden = blank.copy()
        hidden.paste("black", (1520, 1220, 1600, 1288))
        blank.paste("black", (690, 120, 1350, 237))
        target = obscure(screens.picker("Chaos Orb", side=WANT))
        self.screen.side_effect = [hidden, blank, blank, target, target, screens.exchange(1514, "Chaos Orb", WANT)]
        with patch.object(nav, "_find_and_click"):
            nav.select_currency("Chaos Orb", WANT)
        self.down.assert_called_once()
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), "Chaos Orb")


class DeskReadGap(TestCase):
    setUp = assessments.SupportedDesk.setUp
    poll = assessments.SupportedDesk.poll
    issued = assessments.SupportedDesk.issued
    write = assessments.SupportedDesk.write

    def test_brief_alert_gap_never_substitutes_discovery_or_top_pick(self):
        self.poll(self.first, 1)
        self.d.action("markets")
        self.d.action(planner.LEGACY_BASKET)
        self.d.action("apply")
        self.d.action(2)
        wanted = self.d.request
        for _ in range(2):
            self.d.poll(self.root, self.root, {}, None, False, False)
            self.assertIsNone(self.d.start())
        self.poll(self.first, 1)
        self.assertEqual(self.d.request, wanted)
        self.assertEqual(self.d.choice, 2)
        self.d.poll(self.root, self.root, {}, None, False, False)
        self.poll(self.first, 2)
        self.assertEqual(self.d.choice, 0)

    def test_new_search_while_alert_missing_takes_precedence(self):
        self.poll(self.first, 1)
        self.d.action(1)
        self.d.poll(self.root, self.root, {}, None, False, False)
        self.d.use_search(dict(title="Manual", pairs=[[C, A]], pinned=[]))
        self.poll(self.first, 1)
        self.assertEqual(self.d.request["mode"], "discovery")


class Continuity(TestCase):
    setUp = helpers.ManualScanTests.setUp
    poll = helpers.ManualScanTests.poll
    capture = helpers.ManualScanTests.capture
    finish = helpers.ManualScanTests.finish

    def saved(self):
        self.capture()
        self.finish()
        self.capture()
        original = self.finish()
        self.assertTrue(original["profitable"])
        root = execution_shadow.folder(self.root)
        root.mkdir(parents=True, exist_ok=True)
        self.j = self.enterContext(execution_evidence.Journal(root / "journal.sqlite3"))
        self.j.db.execute("CREATE TABLE latest(attempt TEXT PRIMARY KEY,result TEXT NOT NULL)")
        scope = execution_evidence.key("local", str(self.root.resolve()).casefold())
        self.key = self.j.start(scope, original)
        with self.j.db:
            self.j.db.execute("INSERT INTO latest VALUES(?,?)", (
                self.key, json.dumps(projection(original, self.key, "selected"))))
        self.desk.journal_at = 0
        self.poll()
        return original

    def test_new_prices_after_another_scan_then_loss_then_recovery(self):
        original = self.saved()
        self.prices[C, A] = (8, 10)
        self.desk.action("discover")
        self.capture()
        discovery = self.finish()
        self.assertEqual(discovery["plan"]["mode"], "discovery")
        self.assertNotIn(original["plan"]["candidates"][0], discovery["plan"]["candidates"])
        for price, won in [((8, 10), False), ((12, 13), True)]:
            self.prices[C, A] = price
            self.desk.action(("prices", self.key))
            self.assertEqual(self.desk.request["mode"], "refresh")
            self.capture()
            current = self.finish()
            self.assertEqual(current["profitable"], won)
            self.assertFalse(current.get("problem"))
            self.assertEqual(desk_quotes.previous_terms(original, current), original["best_loop"]["orders"])
            self.assertIsNone(desk_quotes.previous_terms(discovery, current))
            self.assertTrue(self.desk.evidence["change"])
            self.assertEqual(self.desk.plans.rows[self.key][0], original)

    def test_new_desktop_session_rebinds_only_the_exact_open_plan(self):
        import gui

        original = self.saved()
        desk = scan_desk.Desk()
        desk.poll(self.root, self.root, {}, None, False, False)
        desk.action(("prices", self.key))
        window = Mock(scan_process=None, desk=desk, editor=None)
        with (patch.object(gui, "SETTINGS", SimpleNamespace(profile=self.root)),
              patch.object(gui.subprocess, "Popen") as launch):
            gui.ArbitrageOverlay.trigger_scan(window)
            gui.ArbitrageOverlay.trigger_scan(window)
            launch.assert_called_once()
            request = json.loads(launch.call_args.kwargs["env"]["POM_SCAN_REQUEST"])

        def bind(req):
            return planner.bind(self.root, self.root, "desk-another", 2, req)

        with self.assertRaises(ValueError):
            bind({k: v for k, v in request.items() if k != "recheck"})
        for key in request["recheck"]:
            value = 0 if key == "scan_id" else "desk-other"
            with self.subTest(key=key), self.assertRaises(ValueError):
                bind(dict(request, recheck=dict(request["recheck"], **{key: value})))
        with self.assertRaises(ValueError):
            bind(dict(request, selected=dict(request["selected"], profit=100)))
        config = bind(request)
        self.assertEqual(protocol.pairs(config), request["pairs"])
        self.assertEqual(planner.snapshot(self.root, "desk-another", 2), request)
        self.assertTrue(desk.plans.choose(self.key, "abandon"))
        self.assertTrue(desk_routes.directory(self.root, original).exists())
        with self.assertRaisesRegex(ValueError, "closed"):
            bind(request)

    def test_checkpoint_requires_one_matching_record_and_discovery_for_failed_lot(self):
        request = self.desk.start()
        config = planner.bind(self.root, self.root, SESSION, 0, request)
        dirs = [self.root / d for d in ("pending", "completed", "failed")]
        stem = "scan_000000_000"
        pending, completed, failed = dirs
        image = pending / (stem + ".png")
        file = pending / (stem + ".json")
        a, b = request["pairs"][0]
        meta = dict(league="L", scan_id=0, session=SESSION, lot_id=stem, currency_have=a, currency_want=b)
        with protocol.capture(self.root, 0, SESSION, config, "L"):
            image.write_bytes(b"mock")
            protocol.write(file, meta)
            state = protocol.read(self.root / "run_state.json")

            def check():
                scan_pause.revalidate(self.root, self.root, state, config, request, 1)

            image.rename(failed / image.name)
            check()  # laptop between the two renames
            file.rename(failed / file.name)
            check()
            with self.assertRaises(ValueError):
                scan_pause._saved_lot(dirs, stem, dict(request, mode="refresh"))
            protocol.write(failed / file.name, dict(meta, currency_have=b, currency_want=a))
            with self.assertRaisesRegex(ValueError, "identity"):
                check()
            protocol.write(failed / file.name, meta)
            protocol.write(completed / file.name, meta)
            with self.assertRaisesRegex(ValueError, "mismatch"):
                check()
            image.write_bytes(b"duplicate")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                check()

    def test_interruption_after_quarantined_book_then_verify_independent_route(self):
        request = self.desk.start()
        config = planner.bind(self.root, self.root, SESSION, 0, request)
        pairs = request["pairs"]
        n = pairs.index([E, V])
        self.assertLess(n, len(pairs)-1)
        seen = []

        def cycle(scan, groups, checkpoint):
            for pair in protocol.pairs(dict(trade_sessions=groups)):
                stem = f"scan_000000_{len(seen):03d}"
                folder = self.root / ("failed" if len(seen) == n else "pending")
                protocol.write(folder / (stem+".json"), dict(
                    scan_id=0, session=SESSION, league="L", lot_id=stem,
                    timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    status="no_depth" if len(seen) == n else "unprocessed",
                    currency_have=pair[0], currency_want=pair[1]))
                (folder / (stem+".png")).write_bytes(b"mock")
                seen.append(pair)
                checkpoint.append(pair)
                if len(seen) == n+1:
                    self.queue.poll()
                    raise scan_pause.FocusLost()

        device = Mock()
        device._exchange_layout.return_value = None
        with protocol.capture(self.root, 0, SESSION, config, "L"), patch.object(scan_pause, "wait_for_request"):
            scan_pause.run(self.root, self.root, SESSION, 0, config, request, cycle, device)
        self.assertEqual(seen, pairs)
        self.queue.poll()
        partial = self.finish()
        self.assertFalse(partial["profitable"])
        self.assertEqual(partial["coverage"]["verified"], 9)
        self.assertEqual(partial["coverage"]["markets"][n]["reason"], "No two-sided depth")
        self.assertEqual(self.desk.request["mode"], "refresh")
        self.capture()
        self.assertTrue(self.finish()["profitable"])
