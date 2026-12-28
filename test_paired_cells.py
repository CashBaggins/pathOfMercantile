"""Offline shadow safety checks. Never open a desktop, wallet or evidence folder."""
from datetime import datetime, timezone
from hashlib import blake2b
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

from bag_objects import Objects
import currency_tab as ct
import dedicated_tabs as tabs
import paired_cells as pc


def sample(seed=17):
    a = np.zeros((68, 68, 3), dtype=np.uint8)
    cv.circle(a, (28, 37), 20, (180, 35, seed), -1)
    cv.line(a, (11, 52), (54, 23), (37, 244, seed), 4)
    return a


def stamp(a):
    return blake2b(a[4:64, 4:64].tobytes(), digest_size=16).hexdigest()


class PositiveEvidence(unittest.TestCase):
    def test_footprint_complete_nonwrapping_and_same_pair(self):
        a = sample()
        b = np.rot90(a).copy()
        pack = Objects({"equipment": np.array([[a, b], [b, a]])}, "fixture")
        cells = {1: a, 2: b, 13: b, 14: a}
        self.assertEqual(set(pack.classify(cells)), set(cells))
        self.assertFalse(pack.classify({1: a, 2: b, 13: b}))
        self.assertFalse(pack.classify({11: a, 12: b, 23: b, 24: a}))
        self.assertFalse(pack.classify({**cells, 14: b}))
        self.assertFalse(pack.classify({1: b, 2: a, 13: a, 14: b}))
        with self.assertRaises(ValueError):
            pack.classify({**cells, 2: cv.resize(b, (51, 51))})

    def test_number_obstruction_tint_and_collisions(self):
        a = sample()
        pack = Objects({"tablet": a[None, None]}, "fixture")
        self.assertEqual(pack.classify({40: a})[40].label, "tablet")
        self.assertEqual(pack.classify({2: cv.resize(a, (51, 51))})[2].label, "tablet")
        numbered = a.copy()
        numbered[6:17, 9:12] = 255
        covered = a.copy()
        covered[15:45, 12:36] = 38
        for bad in (numbered, covered, a[:, :, ::-1], np.zeros_like(a)):
            self.assertFalse(pack.classify({40: bad}))
        duplicate = Objects({"one": a[None, None], "two": a[None, None]}, "fixture")
        self.assertFalse(duplicate.classify({40: a}))
        for i in range(180):
            pack.classify({i % 60: sample(i)})
        self.assertLessEqual(len(pack.cache), 96)
        with self.assertRaises(ValueError):
            Objects.load(Path(__file__))
        with patch.dict(ct.stack_marks.LIMITS, {"unreviewed item": 5}):
            with self.assertRaisesRegex(ValueError, "unreviewed bag reference pack"):
                Objects.load(Path(__file__))

    def test_retains_identity_only_when_positively_identified(self):
        name = "Chaos Orb"
        for issue in ("digits", "over limit 21/20", "abbreviated 1K", "decimal 1.1"):
            self.assertEqual(pc._decision((name, None, issue, .92), None),
                             dict(kind="quantity", item=name, reason=issue))
        for issue in ("icon", "unverified vacancy", "obscured"):
            fixed = pc._decision((name, None, issue, .9), name)
            self.assertEqual(fixed["kind"], "ambiguous")
            self.assertEqual(fixed["candidates"], [name])
            self.assertTrue(fixed["exhaustive"])
            free = pc._decision((None, None, issue, .9), None)
            self.assertNotIn("candidates", free)
        for raw in ((None, None, None, .4), (None, False, None, None),
                    (None, 7, "icon", .6), (name, 1, "highlighted", .88),
                    (name, True, None, None), (name, 0, None, None)):
            value = pc._decision(raw, None)
            self.assertEqual(value["kind"], "ambiguous")
            self.assertNotIn("count", value)
        for family, siblings in pc.SHARED.items():
            result = pc._decision((family, 10, None, .97), None)
            self.assertTrue(set(siblings) <= set(result["candidates"]))
            self.assertFalse(result.get("exhaustive"))
            self.assertNotIn("count", result)

    def test_zero_for_gear_never_proves_empty(self):
        a = sample()
        with patch.dict(ct.VACANCIES, gear=[stamp(a)], bag=[]):
            frame = pc._Frame({})
            frame.add("bag", ct.BAG[0], None, a, (None, 0, None, None), "vacancy-hit")
            self.assertEqual(next(iter(frame.cells.values()))["reason"], "gear interior")
            self.assertIn(0, frame.eligible)
            with self.assertRaises(ValueError):
                frame.add("bag", ct.BAG[1], None, sample(72), (None, 0, None, None), "vacancy-new")


