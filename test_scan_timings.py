import unittest

import scan_protocol as protocol
import scan_timings
import test_scan_planner as fixtures


class TimingTests(unittest.TestCase):
    setUp = fixtures.ManualScanTests.setUp
    poll = fixtures.ManualScanTests.poll
    capture = fixtures.ManualScanTests.capture
    finish = fixtures.ManualScanTests.finish

    def test_real_queue_and_watcher_with_fixture_books(self):
        self.capture()
        first = self.finish()
        self.assertFalse(first["profitable"])
        rows = scan_timings.traces([self.root/"timing", self.root/"live"/"timing"])
        (key, files), = rows.items()
        self.assertEqual(key[2], 0)
        watcher, = [r for r in files.values() if r["role"] == "watcher"]
        names = [e["event"] for e in watcher["events"]]
        self.assertEqual(names, ["poll", "receipt", "verifying", "coverage_saved", "sizing",
                                 "revalidating", "revalidated", "publishing", "alert_published"])
        laptop, = [r for r in files.values() if r["role"] == "laptop"]
        names = [e["event"] for e in laptop["events"]]
        self.assertEqual(names.count("png_seen"), 10)
        self.assertLess(max(i for i,k in enumerate(names) if k=="png_seen"), names.index("job_start"))
        self.assertEqual(names[-2:], ["signal_start", "signal_published"])

    def test_trace_failure_does_not_prevent_decision(self):
        (self.root / "timing").touch()
        (self.root / "live" / "timing").touch()
        self.capture()
        self.assertTrue(self.finish()["plan"]["candidates"])
        self.capture()
        self.assertTrue(self.finish()["profitable"])

    def test_queue_and_clock_offset(self):
        lot = "scan_000004_000"
        a,b = protocol.Timing({}, "capture"),protocol.Timing({}, "laptop")
        a.mark("image_published", lot, at=(1, 30000000))
        b.mark("png_seen", lot, at=(2, 20000000))
        b.mark("job_start", lot, at=(100000002, 1000000))
        files = dict(a=vars(a),b=vars(b))
        values = scan_timings.intervals(files)
        self.assertEqual(values["queue"], 100)
        self.assertEqual(values["image_to_seen_utc"], -10)
        self.assertIsNone(values["ocr"])
        b.mark("job_start", lot)
        self.assertIsNone(scan_timings.intervals(files)["queue"])
