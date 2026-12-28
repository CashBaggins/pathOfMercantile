"""CPU-only generated fixtures. No desktop access, game data, or wallet files."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from capture_evidence import Evidence
import quantity_probe as probe
import quantity_report as report
import quantity_shadow as shadow


NAME = "Vaal Orb"
XY = probe.ct.BAG[0]
BASE = (NAME, None, "digits", .99)


def tile(value):
    a = np.full((68, 68, 3), 30, dtype=np.uint8)
    x = 8
    for digit in str(value):
        glyph = probe.STENCILS[digit]
        h, w = glyph.shape
        block = a[5:5+h, x-1:x+w-1]
        block[glyph >= 0] = glyph[glyph >= 0, None]
        x += w
    return a


def controls(name=NAME):
    b = probe.References()
    for n in (1, 3):
        b._add(tile(n), "bag", 1, XY, name, n, str(n))
    return b


class ProbeTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("POM_QUANTITY_REGRESSION"), "optional private native replay")
    def test_private_held_stack_and_erasure(self):
        from PIL import Image
        import currency_validation
        folder = Path(os.environ["POM_QUANTITY_REGRESSION"])
        refs = probe.References.load(folder/"controls.json", currency_validation.revision())
        with self.assertRaisesRegex(ValueError, "Calibration drift"):
            probe.References.load(folder/"controls.json", "unexpected-revision")
        reader = probe.ct.Reader()
        raw, meta, a = currency_validation._load(
            folder/"native-0439.png",
            "58969bf3b5fd45483525175068dcd1294d17f1f98ccccab36848343ee9e96774")
        xy = tuple(meta["origin"])
        def read(tile):
            baseline = reader.read_slot(tile, xy, None, bag=True)
            return probe.evaluate(refs, tile, "bag", 1, xy, baseline)
        self.assertEqual(reader.read_slot(a, xy, None, bag=True)[:3],
                         ("Orb of Augmentation", 27, None))
        result = read(a)
        self.assertEqual((result["candidate"], result["status"]), (27, "quantity only"))
        self.assertNotIn(sha256(a.tobytes()).hexdigest(), result["refs"])
        damaged = a.copy()
        damaged[:28, 16:27] = 28
        self.assertIsNone(reader.read_slot(damaged, xy, None, bag=True)[1])
        self.assertIsNone(read(damaged)["candidate"])
        def control(digest):
            with Image.open(folder/"data"/(digest+".png")) as im:
                tile = np.array(im)
            self.assertEqual(sha256(tile.tobytes()).hexdigest(), digest)
            return tile
        short = control("eb6f5330543070c259d90df48826821d133485010a91a3076919e407ac3b292e")
        damaged[:28, 16:] = a[:28, 16:]
        damaged[:28, 17:] = short[:28, 17:]
        self.assertNotEqual(read(damaged)["status"], "alternative")
        good = control("07174eb1a642931af8d9b7b8ce1f47a3bbe11e7844ec5a144caa4ce5da3b33ab")
        item = "Orb of Transmutation"
        pos = probe.ct.FIXED[item]
        baseline = reader.read_slot(good, pos, item, bag=False)
        self.assertEqual(baseline[:3], (item, 77, None))
        self.assertIsNone(probe.evaluate(refs, good, "tab", 1, pos, baseline)["candidate"])

    def test_separate_glyphs_suffix_identity_and_tier(self):
        a = tile(12)
        def run(bank, baseline=BASE, panel="bag", layout=1):
            return probe.evaluate(bank, a, panel, layout, XY, baseline)
        self.assertEqual(run(controls())["status"], "alternative")
        self.assertEqual(run(controls(), (NAME, 11, None, .99))["status"], "conflict")
        for why in ("abbreviated 1K", "over limit", "highlighted", "decimal", "icon", "obscured"):
            self.assertIsNone(run(controls(), (NAME, None, why, .999))["candidate"])
        self.assertIsNone(run(controls(), (NAME, None, "digits", .84))["candidate"])
        for options in (dict(panel="tab"), dict(layout=2)):
            self.assertIsNone(run(controls(), **options)["candidate"])
        tiered = "Orb of Augmentation"
        result = run(controls(tiered), (tiered, None, "digits", .99))
        self.assertEqual((result["tier"], result["status"]), ("unproven", "quantity only"))
        a[52, 30] += 1
        self.assertIsNone(run(controls())["candidate"])

    def test_no_single_reference_or_hidden_suffix(self):
        bank = probe.References()
        bank._add(tile(1), "bag", 1, XY, NAME, 1, "a")
        def check(a):
            return probe.evaluate(bank, a, "bag", 1, XY, BASE)
        self.assertEqual(check(tile(12))["suffix"], "insufficient references")
        with self.assertRaises(ValueError):
            bank._add(tile(1), "bag", 1, XY, NAME, 1, "repeat")
        conflict = tile(3)
        conflict[8, 40] = 5
        with self.assertRaises(ValueError):
            bank._add(conflict, "bag", 1, XY, NAME, 3, "bad")
        bank._add(tile(3), "bag", 1, XY, NAME, 3, "b")
        self.assertEqual(check(tile(12))["candidate"], 12)
        self.assertIsNone(check(tile(99))["candidate"])
        for x in (14, 21, 34):
            damaged = tile(12)
            damaged[:26, x:x+5] = 37
            self.assertIsNone(check(damaged)["candidate"])
        self.assertIsNone(check(tile(12)[:, :-1])["candidate"])
        # Replacing *all* evidence with pristine artwork is indistinguishable.
        # This is deliberately recorded as a limit of pixel-only verification.
        self.assertEqual(check(tile(2))["candidate"], 2)

    def test_vacancy_never_follows_a_failed_icon_or_location_change(self):
        a = np.full((68, 68, 3), 32, dtype=np.uint8)
        xy = probe.ct.FIXED[NAME]
        refs = probe.References()
        refs._add(a, "tab", 2, xy, None, 0, "clear")
        a[12, 16, 2] += 1
        base = (NAME, None, "unverified vacancy", None)
        def check(panel="tab", pos=xy, layout=2, baseline=base):
            return probe.evaluate(refs, a, panel, layout, pos, baseline)["candidate"]
        self.assertEqual(check(), 0)
        self.assertIsNone(check("bag"))
        self.assertIsNone(check(layout=1))
        self.assertIsNone(check(pos=probe.ct.FLEX[0]))
        self.assertIsNone(check(baseline=(NAME, None, "icon", .92)))
        a[26:30, 10:40] += 1
        self.assertIsNone(check())
        a[6:15, 8:14] = 255
        self.assertIsNone(check())


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home/"live/quantity-shadow"
        self.enterContext(patch.object(shadow, "_session", return_value="offline"))
        self.enterContext(patch.dict(os.environ, POM_CAPTURE_EVIDENCE="1", POM_QUANTITY_SHADOW="1"))

    def test_frozen_refs_and_separate_reserve(self):
        self.root.mkdir(parents=True)
        p = self.root/"controls.json"
        p.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            probe.References.load(p, "reader")
        with patch.object(probe, "SNAPSHOT", sha256(p.read_bytes()).hexdigest()):
            p.write_bytes(b'{"reader":"drift"}')
            with self.assertRaises(ValueError):
                probe.References.load(p, "reader")
        for session, expected in (("a","study"),("a","study"),("b","sealed"),
                                  ("b","sealed"),("c","study"),("b","sealed")):
            self.assertEqual(shadow.partition(self.root, session), expected)

    def test_shadow_failure_does_not_poison_primary_diagnostics(self):
        with patch.object(shadow.Study, "observe", side_effect=ValueError("offline")):
            with Evidence(self.home, "currency", shadow=True) as evidence:
                evidence.record("bag", XY, tile(12).tobytes, None, reason="digits", at="time")
                self.assertIsNone(evidence.shadow)
        self.assertEqual((evidence.written, evidence.failed), (1, 0))
        with patch.dict(os.environ, POM_QUANTITY_SHADOW="0"):
            with Evidence(self.home, "currency", shadow=True) as evidence:
                self.assertIsNone(evidence.shadow)

    def test_queue_limit_stale_and_no_wait_for_worker(self):
        with patch.object(shadow.Study, "_run", return_value=None):
            worker = shadow.Study(self.home, "frozen")
        a = tile(12)
        for i in range(40):
            worker.observe("t", "bag", 1, (i, 1), True, a.tobytes, BASE, "signature")
        self.assertEqual((worker.tasks.qsize(), worker.stats["dropped"]), (16, 24))
        with patch.object(shadow, "TTL", -1):
            worker.thread = shadow.Thread(target=worker._run, daemon=True)
            worker.thread.start()
            self.wait_for(lambda: worker.stats["stale"] == 16)
            worker.close()
        self.assertEqual(worker.stats["evaluated"], 0)

    def wait_for(self, test):
        until = time.monotonic()+3
        while not test() and time.monotonic() < until:
            time.sleep(.02)
        self.assertTrue(test())

    def test_stable_pair_compared_without_sending_back_any_answer(self):
        reading = probe.ct.Reading({}, {}, ("Bag",), ())
        sync = SimpleNamespace(prior_manual=set(), automatic=True, pending=True,
                               last_read=None, audit={"warnings":["Bag"]})
        expected = repr(reading)
        with patch.object(probe.References, "load", return_value=controls()):
            with Evidence(self.home, "currency", shadow=True) as writer:
                study = writer.shadow
                a = tile(12)
                for i in (1, 2, 3):
                    writer.record("bag", XY, a.tobytes, None, item=NAME, reason="digits",
                                  match=.997, at=f"2026-01-01T00:00:0{i}+00:00",
                                  signature="unchanged", paired=True)
                    sync.matches = i
                    self.assertIsNone(writer.finish_poll(reading, sync, None))
                a[:] = 0
                self.wait_for(lambda: study.stats["evaluated"] == 1)
        self.assertEqual(study.stats["unchanged"], 2)
        self.assertTrue(sync.pending)
        self.assertIsNone(sync.last_read)
        self.assertEqual(repr(reading), expected)
        self.assertFalse((self.home/"my_currency.json").exists())
        rows = list(report.records(self.root/"study"))
        event, = (x for x in rows if x["kind"] == "tile")
        self.assertEqual(report.pixels(self.root/"study", event), tile(12).tobytes())
        self.assertEqual(event["result"]["candidate"], 12)
        self.assertEqual(report.summary(rows)["optical_upper_bound"], 1)
        self.assertEqual(report.summary(rows)["observed_fraction"], 0)
        labels = {event["rgb"]: dict(reviewers=2, item=NAME, quantity=12)}
        self.assertEqual(report.summary(rows, labels)["wallet"]["all blockers visually verified"], 1)
        labels[event["rgb"]]["quantity"] = 19
        self.assertEqual(report.summary(rows, labels)["reviews"]["wrong quantity"], 1)
        # Unavailable evidence and an unrelated blocker invalidate whole-pair claims.
        settled = next(x for x in rows if x.get("matches") == 3)
        settled["blockers"].append("missing")
        self.assertEqual(report.summary(rows)["optical_upper_bound"], 0)
        (self.root/"study"/event["crop"]).write_bytes(tile(1).tobytes())
        self.assertIsNone(report.pixels(self.root/"study", event))

    def test_rotation_and_partial_writes_are_not_review_labels(self):
        with patch.object(shadow, "TILES", 2), patch.object(shadow, "PAGES", 2), patch.object(shadow, "PAGE_BYTES", 70):
            ring = shadow.Ring(self.home)
            for i in range(6):
                ring.append({"kind":"test", "i":i}, tile(1).tobytes())
            self.assertEqual(len(list(self.home.glob("*.rgb"))), 2)
            self.assertEqual(len(list(self.home.glob("*.jsonl"))), 2)
            with next(self.home.glob("*.jsonl")).open("ab") as f:
                f.write(b"{")
            self.assertTrue(any(r["kind"] == "gap" for r in report.records(self.home)))
