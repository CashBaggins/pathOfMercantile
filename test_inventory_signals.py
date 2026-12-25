"""Offline controls for individual evidence. Use only synthetic inputs."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import sys
import unittest
from unittest.mock import patch

import currency_tab as ct
import inventory_evidence as ie
import inventory_signals as sig
import test_inventory_evidence as evidence
import test_inventory_probe as probes


def event(serial=1, **kwargs):
    stamp = 1000 + serial/5
    return dict(dict(id=f"desk/{serial}", opening="visit", area="map", seed="17", panel="bag",
                     utc=datetime.fromtimestamp(stamp, timezone.utc).isoformat(), receipt=stamp+.08,
                     guard="Bag unclear", cursor=False, held=False,
                     mask="+q!c-ugoh?" + "."*50,
                     items=[[0, "Chaos Orb", 5, .994], [1, "Regal Orb", None, .97],
                            [8, "Scroll of Wisdom", None, .85]],
                     reasons=[[1, "digits"], [8, "highlighted"]],
                     candidates=[[2, "Chaos Orb", 3, .94]]), **kwargs)


class Points(unittest.TestCase):
    def setUp(self):
        self.history = sig.History()
        self.consume = lambda row: self.history.push("inventory_v1", row)

    def test_cell_facts_do_not_settle_or_leak_candidates(self):
        row = event()
        before = json.dumps(row)
        point = self.history.push("inventory_probe_v1", row)
        facts = point["cells"]
        self.assertEqual([x["count"] for x in facts[:11]], [5]+[None]*9+[0])
        self.assertEqual(facts[1]["item"], "Regal Orb")
        self.assertEqual(facts[8]["issue"], "highlighted")
        self.assertEqual(facts[6]["kind"], "equipment")
        self.assertIsNone(facts[2]["item"])
        self.assertFalse(point["tab"])
        self.assertEqual(json.dumps(row), before)
        self.assertTrue(point["evidence_only"])
        self.assertIsNone(self.consume(row)["prior_id"])

    def test_unknown_is_a_state_not_a_reset_of_neighbors(self):
        self.consume(event())
        next_row = event(2)
        next_row["items"][0][2] = 6
        second = self.consume(next_row)
        self.assertTrue(second["cells"][0]["changed"])
        self.assertIsNone(second["cells"][1]["changed"])
        self.assertFalse(second["cells"][59]["changed"])
        self.assertEqual(second["cells"][0]["prior"]["count"], 5)
        third = event(3)
        third["items"].append(third["items"][0])
        invalid = self.consume(third)
        self.assertEqual(invalid["cells"][0]["kind"], "unknown")
        self.assertEqual(invalid["cells"][1]["item"], "Regal Orb")
        last = self.consume(event(4))
        self.assertIsNone(last["cells"][0]["changed"])
        self.assertNotIn("prior", last["cells"][0]["prior"])
        self.assertEqual(last["prior_id"], "desk/3")

    def test_gaps_and_breaks_cut_prior(self):
        for overrides in (dict(opening="new"), dict(panel="other_stash"), dict(seed=None),
                          dict(id="another/2"), dict(area=None), dict(generation=2),
                          dict(warning="unavailable"), dict(loss_epoch=1), dict(panel_at_receipt="merchant")):
            self.history.reset()
            self.consume(event())
            self.assertIsNone(self.consume(event(2, **overrides))["prior_id"])
        self.assertIn("gap", self.consume(dict(gap="overrun", lost=4)))
        self.assertIsNone(self.consume(event(3))["prior_id"])
        self.assertIn("gap", self.consume(event(3)))
        self.assertIn("gap", self.consume(event(3)))
        self.assertIn("gap", self.consume(event(4, mask="."*59)))
        self.assertIsNone(self.consume(event(5))["prior_id"])

    def test_bad_tab_cannot_destroy_good_bag(self):
        bad = self.consume(event(tab_v1=dict(layout=2, cells=[])))
        self.assertIn("tab_gap", bad)
        self.assertEqual(bad["cells"][0]["count"], 5)
        self.assertFalse(list(sig.tab_samples(bad)))

    def test_tab_identity_independent_of_fixed_label(self):
        reading = object()
        grid = [*ct.FIXED.items(), *ct.TIER_SLOTS.items(), *((None, p) for p in ct.FLEX)]
        rows = [(p, n, (n, None, "unverified vacancy", None)) for n, p in grid]
        for i, issue in enumerate(("digits", "icon", "obscured")):
            p, name, _ = rows[i]
            rows[i] = p, name, (name, None, issue, .999)
        rows[-2] = rows[-2][0], None, (None, 0, None, None)
        rows[-1] = rows[-1][0], None, ("Divine Orb", 3, None, .988)
        with self.assertRaises(ValueError):
            ie._paired_tab(object(), (reading, 2, rows))
        tab = ie._paired_tab(reading, (reading, 2, rows))
        def capture(n, **extra):
            return self.consume(event(n, guard="Reading", panel="currency", tab_v1=tab,
                                      held=True, **extra))
        first = capture(1)
        self.assertEqual(first["tab"][0]["kind"], "quantity")
        self.assertIsNone(first["tab"][1]["item"])
        self.assertIsNone(first["tab"][2]["item"])
        self.assertIsNone(first["tab"][3]["count"])
        self.assertEqual(first["tab"][-2]["count"], 0)
        self.assertEqual(first["tab"][-1]["count"], 3)
        samples = list(sig.tab_samples(capture(2)))
        self.assertEqual(samples[-1][1]["previous"], ["Divine Orb", 3, None])
        self.assertTrue(samples[-1][1]["held"])
        self.assertIsNone(list(sig.tab_samples(capture(4)))[-1][1]["previous"])
        self.assertFalse(list(sig.tab_samples(capture(5, receipt=1006))))
        stale = datetime.fromtimestamp(1010, timezone.utc).isoformat()
        six = capture(6, utc=stale, receipt=1010.1)
        self.assertIsNone(list(sig.tab_samples(six))[-1][1]["previous"])


@unittest.skipUnless(sys.platform == "win32", "mocked Windows API")
class Capture(unittest.TestCase):
    def test_held_pair_through_actual_trace(self):
        import test_capture_reliability as reliability
        desktop = evidence.fixture(self, paired=True)
        original = desktop.wallet.read_bytes()
        desktop.fake.draw(ct.FIXED["Chaos Orb"], "Chaos Orb", "5")
        desktop.fake.draw(ct.BAG[10], "Chaos Orb", "2")
        x, y = ct.BAG[57]
        desktop.fake.rgb[y:y+68, x:x+68] = 0
        reader = desktop.source.reader
        with (closing(sqlite3.connect(":memory:")) as db,
              patch("inventory_feed.Recorder", return_value=desktop.recorder),
              patch.object(reader, "read_slot", wraps=reader.read_slot) as reads):
            rows = reliability.record_ticks(db, desktop.ui.currency_feed, desktop.tick)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet").fetchone()[0], 0)
            self.assertEqual(reads.call_count, 111)
        row, = [e for _, _, trace in rows for e in trace.get("inventory_v1", [])]
        self.assertTrue(row["held"])
        self.assertEqual(len(row["tab_v1"]["cells"]), 51)
        obs = sig.History().push("inventory_v1", row)
        self.assertEqual(obs["cells"][10]["count"], 2)
        self.assertEqual(obs["cells"][57]["issue"], "obscured")
        self.assertEqual(next(c for c in obs["tab"] if c["item"] == "Chaos Orb")["count"], 5)
        self.assertEqual(desktop.wallet.read_bytes(), original)
        self.assertIsNone(reader.tab_observation)

    def test_tab_failure_is_local_and_cursor_has_no_tab(self):
        desktop = evidence.fixture(self, paired=True)
        desktop.fake.draw(ct.BAG[12], "Chaos Orb", "2")
        with patch.object(ie, "_paired_tab", side_effect=ValueError):
            desktop.tick()
        row, = desktop.drain()
        self.assertEqual(row["tab_gap"], "unpaired tab")
        self.assertEqual(row["mask"][12], "+")
        desktop.pointer.return_value = ct.BAG[12]
        desktop.tick()
        for row in desktop.drain():
            self.assertNotIn("tab_v1", row)


class FastPath(unittest.TestCase):
    def setUp(self):
        f = self.f = probes.Frames()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.draw(5)

    def test_exact_repeat_only_with_same_visibility(self):
        f = self.f
        _, x, y, pixels, ptr = f.guard()
        decoder = f.p.decoder
        def run(stamp, mask=ptr, **meta):
            return decoder.decode(dict(opening="a", panel=None, **meta),
                                  (stamp, x, y, pixels, mask))
        self.assertEqual(run(100)["mask"][5], "+")
        with patch.object(decoder, "_read", wraps=decoder._read) as reads:
            self.assertIsNone(run(100.2))
            self.assertTrue(run(103))
            self.assertEqual(reads.call_count, 0)
            self.assertEqual(run(103.1, " "*5+"!"+" "*54)["items"], [])
            self.assertTrue(run(103.2))
            pixels[0, 0, 0] ^= 1
            self.assertIsNone(run(103.3))
            self.assertEqual(reads.call_count, 1)
            self.assertTrue(run(103.4, generation=2))
            decoder.invalidate()
            self.assertTrue(run(103.5, generation=2))

    def test_guard_gap_then_recovery_before_heartbeat(self):
        f = self.f
        f.tick()
        f.p.pending.join()
        f.p.next = 0
        f.clear = lambda x, y: False
        first, gap = f.tick()
        self.assertEqual(gap["gap"], "covered")
        f.p.next = 0
        f.clear = lambda x, y: True
        f.tick()
        f.p.pending.join()
        recovered, = f.tick()
        self.assertEqual(first["items"], recovered["items"])
        self.assertGreater(recovered["generation"], first["generation"])
        self.assertEqual(recovered["opening"], first["opening"])