class PairedCapture(unittest.TestCase):
    def setUp(self):
        self.reader = pc.TappedReader()
        self.p = pc.Producer(pc.Scope("test", "session", "character", "scanner", "art", "seed"))
        self.at = datetime.now(timezone.utc).isoformat()
        self.rgb = np.full((1440, 2560, 3), 28, np.uint8)
        blank = stamp(self.rgb)
        self.enterContext(patch.dict(ct.VACANCIES, bag=[blank], flex=[blank],
                                     fixed=dict.fromkeys(pc.LOCKED.values(), blank)))
        for rect, a in zip(ct.ANCHORS, self.reader.anchors):
            ct.crop(self.rgb, rect)[:] = a
        self.tab = ct.crop(self.rgb, ct.TAB)
        self.pack = ct.crop(self.rgb, ct.PACK)

    def draw(self, pos, name="Divine Orb", n="1"):
        x, y = pos
        self.rgb[y:y+68, x:x+68] = 28
        self.rgb[y+26:y+61, x+8:x+61] = self.reader.icons[name]
        x += 7
        for d in n:
            mask = self.reader.digits[d]
            h, w = mask.shape
            self.rgb[y+7:y+7+h, x:x+w][mask] = 255
            x += w+2

    def read(self):
        self.reader.frame = self.p._begin()
        try:
            return self.reader.read(self.tab, self.pack, at=self.at)
        finally:
            self.reader.frame = None

    def finish(self, reading, **kwargs):
        sync = SimpleNamespace(previous=reading, matches=3, automatic=True, prior_manual=set(),
                               pending=False, audit={"warnings": []}, checked=True, handled=reading)
        vars(sync).update(kwargs)
        return json.loads(self.p.finish(reading, sync).data)

    def test_one_original_decision_per_cell_and_changed_counts_on_icon_hit(self):
        for pos in (ct.FIXED["Divine Orb"], ct.FLEX[2], ct.BAG[5], ct.BAG[29]):
            self.draw(pos)
        control = ct.Reader().read(self.tab, self.pack)
        with patch.object(self.reader, "read_slot", wraps=self.reader.read_slot) as reads:
            view = self.read()
            self.assertEqual(view, control)
            first = self.finish(view)
            self.assertEqual(reads.call_count, 111)
        self.assertTrue(first["guarded"])
        self.assertEqual({c["capture"] for c in first["cells"]}, {"scanner/1"})
        self.assertEqual(len(first["cells"]), 111)
        self.assertEqual([c["count"] for c in first["cells"] if c["kind"] == "stack"], [1]*4)
        self.draw(ct.BAG[5], n="2")
        other = self.finish(self.read())
        item = other["cells"][-55]
        self.assertIn("icon-hit", item["evidence"])
        self.assertEqual(item["count"], 2)
        self.assertEqual(item["capture"], "scanner/2")
        self.assertNotEqual(first["cells"][-55]["evidence"].split("/")[0],
                            item["evidence"].split("/")[0])

    def test_ambiguous_lead_survives_cache_but_never_confirms(self):
        self.draw(ct.BAG[0])
        with patch.object(ct.Reader, "_rank_icons", return_value=("Greater Rebirth Rune", .91, .90)):
            for _ in range(2):
                c = self.finish(self.read())["cells"][-60]
                self.assertEqual(c["kind"], "ambiguous")
                self.assertIn("Greater Rebirth Rune", c["candidates"])
                self.assertFalse(c.get("exhaustive"))
                self.assertNotIn("count", c)
        self.draw(ct.BAG[0], name="Chaos Orb")
        self.assertNotIn("candidates", self.finish(self.read())["cells"][-60])

    def test_full_safeguards_and_explicit_interruptions(self):
        for kwargs in (dict(pending=True), dict(automatic=False), dict(checked=None),
                       dict(audit={"warnings": ["transfer"]}), dict(handled=None)):
            self.assertTrue(self.finish(self.read(), **kwargs)["veto"])
        for i in (1, 2):
            self.assertFalse(self.finish(self.read(), matches=i)["veto"])
        self.assertTrue(self.finish(self.read(), matches=1)["veto"])
        stale = self.read()
        self.read()
        self.assertFalse(self.finish(stale)["guarded"])
        self.assertFalse(self.finish(stale)["guarded"])
        gap = json.loads(self.p.finish(None, None, interrupted="paused").data)
        self.assertEqual(gap["veto"], "paused")
        self.assertEqual(gap["cells"], [])
        self.reader.frame = self.p._begin()
        self.reader.read_bag(self.pack)
        self.assertFalse(self.p.current.cells)
        self.assertFalse(self.finish(None)["guarded"])

    def test_obscured_nonfinite_missing_and_shadow_failure(self):
        x, y = ct.FLEX[0]
        self.rgb[y:y+68, x:x+68] = 0
        poll = self.finish(self.read())
        self.assertFalse(poll["guarded"])
        self.assertEqual(poll["veto"], "obscured pair")
        view = self.read()
        self.p.current.cells.popitem()
        missing = self.finish(view)
        self.assertFalse(missing["guarded"])
        self.assertEqual(missing["cells"][-1]["kind"], "missing")
        view = self.read()
        next(iter(self.p.current.cells.values()))["icon_score"] = float("nan")
        self.assertFalse(self.finish(view)["guarded"])
        with patch.object(pc._Frame, "add", side_effect=RuntimeError):
            view = self.read()
            self.assertEqual(view, ct.Reader().read(self.tab, self.pack))
            self.assertFalse(self.finish(view)["guarded"])

    def test_one_gap_on_idle_and_sequence_survives_plan_change(self):
        self.assertIsNone(self.p.event(None, None))
        self.finish(self.read())
        gap = json.loads(self.p.event(None, None, interrupted="scan").data)
        self.assertFalse(gap["guarded"])
        self.assertEqual((gap["panel"], gap["layout"], gap["cells"]), ("currency", 1, []))
        self.assertIsNone(self.p.event(None, None))
        self.p.revise(pc.Scope("test", "session", "other", "scanner", "art", "second"))
        new = self.finish(self.read())
        self.assertEqual((new["seq"], new["revision"], new["character"]), (3, "second", "other"))
        self.read()
        with self.assertRaises(ValueError):
            self.p.revise(self.p.scope)

    def test_dedicated_cache_rejects_result_not_from_this_tile(self):
        frame = pc._Frame({})
        frame.reading = ct.Reading({}, {}, (), panel="ritual")
        pos = next(iter(tabs.RITUAL))
        self.reader.dedicated_cache["ritual", 1, pos] = ("old", (None, 0, None, None))
        with self.assertRaises(ValueError):
            frame.dedicated(self.reader, self.tab, {})

    def test_no_pack_never_excludes_ignored_item_and_no_conflict_override(self):
        x, y = ct.BAG[0]
        self.rgb[y:y+68, x:x+68] = sample()
        self.assertEqual(self.finish(self.read())["cells"][-60]["kind"], "ambiguous")
        self.p.objects = Objects({"gear": sample()[None, None]}, "fixture")
        proof = self.finish(self.read())["cells"][-60]
        self.assertEqual(proof["kind"], "excluded")
        self.assertIn("/object:fixture:gear:0:1x1:", proof["evidence"])
        with patch.object(ct.Reader, "read_slot", return_value=("Divine Orb", None, "digits", .97)):
            frame = pc._Frame({})
            self.reader._pair = frame
            self.reader.read_slot(sample(), ct.BAG[0], None, bag=True)
            self.assertFalse(frame.eligible)
            self.assertEqual(next(iter(frame.cells.values()))["kind"], "quantity")

    def test_current_currency_and_dedicated_layouts(self):
        ct.crop(self.rgb, ct.ANCHORS[1])[:] = 0
        with (patch.object(tabs, "inspect", return_value=(None, None, None)),
              patch.object(ct.currency_layout, "inspect",
                           return_value=SimpleNamespace(confirmed=True))):
            self.assertEqual(self.finish(self.read())["layout"], 2)
        for panel, layout in (("essence", 1), ("essence", 2), ("ritual", 1), ("runes", 1)):
            with (patch.object(tabs, "inspect", return_value=(panel, layout, None)),
                  patch.object(tabs, "read_slot", return_value=(None, 0, None, None)) as lookup):
                first, second = (self.finish(self.read()) for _ in range(2))
                count = len(pc.storage(panel, layout))
                self.assertEqual(lookup.call_count, count)
                self.assertEqual(first["panel"], panel)
                self.assertEqual(len(second["cells"]), count+60)
                self.assertTrue(all("slot-hit" in c["evidence"] for c in second["cells"][:count]))
                if panel == "essence":
                    self.assertEqual(sum("/misc/" in c["evidence"] for c in first["cells"]), 4)

    @unittest.skipUnless(importlib.util.find_spec("partial_journal"), "parallel consumer checkout")
    def test_consumer_compatibility(self):
        import partial_journal
        import partial_replay
        view = self.read()
        sync = SimpleNamespace(previous=view, matches=1, automatic=True)
        packet = self.p.finish(view, sync)
        decoded = partial_journal.parse(packet.data)
        self.assertTrue(decoded.guarded)
        self.assertEqual(decoded.capture, packet.capture)
        for panel, layout in (("currency", 1), ("currency", 2), ("essence", 1),
                              ("essence", 2), ("ritual", 1), ("runes", 1)):
            grid = list(partial_replay.positions(panel, layout))
            expected = {pos: slot.fixed for pos, slot in grid if not slot.bag}
            self.assertEqual(pc.storage(panel, layout), expected)
            self.assertEqual([pos for pos, slot in grid if slot.bag], ct.BAG)

    @unittest.skipUnless(sys.platform == "win32", "mocked Win32 capture")
    def test_single_guarded_grab_and_interrupted_poll(self):
        with (patch("mss.mss") as screen, patch("win32gui.GetForegroundWindow", return_value=12),
              patch("win32gui.GetWindowText", return_value="Path of Exile 2"),
              patch("win32gui.GetClientRect", return_value=(0, 0, 2560, 1440)),
              patch("win32gui.ClientToScreen", return_value=(0, 0)),
              patch("win32gui.WindowFromPoint", return_value=12),
              patch("win32api.GetCursorPos", return_value=(1300, 670)) as pointer):
            def grab(box):
                return cv.cvtColor(ct.crop(self.rgb, box), cv.COLOR_RGB2BGRA)
            screen.return_value.grab.side_effect = grab
            source = pc.PairedSource(self.p)
            self.assertTrue(self.finish(source.poll())["guarded"])
            grabs = [c.args[0] for c in screen.return_value.grab.call_args_list]
            self.assertEqual(grabs.count(ct.WALLET_FRAME), 1)
            pointer.return_value = ct.BAG[4]
            self.assertFalse(self.finish(source.poll())["guarded"])
            screen.return_value.grab.side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                source.poll()
            self.assertFalse(self.finish(None)["guarded"])
            self.assertIsNone(source.reader.frame)
