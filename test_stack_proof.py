"""Artwork and erasure tests on synthetic tiles, plus optional local replays."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import currency_tab as ct
import currency_validation as validation
import quantity_probe
import stack_guard as guard
import stack_proof as proof
from stack_proof_review import propose
from test_stack_guard import paint


class StackProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name = "Orb of Alchemy"
        cls.reader = ct.Reader()
        cls.art = np.random.default_rng(123).integers(20, 210, (68, 68, 3), dtype=np.uint8)
        cls.art[4:9, 17] = 255
        cls.controls = [("tab", cls.name, n, paint(cls.art, str(n), x=8)) for n in (1, 2, 3, 4)]
        cls.bank = propose(cls.controls)
        cls.tile = paint(cls.art, "37", x=8)

    def read(self, tile, panel="tab", name=None):
        return self.reader.read_count(tile, name or self.name, panel=panel)[0]

    def test_independent_art_and_full_print(self):
        self.assertTrue(proof.profiles())
        self.assertIsNone(self.read(self.tile))
        self.assertFalse(propose(self.controls[:1]*3))
        with patch.object(proof, "profiles", return_value=self.bank):
            self.assertEqual(self.read(self.tile), 37)
            self.assertIsNone(self.read(self.tile, panel="bag"))
            self.assertIsNone(self.read(self.tile, name="Vaal Orb"))
            for x, y in ((9, 9), (22, 11), (34, 15), (40, 40), (60, 59)):
                damaged = self.tile.copy()
                damaged[y, x] ^= 120
                with self.subTest(x=x, y=y):
                    self.assertIsNone(self.read(damaged))
            for text in ("037", "378", "46", "65", "52"):
                value = self.read(paint(self.art, text, x=8))
                self.assertIn(value, (None, int(text)) if text[0] != "0" else (None,))

    def test_glints_inside_a_verified_loop_only(self):
        with patch.object(proof, "profiles", return_value=self.bank):
            for digit in "0689":
                # Alter only the background inside the bowl. Never erase a
                # stencil pixel, an open counter, or a plausible continuation.
                tile = paint(self.art, digit+"7", x=8)
                x, y, _ = guard._print(tile)[0]
                interior = proof._glyph_interior(digit) & (proof.STENCILS[digit] < 0)
                row, col = np.argwhere(interior)[0]
                tile[y-1+row, x-1+col] = 255
                with self.subTest(digit=digit):
                    self.assertEqual(proof.glints(tile, guard._print(tile), 50),
                                     proof.glints(paint(self.art, digit+"7", x=8),
                                                  guard._print(tile), 50))
                    if digit != "0":
                        self.assertEqual(self.read(tile), int(digit+"7"))
                    else:
                        self.assertIsNone(self.read(tile))
                    tile[7, 36] = 255
                    self.assertIsNone(self.read(tile))
        for digit in "123457":
            np.testing.assert_array_equal(proof._glyph_interior(digit), proof.STENCILS[digit] >= 0)

    def test_suffix_and_excess_ink_are_vetoes(self):
        with patch.object(proof, "profiles", return_value=self.bank):
            changed = self.tile.copy()
            changed[8, 16] = 255
            self.assertIsNone(self.read(changed))
            for kind in ("flat", "copy", "tint", "random"):
                altered = self.tile.copy()
                region = altered[:28, 17:29]
                if kind == "copy":
                    region[:] = self.tile[:28, -12:]
                elif kind == "tint":
                    region[:] //= 3
                elif kind == "random":
                    region[:] = self.art[:28, 36:48][::-1]
                else:
                    region[:] = 26
                with self.subTest(kind=kind):
                    self.assertIsNone(self.read(altered))
            self.assertEqual(self.read(self.tile), 37)

    def test_shortest_control_vetoes_opaque_inner_patch(self):
        # The longer control cannot witness everything after the narrow 1.
        # The short control still disproves this specific damaged prefix.
        controls = [self.controls[0], ("tab", self.name, 338, paint(self.art, "338", x=8))]
        bank = propose(controls)
        self.assertTrue(bank)
        with patch.object(proof, "profiles", return_value=bank):
            altered = self.tile.copy()
            altered[4:26, 17:29] = self.art[4:26, 34:46]
            self.assertIsNone(self.read(altered))
            self.assertIsNone(self.read(self.tile))  # cannot authorize this recovery

    def test_inner_noise_only_vetoes_near_the_print(self):
        base = np.arange(68*68, dtype=np.uint8).reshape(68, 68)
        icon = np.repeat(base[..., None], 3, axis=2)
        self.assertFalse(proof._incoherent_patch(icon, 15))
        icon[8:20, 17:25] = np.random.default_rng(30).integers(10, 90, (12, 8, 3), np.uint8)
        self.assertTrue(proof._incoherent_patch(icon, 15))
        self.assertFalse(proof._incoherent_patch(icon, 25))

    def test_erasure_without_an_art_profile(self):
        for d in "0123456789":
            tile = paint(self.art, "5"+d, x=8)
            (_, _, _), (x, _, _) = proof.stack_guard._print(tile)
            width = proof.STENCILS[d].shape[1]
            for at in (True, False):
                altered = tile.copy()
                altered[:28, x-1:x-1+width] = tile[:28, -width:] if at else 63
                with self.subTest(d=d, texture=at):
                    self.assertIsNone(self.read(altered))

    def test_shadow_revalidates_controls_on_installed_reader(self):
        image = np.full((68, 68, 3), 45, np.uint8).tobytes()
        import base64
        doc = dict(reader="older", render=quantity_probe.RENDER, reviewed=[dict(
            rgb=base64.b64encode(image).decode(), id=sha256(image).hexdigest(),
            surface="bag", layout=1, xy=ct.BAG[0], item=None, quantity=0)])
        data = json.dumps(doc).encode()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"controls.json"
            path.write_bytes(data)
            with (patch.object(quantity_probe, "SNAPSHOT", sha256(data).hexdigest()),
                  patch.object(ct.Reader, "read_slot", return_value=(None, 0, None, None)) as read,
                  patch.object(validation, "revision", return_value="installed")):
                load = quantity_probe.References.load
                self.assertEqual(len(load(path, "installed").empty), 1)
                with self.assertRaisesRegex(ValueError, "Calibration drift"):
                    load(path, "unknown")
                read.return_value = (None, None, "unverified vacancy", None)
                with self.assertRaisesRegex(ValueError, "reviewed control"):
                    load(path, "installed")
                path.write_bytes(data+b" ")
                with self.assertRaisesRegex(ValueError, "Unverified snapshot"):
                    load(path, "installed")

    @unittest.skipUnless(os.environ.get("POM_PRINT_CASES"), "private native incident manifest")
    def test_private_replays(self):
        folder = Path(os.environ["POM_PRINT_CASES"])
        cases = json.loads((folder/"cases.json").read_bytes())
        self.assertGreaterEqual(len(cases), 2)
        for case in cases:
            _, meta, tile = validation._load(folder/case["file"], case["sha256"])
            self.assertEqual(validation._replay(self.reader, meta, tile),
                             (case["item"], case["quantity"], None))
            with patch.object(proof, "profiles", return_value={}):
                self.assertEqual(validation._replay(self.reader, meta, tile)[2], "digits")
            x, y, digit = proof.stack_guard._print(tile)[-1]
            h, w = proof.STENCILS[digit].shape
            damaged = tile.copy()
            damaged[y-1:y-1+h, x-1:x-1+w] = np.random.default_rng(9).integers(
                10, 90, (h, w, 3), dtype=np.uint8)
            self.assertIsNone(validation._replay(self.reader, meta, damaged)[1])
