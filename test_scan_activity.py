"""Offline regression tests for scanner evidence in the activity clock."""
import json
import tempfile
import unittest
from pathlib import Path

import grind
from monitor_data import scan_windows


def state(a, b, panel=None, **changes):
    return dict(dict(a=a, b=b, panel=panel, focus="foreground", wallet="hidden",
                     play="normal", code="Hub", kind="town"), **changes)


def trace():
    events = [dict(event="capture_started", utc_ns=0)]
    for i in range(3):
        for role, delay in (("book_read", 0), ("image_published", 1)):
            events.append(dict(event=role, lot=f"scan_000001_{i:03d}",
                               utc_ns=(10*i + 1 + delay)*10**9))
    return dict(role="capture", run=dict(league="Test", session="desk", service="worker",
                                        capture_id="run", last_scan_id=1), events=events)


class ScannerEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "live" / "timing" / "capture-example.json"
        self.path.parent.mkdir(parents=True)

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        return scan_windows(self.folder, 0, 30)

    def test_completed_books_only_even_when_stopped(self):
        data = trace()
        data["events"].insert(5, dict(event="early_boundary"))
        self.assertEqual(self.write(data), [(1, 11, 1)])
        self.assertFalse(scan_windows(self.folder, 0, 11.9))
        self.assertFalse(scan_windows(self.folder, 2, 30))
        data = trace()
        data["events"][-1] = dict(event="aborted")
        self.assertEqual(self.write(data), [(1, 11, 1)])
        self.assertFalse(self.write(dict(data, events=data["events"][:1])))

    def test_unrelated_corrupt_and_duplicate_traces(self):
        self.assertEqual(scan_windows(self.folder, 0, 30), [])
        self.path.with_name("capture-bad.json").write_text("{", encoding="utf-8")
        self.assertFalse(self.write(dict(trace(), role="watcher")))
        data = trace()
        self.path.with_name("capture-copy.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.write(data), [(1, 11, 1), (11, 21, 1)])
        (self.folder / "league.json").write_text('{"league":"Other"}', encoding="utf-8")
        self.assertFalse(self.write(data))

    def test_no_inferred_work_across_invalid_lot_retry_or_new_capture(self):
        data = trace()
        data["events"][4]["lot"] = "wrong"
        self.assertFalse(self.write(data))
        data = trace()
        data["events"][4]["event"] = "empty_archived"
        self.assertFalse(self.write(data))
        data = trace()
        data["events"][4]["mono_ns"] = 2
        data["events"][5]["mono_ns"] = 1
        self.assertEqual(self.write(data), [(1, 11, 1)])
        data = trace()
        data["events"].insert(3, data["events"][3])
        self.assertEqual(self.write(data), [(11, 21, 1)])
        data = trace()
        data["events"][3]["utc_ns"] = 1
        self.assertFalse(self.write(data))
        data = trace()
        other = dict(data, run=dict(data["run"], capture_id="other"), events=data["events"][3:5])
        self.path.with_name("capture-next.json").write_text(json.dumps(other), encoding="utf-8")
        self.assertFalse(self.write(dict(data, events=data["events"][:3])))

    def test_only_selector_not_setup_tail_or_income(self):
        states = [state(0, 1), state(1, 3, "exchange"), state(3, 7),
                  state(7, 10), state(10, 12, "exchange"), state(12, 20)]
        windows = self.write(trace())
        p = grind.measure(states, [], [], [], None, scans=windows)
        self.assertEqual(p.seconds_by_activity, {"market": 11, "uncertain": 9})
        self.assertEqual(p.session.seconds, 20)
        self.assertEqual(p.grind.seconds, 0)
        self.assertIsNone(p.session.gold)
        self.assertIsNone(p.grind.xp)
        self.assertEqual(p.activity, "uncertain")
        self.assertEqual(grind.measure(states, [], [], [], None).seconds_by_activity["market"], 4)

    def test_entire_pair_needs_continuity_and_no_competing_evidence(self):
        for change in (dict(focus="background"), dict(focus="unobserved"), dict(play="still"),
                       dict(play="paused"), dict(play="tree"), dict(play="unavailable"),
                       dict(play=None), dict(wallet="waiting"), dict(wallet="visible"),
                       dict(wallet="obscured"), dict(panel="stash"), dict(panel="vendor"),
                       dict(panel="merchant"), dict(panel="map"), dict(panel="purchase"),
                       dict(kind="map"), dict(code="Elsewhere"), dict(seed="new"), dict(entry=True),
                       dict(login=True), dict(scene="Other"), dict(bag="items"), dict(inventory_v1=True)):
            with self.subTest(change=change):
                self.unchanged([state(0, 2, "exchange"), state(2, 4), state(4, 6, **change),
                                state(6, 9), state(9, 12, "exchange")])
        self.unchanged([state(0, 2, "exchange"), state(3, 8), state(8, 12, "exchange")])
        self.unchanged([state(0, 2), state(2, 9), state(9, 12, "exchange")])
        self.unchanged([state(0, 2, "exchange"), state(2, 9), state(9, 11, "exchange")])

    def unchanged(self, states):
        self.assertEqual(list(grind.classify(states, scans=[(1, 11, 1)])),
                         list(grind.classify(states)))
