"""Exercise the diagnostic recorder without screen access or a league directory."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from PIL import Image

from capture_evidence import Evidence


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, POM_CAPTURE_EVIDENCE="1")
        env.start()
        self.addCleanup(env.stop)

    def writer(self, group="currency"):
        return Evidence(self.root, group, session="abc")

    def test_failed_slot_with_nested_numpy_fields_remains_replayable(self):
        import numpy as np
        from capture_evidence import scalar
        with self.writer() as store:
            store.record("bag", (np.int64(12), np.int32(14)), lambda: bytes(68*68*3),
                         None, at="t", reason="digits", paired=np.bool_(False),
                         match=np.float32(.875), layout=np.uint8(1))
        self.assertEqual((store.failed, store.written), (0, 1))
        with Image.open(next(store.folder.glob("*.png"))) as im:
            meta = json.loads(im.info["observation"])
            self.assertEqual(meta["origin"], [12, 14])
            self.assertIs(meta["paired"], False)
            self.assertEqual(meta["icon_score"], .875)
            self.assertEqual(meta["reason"], "digits")
        with self.assertRaises(TypeError):
            json.dumps(np.zeros(3), default=scalar)

    def test_native_pixels_and_metadata_survive_rotation_and_restart(self):
        raw = os.urandom(68 * 68 * 3)
        for values in [[36, 37, 38], [39]]:
            with self.writer() as store:
                store.slots = 2
                for n in values:
                    store.record(
                        "bag",
                        (2400, 800),
                        lambda: raw,
                        n,
                        item="Scroll of Wisdom",
                        paired=True,
                        at="time",
                        match=0.93,
                    )
                store.record(
                    "bag",
                    (2400, 800),
                    lambda: self.fail("redundant read"),
                    n,
                    item="Scroll of Wisdom",
                    paired=True,
                    at="time",
                    match=0.93,
                )
            self.assertEqual(store.failed, 0)
            self.assertEqual(store.written, len(values))
        records = []
        for path in store.folder.iterdir():
            self.assertLessEqual(path.stat().st_size, 16384)
            with Image.open(path) as img:
                self.assertEqual(img.tobytes(), raw)
                row = json.loads(img.info["observation"])
                self.assertEqual(row["origin"], [2400, 800])
                self.assertEqual(row["session"], "abc")
                self.assertEqual(row["version"], "native-1")
                records.append(row["value"])
        self.assertEqual(sorted(records), [38, 39])

    def test_busy_disk_does_not_block_or_grow_the_queue(self):
        gate = threading.Event()
        with patch.object(Evidence, "_write", lambda self: gate.wait(5)):
            with redirect_stdout(io.StringIO()), self.writer("gold") as store:
                try:
                    for value in range(500):
                        store.record(
                            "wallet", (1, 2), lambda: bytes(150 * 60 * 3), value, at="t"
                        )
                    self.assertLessEqual(store.queue.qsize(), 13)
                    self.assertGreater(store.skipped, 480)
                    self.assertFalse(gate.is_set())
                finally:
                    gate.set()
            self.assertFalse(store.folder.exists())

    def test_disabled_or_unavailable_disk(self):
        with patch.dict(os.environ, POM_CAPTURE_EVIDENCE="0"), self.writer() as store:
            store.record(
                "bag", (1, 2), lambda: self.fail("copied pixels"), 2, at="time"
            )
        self.assertIsNone(store.thread)
        self.assertFalse(store.folder.exists())
        (self.root / "live").write_text("blocked")
        with redirect_stdout(io.StringIO()), self.writer() as store:
            store.record("bag", (1, 2), lambda: bytes(68 * 68 * 3), 38, at="time")
        self.assertEqual(store.failed, 1)
        self.assertEqual(store.written, 0)

    def test_bad_shapes_are_rejected_before_writing(self):
        with redirect_stdout(io.StringIO()), self.writer("gold") as store:
            store.record("wallet", (0, 0), lambda: b"wrong size", None, at="t")
            store.record("bag", (0, 0), lambda: bytes(68 * 68 * 3), 38, at="t")
        self.assertFalse(store.folder.exists())
        self.assertEqual(store.failed, 2)

    def test_gold_rejects_are_sampled_once_then_a_control(self):
        raw = os.urandom(150 * 60 * 3)
        with self.writer("gold") as store:
            for n in [None, None, 100, 100]:
                store.record(
                    "wallet",
                    (0, 0),
                    lambda: raw,
                    n,
                    reason="digits" if n is None else None,
                    at="t",
                )
            store.next_sample = 0
            store.record("wallet", (0, 0), lambda: raw, 100, at="t")
        self.assertEqual(store.failed, 0)
        details = []
        for p in sorted(store.folder.glob("*.png")):
            with Image.open(p) as im:
                details.append(json.loads(im.info["observation"])["trigger"])
        self.assertEqual(details, ["rejected", "changed", "control"])
