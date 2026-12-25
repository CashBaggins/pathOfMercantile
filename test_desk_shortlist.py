"""Disposable plans and typed worker results. No game, keyboard or research feed."""
from copy import deepcopy
import unittest
from unittest.mock import Mock

import desk_shortlist
import scan_desk
import scan_pause
import scan_planner as planner
import scan_protocol as protocol
import test_scan28_navigation as sim
import test_scan_planner as fixtures
from test_scan_planner import D, C, E, A, SESSION


def item(index, original, candidate, missing=(), selected=False):
    required = planner.dependencies(original or candidate)
    return dict(index=index, original=original, candidate=candidate, selected=selected,
                required=list(required), books=[dict(pair=k) for k in required - set(missing)],
                missing=list(missing), status="missing" if missing else "supported" if candidate else "unsupported")


def preview(state, **fields):
    data = {k: state[k] for k in ("session", "league", "capture_id", "service")}
    c = planner.summarize(fixtures.loop([D, C, A]))
    return dict(dict(data, scan_id=state["last_scan_id"], version=1, advisory=True, kind="discovery",
                     generation=1, revision="one", source_scan=state["last_scan_id"], result_timestamp=None,
                     items=[item(0, None, c)], usable=3, requested=len(state["pairs"])), **fields)


class Arrivals(sim.OfflineScan):
    def test_sidecars_carry_the_actual_capture_and_service(self):
        device, _, root = self.desktop()
        groups = [dict(base_currency=D, target_currencies=[E])]
        device.screenshot.side_effect = sim.observations(groups)
        progress = scan_pause.DiscoveryProgress([[D, E]], capture_id="active", service="ocr")
        sim.scanner.capture_cycle(36, groups, progress)
        meta = protocol.read(root / "pending/scan_000036_000.json")
        self.assertEqual((meta["capture_id"], meta["service"]), ("active", "ocr"))

    def test_late_or_unrelated_estimates_never_authorize_or_replace_a_final(self):
        service = Mock()
        feed = desk_shortlist.Feed(SESSION, service)
        d = scan_desk.Desk()
        d.shortlist = feed
        d.active = planner.prepare(fixtures.BASE, 36, planner.CROSSES)
        d.progress = "Scanning"
        state = dict(session=SESSION, last_scan_id=37, phase="capturing", league="L",
                     capture_id="cap", service="ocr", pairs=d.active["pairs"])
        for k in ("session", "league", "capture_id", "service", "scan_id", "requested", "advisory"):
            service.poll.return_value = preview(state, **{k: "wrong"})
            feed.poll(state, {})
            self.assertIsNone(feed.preview)
        current = service.poll.return_value = preview(state, generation=9, revision="new")
        feed.poll(state, {})
        self.assertIs(feed.preview, current)
        self.assertFalse(scan_desk.render(d)[1])
        self.assertIsNone(d.start())
        self.assertIsNone(d.request)
        service.poll.return_value = preview(state)
        feed.poll(state, {})
        self.assertIs(feed.preview, current)
        feed.poll(dict(state, capture_id="next"), {})
        self.assertIsNone(feed.preview)
        feed.poll(state, dict(session=SESSION, scan_id=37))
        self.assertIsNone(feed.preview)
        feed.poll(dict(state, phase="finished"), {})
        self.assertIsNone(feed.preview)
        feed.close()
        feed.close()
        service.close.assert_called_once()

    def test_missing_dependency_or_worker_failure_hides_estimate(self):
        service = Mock()
        feed = desk_shortlist.Feed(SESSION, service)
        state = dict(session=SESSION, last_scan_id=37, phase="capturing", league="L",
                     capture_id="cap", service="ocr", pairs=[[D, E], [C, E], [D, C]])
        service.poll.return_value = preview(state)
        service.poll.return_value["items"][0]["books"].pop()
        feed.poll(state, {})
        self.assertIsNone(feed.preview)
        service.poll.side_effect = RuntimeError("offline")
        feed.poll(state, {})
        self.assertIsNone(feed.preview)


