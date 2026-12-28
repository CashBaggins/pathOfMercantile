"""Offline history fixtures. Only digit recognition is simulated for book validation."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ascan_settings
import market_evidence as evidence

AT = "2025-01-02T00:00:00+00:00"
CONFIG = dict(league="Test", start_utc="2025-01-01T00:00:00Z", end_utc=None)
PAIR = [evidence.DIV, evidence.EX]


def write(path, **value):
    path.write_text(json.dumps(value))


def read_image(path):
    stock = int(path.read_text())
    return {"available_trades": [(2, stock)], "competing_trades": [(3, stock)]}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.share = self.root / "processing"
        self.completed = self.share / "completed"
        self.completed.mkdir(parents=True)
        self.plans = self.root / "live" / "plans"
        self.plans.mkdir(parents=True)
        for folder in (self.root, self.share):
            write(folder / "league.json", **CONFIG)
        self.fees = self.root / "currency_gold_lookup.json"
        write(self.fees, fee=1)
        self.data = self.share / "market_data.csv"
        self.data.write_text(
            "scan_id,lot_id,timestamp_utc,currency_have,currency_want,trade_type,row_num,ratio,stock\n"
        )
        self.enterContext(patch.object(ascan_settings, "ROOT", self.root))
        self.enterContext(patch.object(evidence, "_verified", {}))
        self.reader = self.enterContext(patch("exchange_digits.DigitReader")).return_value.read
        self.reader.side_effect = read_image
        self.addCleanup(evidence._observations.cache_clear)

    def add(self, scan, *, modern=True):
        session = "desk-one"
        plan = self.plans / f"{session}-{scan}.json"
        request = dict(previous=scan - 1, mode="discovery", pairs=[PAIR])
        if modern:
            request["policy"] = "portfolio"
            write(plan.with_suffix(".input.json"), request=request, fees={"fee": 1})
        write(plan, session=session, scan_id=scan, request=request)
        write(plan.with_suffix(".result.json"), session=session, scan_id=scan, timestamp=AT,
              plan=dict(mode="discovery", count=1, candidates=[]))
        lot = f"scan_{scan:06d}_000"
        write(self.completed / f"{lot}.json", session=session, scan_id=scan, league="Test",
              lot_id=lot, currency_have=PAIR[0], currency_want=PAIR[1], timestamp_utc=AT)
        (self.completed / f"{lot}.png").write_text("10")
        with self.data.open("a") as stream:
            for side, ratio in (("available_trades", 2), ("competing_trades", 3)):
                stream.write(f"{scan},{lot},{AT},{PAIR[0]},{PAIR[1]},{side},1,{ratio},10\n")
        return plan

    def load(self, count=None):
        self.notices = []
        return evidence.history(self.root, self.share, 99, self.notices, count=count)

    def test_full_then_short_then_full_and_bounded_tail(self):
        # The old 12-entry LRU evicted the next hit on every full pass.
        for scan in range(1, 15):
            self.add(scan)
        original = Path.stat
        checks = []

        def stat(path, *args, **kwargs):
            if path == self.data:
                checks.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", stat):
            first = self.load()
            self.assertEqual(len(first), 14)
            self.assertEqual(self.load(4), first[:4])
            first[0]["quotes"].clear()
            self.assertTrue(self.load()[0]["quotes"])
            self.assertEqual(self.reader.call_count, 14)
            self.assertEqual(len(checks), 3)
        with patch.object(evidence, "_CACHE_SIZE", 12):
            self.load()
            self.reader.reset_mock()
            self.assertEqual(len(self.load()), 14)
            self.assertEqual(len(evidence._verified), 12)
            self.assertEqual(self.reader.call_count, 2)

    def test_append_correction_and_missing_pixels(self):
        self.add(1)
        self.load()
        self.add(2)
        self.assertEqual([s["scan"] for s in self.load()], [2, 1])
        self.assertEqual(self.reader.call_count, 2)
        # Correct only the second scan. A disagreement must never inherit its old success.
        rows = self.data.read_text().splitlines()
        self.data.write_text("".join((r.replace(",10", ",123") if r.startswith("2,") else r) + "\n" for r in rows))
        self.assertEqual([s["scan"] for s in self.load()], [1])
        self.assertIn("Capture mismatch", self.notices[0])
        self.assertEqual(self.reader.call_count, 3)
        image = self.completed / "scan_000002_000.png"
        image.write_text("123")
        self.assertEqual(self.load()[0]["quotes"][0]["stock"], 123)
        image.unlink()
        self.assertEqual([s["scan"] for s in self.load()], [1])
        image.write_text("123")
        self.assertEqual(len(self.load()), 2)
        write(image.with_suffix(".json"), session="other")
        self.assertEqual([s["scan"] for s in self.load()], [1])
        self.assertIn("metadata mismatch", self.notices[0])

    def test_incomplete_repaired_and_revised_local_evidence(self):
        plan = self.add(1)
        result = plan.with_suffix(".result.json")
        original = json.loads(result.read_text())
        result.unlink()
        self.assertFalse(self.load())
        write(result, **original)
        self.assertEqual(len(self.load()), 1)
        coverage = plan.with_suffix(".coverage.json")
        write(coverage, status="partial", verified=0, requested=1)
        self.assertFalse(self.load())
        self.assertIn("Partial discovery", self.notices[0])
        write(coverage, status="complete", session="desk-one", scan_id=1, requested=1,
              verified=1, usable=1, markets=[dict(pair=PAIR, status="verified")])
        self.assertEqual(len(self.load()), 1)
        original["plan"]["candidates"].append({"route": PAIR})
        write(result, **original)
        self.assertEqual(self.load()[0]["candidates"], [{"route": PAIR}])
        inputs = plan.with_suffix(".input.json")
        data = inputs.read_text()
        write(inputs, request={})
        self.assertFalse(self.load())
        inputs.write_text(data)
        self.assertEqual(len(self.load()), 1)
        plan.write_text(plan.read_text().replace("desk-one", "desk-other"))
        self.assertFalse(self.load())

    def test_reconnect_league_and_fee_dependencies(self):
        self.add(1, modern=False)
        self.add(2)
        self.load()
        write(self.fees, fee=2)
        self.load()
        self.assertEqual(self.reader.call_count, 3)
        self.assertEqual(self.reader.call_args.args[0].name, "scan_000001_000.png")
        with patch.object(evidence, "_captures", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.load()
        self.assertEqual(len(self.load()), 2)
        self.assertEqual(self.reader.call_count, 5)
        write(self.share / "league.json", **dict(CONFIG, league="Other"))
        with self.assertRaisesRegex(ValueError, "League mismatch"):
            self.load()
        write(self.root / "league.json", **dict(CONFIG, league="Other"))
        self.assertFalse(self.load())
        self.assertEqual(len(self.notices), 2)

    def test_one_unreadable_directory_entry_only_rechecks_its_own_scan(self):
        from contextlib import nullcontext
        from unittest.mock import Mock

        self.add(1)
        self.add(2)
        expected = self.load()
        original = evidence.os.scandir

        def listing(folder):
            if folder != self.completed:
                return original(folder)
            with original(folder) as entries:
                files = list(entries)
            unreadable = Mock()
            unreadable.name = "scan_000001_000.png"
            unreadable.stat.side_effect = PermissionError
            return nullcontext([unreadable if f.name == unreadable.name else f for f in files])

        with patch.object(evidence.os, "scandir", listing):
            self.reader.reset_mock()
            self.assertEqual(self.load(), expected)
            self.assertEqual(self.load(), expected)
            self.assertEqual([c.args[0].name for c in self.reader.call_args_list], ["scan_000001_000.png"] * 2)

    def test_warm_history_does_not_freeze_the_recommendation(self):
        from datetime import datetime
        from types import SimpleNamespace

        import market_discovery as discovery
        import market_search as search
        import market_sequence as sequence
        import market_themes as themes
        from market_store import stamp
        from test_market_discovery import A, V, ITEMS, FEES, T, board

        self.add(1)
        write(self.root / "live" / "last_processed.json", last_processed_id=1)
        settings = SimpleNamespace(league_share=self.share, archive_share=self.root)
        self.enterContext(patch.object(themes, "ROOT", self.root))
        write(self.root / "currency_extras.json")
        write(self.fees, **FEES)
        self.enterContext(patch.object(themes.desk, "coverage", return_value=(ITEMS, ITEMS)))
        self.enterContext(patch.object(discovery, "now", return_value=datetime.fromisoformat(stamp(T + 60))))
        research = self.enterContext(patch.object(discovery, "research", return_value=board()))
        resources = self.enterContext(patch.object(discovery, "resources", return_value=({}, {}, {"gold": 10})))

        def suggest(session, **options):
            return sequence.recommend(
                profile=self.root, settings=settings, session=session, policy="adaptive", **options
            )

        first = suggest("desk-one")
        self.assertEqual(first["observations"], [1])
        self.assertTrue(first["data_through"])
        self.assertEqual(first["resources"]["gold"], 10)
        self.assertEqual(first, suggest("desk-one"))
        resources.return_value = ({A: 7}, {A: 0.125}, {"gold": 500})
        research.side_effect = PermissionError("archive offline")
        draft = search.document("Manual", [PAIR], pinned=[PAIR], excluded=[V])
        second = suggest("desk-two", base=draft)
        self.assertEqual(second["session"], "desk-two")
        self.assertEqual(second["editor"], draft)
        self.assertEqual(second["observations"], [1])
        self.assertEqual(second["resources"]["gold"], 500)
        self.assertEqual(second["materials"][A]["held"], 7)
        self.assertIsNone(second["data_through"])
        self.assertIn("archive offline", " ".join(second["notices"]))
        self.assertEqual(self.reader.call_count, 1)
        research.side_effect = None
        self.assertTrue(suggest("desk-two")["data_through"])
        self.assertEqual(self.reader.call_count, 1)
