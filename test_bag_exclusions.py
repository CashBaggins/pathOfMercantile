"""Offline preflight. No private pack, profile or screen required.

Before renewing either review pin, separately verify the original pack digest,
challenge complete footprints with the changed artwork (including variants,
counts and obstructed views), and replay reviewed visits and negative controls.
"""
from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import bag_objects as bo
import currency_tab as ct
import paired_cells as pc
import partial_runtime as runtime


class Review(unittest.TestCase):
    def test_catalog_and_reader_art_are_reviewed(self):
        # A test that only expects corrupt packs to fail passes even when
        # every good pack would be rejected before its bytes are checked.
        self.assertEqual(bo._current_catalog(), bo.CATALOG_SHA256,
                         "Review object exclusions against wallet membership and exceptions")
        self.assertEqual(bo._dependencies(self.reader), {})
        self.assertEqual(bo._art_digest(self.reader), bo.ART_SHA256,
                         "Challenge the exclusion pack against the new icon pixels")

    def setUp(self):
        self.reader = ct.Reader()
        self.profile = Path(self.enterContext(TemporaryDirectory()))
        folder = runtime.directory(self.profile)
        folder.mkdir(parents=True)
        (folder / "enabled.json").write_text(json.dumps(runtime.ENABLE), encoding="utf8")
        self.path = folder / runtime.PACK
        self.tile = np.random.default_rng(4).integers(0, 256, (68, 68, 3), dtype=np.uint8)
        buf = BytesIO()
        np.savez_compressed(buf, reviewed=self.tile[None, None])
        self.raw = buf.getvalue()
        self.enterContext(patch.object(bo, "PACK_SHA256", sha256(self.raw).hexdigest()))

    def start(self):
        output = StringIO()
        with redirect_stdout(output):
            obj = runtime._load_objects(self.path.parent, self.reader)
        self.assertNotIn(str(self.profile), output.getvalue())
        return obj, output.getvalue()

    def test_degraded_start_distinguishes_missing_unverified_and_new_catalog(self):
        for data, cause in ((None, "missing"), (self.raw[:-1], "unverified")):
            if data:
                self.path.write_bytes(data)
            obj, message = self.start()
            self.assertIsNone(obj)
            self.assertIn(cause, message)
        self.path.write_bytes(self.raw)
        with patch.dict(ct.stack_marks.LIMITS, {"New exchangeable": 1}):
            obj, message = self.start()
            self.assertIsNone(obj)
            self.assertIn("catalog changed", message)
        obj, message = self.start()
        self.assertIsNotNone(obj)
        self.assertEqual(message, "")

    def test_even_identical_art_cannot_override_a_stack_or_a_hold(self):
        self.path.write_bytes(self.raw)
        obj, _ = self.start()
        for matcher in (obj, None):
            frame = pc._Frame({})
            frame.reading = SimpleNamespace(panel="currency")
            frame.layout = 1
            inputs = [("Exalted Orb", 20, None), ("Expedition Logbook", None, "digits"),
                      (None, None, "obscured"), ("Chaos Orb", None, "icon"), (None, None, None)]
            for pos, result in zip(ct.BAG, inputs):
                frame.add("bag", pos, None, self.tile, (*result, None), "fixture")
            cells = frame.manifest("sample", matcher)[-60:][:5]
            self.assertEqual([c["kind"] for c in cells], [
                "stack", "quantity", "ambiguous", "ambiguous", "excluded" if matcher else "ambiguous"
            ])
            self.assertEqual(cells[0]["count"], 20)
            self.assertEqual(cells[1]["item"], "Expedition Logbook")
            self.assertNotIn("count", cells[1])

    def pair(self):
        # A private-style pack made solely from synthetic test pixels.
        other = np.flip(self.tile, axis=0).copy()
        buf = BytesIO()
        np.savez_compressed(buf, prior=self.tile[None, None], other=other[None, None])
        self.path.write_bytes(buf.getvalue())
        self.enterContext(patch.object(bo, "PACK_SHA256", sha256(buf.getvalue()).hexdigest()))
        return {0: self.tile, 1: other}

    def test_new_icon_conflicts_only_with_its_own_footprint(self):
        tiles = self.pair()
        with patch.dict(ct.stack_marks.LIMITS, {"Candidate": 10}), patch.dict(self.reader.icons):
            self.reader.icons["Candidate"] = np.flip(self.tile[26:61, 8:61], 1)
            obj, _ = self.start()
            self.assertEqual(set(obj.classify(tiles)), {0, 1})
            self.reader.icons["Candidate"] = self.tile[26:61, 8:61]
            changed, msg = self.start()
            self.assertIn("held 1 of 2", msg)
            self.assertEqual(changed.held, {"prior"})
            self.assertEqual(set(changed.classify(tiles)), {1})
            self.assertNotEqual(runtime._calibration(obj), runtime._calibration(changed))
            self.assertEqual(obj.reference, changed.reference)

    def test_same_name_and_alternate_bag_art_are_checked(self):
        tiles = self.pair()
        for table in (self.reader.icons, self.reader.bag_icons):
            with patch.dict(table, {"Orb of Alchemy": self.tile[23:58, 9:62]}):
                obj, _ = self.start()
                self.assertEqual(set(obj.classify(tiles)), {1})

    def test_incomplete_artwork_cannot_clear_unknown_dependencies(self):
        self.pair()
        for bad in (None, self.tile[:34, :53], np.zeros((35, 53, 3), np.uint8)):
            with patch.dict(self.reader.icons, {"Chaos Orb": bad}):
                self.assertIsNone(self.start()[0])
        with patch.dict(self.reader.bag_icons, clear=True):
            self.assertIsNone(self.start()[0])

    def test_one_conflicting_piece_holds_whole_and_preserves_collision(self):
        other = np.flip(self.tile, axis=0).copy()
        buf = BytesIO()
        np.savez_compressed(buf, pair=np.stack([self.tile, other])[None], single=self.tile[None, None])
        self.path.write_bytes(buf.getvalue())
        with patch.object(bo, "PACK_SHA256", sha256(buf.getvalue()).hexdigest()), patch.dict(
                self.reader.icons, {"Chaos Orb": other[26:61, 8:61]}):
            obj, _ = self.start()
            self.assertEqual(obj.held, {"pair"})
            self.assertFalse(obj.classify({0: self.tile, 1: other}))
            self.assertEqual(set(obj.classify({0: self.tile})), {0})

    def test_unverified_index_never_clears_changed_art(self):
        self.pair()
        with patch.object(bo, "REVIEW_SHA256", "wrong"):
            self.assertIsNotNone(self.start()[0])  # Fully reviewed baseline
            with patch.dict(self.reader.icons, {"Chaos Orb": self.tile[26:61, 8:61]}):
                self.assertIsNone(self.start()[0])

    def test_dim_replacement_that_survives_the_matcher_is_a_conflict(self):
        # Bright object detail above a dark interior. The replacement has
        # independent texture but similar average brightness.
        rng = np.random.default_rng(64)
        tile = self.tile.copy()
        tile[20:67, 2:67] = rng.integers(5, 18, (47, 65, 3), dtype=np.uint8)
        icon = rng.integers(5, 18, (35, 53, 3), dtype=np.uint8)
        trial = tile.copy()
        trial[26:61, 8:61] = icon
        self.assertIsNotNone(bo._compare(bo._prepare(trial), bo._prepare(tile)))
        self.assertTrue(bo._overlap(tile, icon))