class ManualShortlist(unittest.TestCase):
    setUp = fixtures.ManualScanTests.setUp
    capture = fixtures.ManualScanTests.capture
    finish = fixtures.ManualScanTests.finish
    poll = fixtures.ManualScanTests.poll

    def lose(self):
        d = self.desk
        self.worker = Mock()
        self.worker.poll.return_value = None
        self.feed = d.shortlist = desk_shortlist.Feed(SESSION, self.worker)
        self.prices.update({(C, E): (23, 24), (E, A): (.8, .9)})
        self.capture()
        discovery = self.finish()
        self.path = planner.path(self.root, SESSION, 0)
        self.choices = discovery["plan"]["candidates"]
        self.a, self.b = self.choices[:2]
        self.stamp = discovery["timestamp"]
        self.prices.pop((C, E))
        self.prices.pop((E, A))
        self.prices[(C, A)] = (8, 10)
        self.capture()
        self.lost = self.finish()
        self.assertFalse(self.lost["profitable"])
        self.assertEqual(d.view, "shortlist", [c["route"] for c in self.choices])
        self.assertIsNone(d.start())
        self.state = protocol.read(self.root / "run_state.json")
        self.key = self.feed.key
        missing = planner.dependencies(self.b) - planner.dependencies(self.a)
        self.snapshot = preview(self.state, kind="shelf", source_scan=0, source_timestamp=self.stamp,
                                result_timestamp=self.lost["timestamp"],
                                items=[item(0, self.a, None, selected=True), item(1, self.b, None, missing)])

    def test_lost_selection_remains_reviewable_with_or_without_worker(self):
        self.lose()
        d = self.desk
        d.action("discover")
        self.poll()
        self.assertIn(("shortlist", self.key), [a for _, a in scan_desk.render(d)[1]])
        d.action(("shortlist", self.key))
        d.action(("shortlist", ("old",), 1))
        self.assertIsNone(d.request)
        d.action(("shortlist", self.key, 1))
        request = deepcopy(d.request)
        self.assertEqual(request["selected"], self.b)
        self.assertEqual(planner.normalize(request["pairs"]), planner.dependencies(self.b))
        self.assertEqual(len(planner.dependencies(self.b) - planner.dependencies(self.a)), 2)
        self.worker.poll.return_value = self.snapshot
        self.poll()
        self.assertEqual(self.feed.shelf, self.snapshot)
        d.action("latest_result")
        self.poll()
        self.assertEqual(d.view, "main")
        d.action(("shortlist", self.key))
        self.assertEqual(d.request, request)
        self.assertEqual(len([a for _, a in scan_desk.render(d)[1] if isinstance(a, tuple)]), 2)
        d.poll(self.root, self.root, {}, None, None, False)
        self.assertIsNone(d.start())
        self.poll()
        self.assertEqual(d.request, request)
        self.worker.poll.side_effect = OSError()
        self.poll()
        self.assertIsNone(self.feed.shelf)
        self.assertEqual(d.request, request)
        self.assertFalse(planner.path(self.root, SESSION, 2).exists())
        self.capture()
        self.assertEqual(planner.snapshot(self.root, SESSION, 2), request)
        result = self.finish()
        self.assertEqual(result["plan"]["discovery_ref"], request["discovery_ref"])
        self.assertEqual(self.feed.checked, 1)
        self.assertIsNone(self.feed.picked)

    def test_originals_cannot_be_replaced_by_assessment_or_changed_history(self):
        self.lose()
        bad = deepcopy(self.snapshot)
        bad["items"][1]["original"]["investment"] += 1
        self.worker.poll.return_value = bad
        self.poll()
        self.assertIsNone(self.feed.shelf)
        self.desk.action(("shortlist", self.key, 1))
        request = self.desk.request
        self.assertEqual(request["selected"], self.b)
        for k, v in (("index", 0), ("timestamp", "other"), ("session", "desk-else")):
            with self.subTest(key=k), self.assertRaises(ValueError):
                planner.bind(self.root, self.root, SESSION, 2,
                             dict(request, discovery_ref=dict(request["discovery_ref"], **{k: v})))
        with self.assertRaises(ValueError):
            planner.bind(self.root, self.root, SESSION, 2, dict(request, pairs=request["pairs"][:-1]))
        path = self.path.with_suffix(".coverage.json")
        coverage = protocol.read(path)
        for m in coverage["markets"]:
            if A in m["pair"]:
                m["status"] = "failed"
        protocol.write(path, coverage)
        with self.assertRaises(ValueError):
            planner.bind(self.root, self.root, SESSION, 2, request)
        self.assertFalse(planner.path(self.root, SESSION, 2).exists())

    def test_restore_same_session_from_worker_only_for_exact_checked_result(self):
        self.lose()
        f = desk_shortlist.Feed(SESSION, self.worker)
        self.worker.poll.return_value = dict(self.snapshot, result_timestamp="other")
        f.poll(self.state, self.lost)
        self.assertIsNone(f.key)
        self.worker.poll.return_value = dict(self.snapshot, generation=2)
        f.poll(self.state, self.lost)
        self.assertEqual(f.key, self.key)
        self.assertEqual(f.choices, self.choices)
        f.poll(dict(self.state, session="desk-other"), self.lost)
        self.assertIsNone(f.key)

    def test_repeat_after_resizing_must_follow_original_history(self):
        d = self.desk
        worker = Mock()
        worker.poll.return_value = None
        f = d.shortlist = desk_shortlist.Feed(SESSION, worker, lambda c: (c["legs"], c["preference"]))
        self.capture()
        discovery = self.finish()
        choices = discovery["plan"]["candidates"]
        self.prices[(C, A)] = (13, 14)
        self.capture()
        first = self.finish()
        self.assertTrue(first["profitable"])
        self.assertNotEqual(first["plan"]["candidates"][0], choices[0])
        self.prices[(C, A)] = (8, 10)
        self.capture()
        second = self.finish()
        state = protocol.read(self.root / "run_state.json")
        worker.poll.return_value = preview(
            state, kind="shelf", source_scan=0, source_timestamp=discovery["timestamp"],
            result_timestamp=second["timestamp"],
            items=[item(i, c, None, selected=i == 0) for i, c in enumerate(choices)])
        self.poll()
        self.assertIsNotNone(f.key)
        self.assertEqual(d.view, "shortlist")
        d.action(("shortlist", f.key))
        d.action(("shortlist", f.key, 0))
        self.assertEqual(d.request["selected"], choices[0])
        planner.bind(self.root, self.root, SESSION, 3, d.request)
        first["plan"]["candidates"] = []
        protocol.write(planner.path(self.root, SESSION, 1).with_suffix(".result.json"), first)
        with self.assertRaises(ValueError):
            planner.bind(self.root, self.root, SESSION, 3, d.request)
