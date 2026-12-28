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
        # Catch new art under old names in CI, without hashing assets at startup.
        reader = ct.Reader()
        digest = sha256()
        for table in (reader.icons, reader.bag_icons):
            for name, tile in sorted(table.items()):
                digest.update(name.encode() + b"\0" + tile.tobytes())
        self.assertEqual(digest.hexdigest(),
                         "f5c720b262c31b201f32286267aa0acf22a8510ad9d2224d36de944da303cac0",
                         "Challenge the exclusion pack against the new icon pixels")

    def setUp(self):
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
        sync = object()
        with patch.object(runtime, "Source") as source, redirect_stdout(output):
            runtime.create_source(self.profile, "mock", sync, None)
        self.assertIs(source.call_args.args[2], sync)
        self.assertNotIn(str(self.profile), output.getvalue())
        return source.call_args.args[-1], output.getvalue()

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
