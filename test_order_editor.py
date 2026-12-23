"""Offline editor checks. No desktop, network, opportunity search or trade sink."""
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import zipfile

import cv2 as cv
import numpy as np

from execution_options import editor_check
from order_cards import editor
from order_cards.editor_feed import Feed, check_args, latest, path_for
from order_cards.capture import Observer
from merchant_capture.live import Timings

TERMS = dict(give="Input", take="Output", offered=12, requested=3, fee=25)


def view(terms, price):
    fields = {k: dict(value=v, reason=None, confidence=0.95) for k, v in terms.items()}
    fields["market"] = dict(value=price, reason=None, confidence=0.93)
    ratio = None
    if price:
        a, b = price.split(":")
        ratio = str(Fraction(a) / Fraction(b))
    return dict(
        visible=True,
        highlighted=True,
        fields=fields,
        state="populated",
        observed=terms,
        displayed_rate=ratio,
    )


class FeedTests(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.profile = Path(td.name)
        self.start = datetime.now(timezone.utc)
        self.clock = patch("order_cards.editor_feed.now", return_value=self.start)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.feed = Feed(self.profile, "s")
        self.feed.path.parent.mkdir(parents=True)
        self.feed.reader = Mock()
        self.im = np.zeros((764, 758, 3), np.uint8)

    def step(
        self,
        t,
        price="1:4",
        terms=TERMS,
        layout="inventory",
        gap=None,
        state="populated",
        delay=0,
    ):
        at = self.start + timedelta(seconds=t)
        self.now.return_value = at + timedelta(seconds=delay)
        self.feed.reader.decode.return_value = dict(view(terms, price), state=state)
        self.feed.consume(
            dict(
                at=at.isoformat(),
                pixels=self.im,
                layout=layout,
                digest=sha256(self.im).hexdigest(),
                xywh=[578 if layout == "centered" else 244, 156, 758, 764],
                gap=gap,
            )
        )
        return check_args(self.profile, "s")

    def test_actual_comparison_and_quote_direction(self):
        self.assertIsNone(self.step(0))
        self.assertIsNone(self.step(0.25))
        args = self.step(0.5)
        self.assertEqual(
            editor_check(dict(TERMS, requested=1), **args),
            dict(changed=["requested"], above_display=False),
        )
        self.assertIsNone(self.step(1, price="1:5")["displayed_rate"])
        self.assertTrue(
            editor_check(TERMS, **self.step(1.5, price="1:5"))["above_display"]
        )
        self.assertIsNone(self.step(2, price=None)["displayed_rate"])
        self.assertIsNone(self.step(2.5, terms=dict(TERMS, offered=9)))
        self.assertIsNone(self.step(3, terms=dict(TERMS, offered=9, fee=55)))

    def test_coverage_session_and_stale(self):
        self.step(0)
        self.assertIsNotNone(self.step(0.5))
        self.assertIsNone(latest(self.profile, "other"))
        self.assertIsNone(check_args(self.profile, "s", when=self.start))
        self.assertIsNone(
            check_args(self.profile, "s", when=self.start + timedelta(seconds=1.4))
        )
        self.assertIsNone(self.step(1, gap={"reason": "missed"}))
        self.assertIsNone(self.step(1.5, layout="centered"))
        self.assertIsNone(self.step(2.5, layout="centered"))
        self.assertIsNone(self.step(3, layout="centered", delay=1))
        self.assertEqual(latest(self.profile, "s"), None)

    def test_inflight_return_older_than_hide_cannot_reauthorize(self):
        self.step(0)
        self.assertIsNotNone(self.step(0.5))
        self.now.return_value = self.start + timedelta(seconds=0.9)
        self.feed.invalidate("away")
        self.feed.flush()
        self.assertIsNone(self.step(0.75, delay=0.2))
        self.assertEqual(latest(self.profile, "s")["state"], "away")
        self.assertIsNone(self.step(1))
        self.assertIsNotNone(self.step(1.5))
        self.assertIsNone(self.step(2, state="obstructed"))
        self.assertIsNone(self.step(2.5))
        self.assertIsNone(self.step(3, state="inactive"))
        self.assertIsNone(self.step(3.5, state="empty"))

    def test_reader_failure_recovers_and_bad_file_fails_closed(self):
        self.step(0)
        self.step(0.5)
        self.feed.reader.decode.side_effect = ValueError("private text")
        self.assertIsNone(self.step(1))
        self.assertEqual(self.feed.health()["fault"], "ValueError")
        self.assertNotIn("private text", self.feed.path.read_text())
        self.feed.reader.decode.side_effect = None
        self.assertIsNone(self.step(1.5))
        self.assertIsNotNone(self.step(2))
        path = path_for(self.profile)
        row = json.loads(path.read_bytes())
        row["observed"]["fee"] = None
        path.write_text(json.dumps(row))
        self.assertIsNone(check_args(self.profile, "s"))
        path.write_text("{")
        self.assertIsNone(latest(self.profile, "s"))

    def test_controls_and_output_failure_are_optional(self):
        self.feed.open()
        self.assertEqual(self.feed.health()["state"], "unavailable")
        self.assertIsNone(check_args(self.profile, "s"))
        obs = Observer(self.profile, "s", Timings())
        obs.editor = Mock()
        obs.editor.consume.side_effect = RuntimeError()
        with self.assertLogs("order_cards.capture"):
            obs._editor("consume", {})
        self.assertIsNone(obs.fault)
        self.assertEqual(obs.health()["editor"]["fault"], "RuntimeError")


class Pixels(unittest.TestCase):
    def test_centered_title_alignment_and_conflict(self):
        import activity_reader as activity
        import execution_capture as capture
        from order_cards.reader import validate_crop

        x, y, w, h = activity.TITLES["exchange"]
        title = cv.resize(
            activity.signatures()["exchange"], (w, h), interpolation=cv.INTER_NEAREST
        )
        for dx in (333, 334):
            frame = np.zeros((1080, 1920, 3), np.uint8)

            def place(offset):
                frame[y : y + h, x + offset : x + offset + w] = title[:, :, None]

            def heading():
                return activity.heading(frame[48:288, 240:1104, 0])

            place(dx)
            self.assertEqual(heading(), "exchange")
            sample = capture.crops(frame)
            self.assertEqual(sample["xywh"][0], 244 + dx)
            validate_crop(sample)
            native = cv.resize(
                frame[111:921, 240:1344], (1472, 1080), interpolation=cv.INTER_CUBIC
            )
            sample = capture.crops(native, region=True)
            self.assertEqual(sample["xywh"][0], round((244 + dx) * 4 / 3))
            validate_crop(sample)
            sample["xywh"][0] += 6
            with self.assertRaises(ValueError):
                validate_crop(sample)
            place(0)
            self.assertIsNone(heading())
            self.assertIsNone(capture.crops(frame))

    def test_layout_and_syntax(self):
        for width in (1010, 1011):
            self.assertEqual(
                editor.reference(np.zeros((1019, width, 3), np.uint8)).shape,
                (188, 758, 3),
            )
        with self.assertRaises(ValueError):
            editor.reference(np.zeros((240, 450, 3), np.uint8))
        for text in ("1:20.50", "7.50:1", "1:1"):
            self.assertTrue(editor.valid_number("market", text))
        for text in ("0:12", "1:30:1", "1.4:5", "13.", "101", "1:."):
            self.assertFalse(editor.valid_number("market", text))
        self.assertTrue(editor.valid_number("fee", "123,456"))
        for text in ("0", "03", "1,20", "1234", "-25"):
            self.assertFalse(editor.valid_number("fee", text))

    def test_occluded_or_active_amount(self):
        strip = np.full((24, 70, 3), 25, np.uint8)
        strip[5:18, 3:10] = 240
        self.assertIsNone(editor.parts(strip, "requested")[1])
        for color in [(255, 255, 255), (179, 42, 141), (0, 0, 220)]:
            other = strip.copy()
            other[:, 20:24] = color
            self.assertTrue(editor.parts(other, "requested")[1])
        strip[:, 18:] = 0
        self.assertEqual(editor.parts(strip, "requested")[1], "unverified_end")

    def test_partial_digit_alphabet_rejected(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "bad.npz"
            np.savez(
                path,
                version=editor.SCHEMA,
                names=["A"],
                button=[1],
                coin=[1],
                head0=[1],
                head1=[1],
                head2=[1],
                icons=[[1]],
                words=[[1]],
                qty_chars=list("012345678"),
            )
            with self.assertRaisesRegex(ValueError, "alphabet"):
                editor.Reader(path)

    @unittest.skipUnless(
        os.getenv("ORDER_EDITOR_REPLAY_DIR"), "Private editor review optional"
    )
    def test_private_reviewed_headers(self):
        folder = Path(os.environ["ORDER_EDITOR_REPLAY_DIR"])
        reader = editor.Reader(folder / "editor.npz")
        labels = json.loads((folder / "review.json").read_text())
        seen = 0
        with zipfile.ZipFile(folder / "headers.zip") as z:
            for key, truth in labels.items():
                pixels = cv.imdecode(
                    np.frombuffer(z.read(key + ".png"), np.uint8), cv.IMREAD_COLOR
                )
                q = reader.decode(pixels)
                for field, want in truth.items():
                    got = q["fields"][field]["value"]
                    if got is not None and want not in ("-", "empty"):
                        self.assertEqual(str(got), want, (key, field))
                        seen += 1
                if truth.get("take") == "empty":
                    self.assertEqual(q["state"], "empty")
        self.assertGreater(seen, len(labels) * 4)

    @unittest.skipUnless(
        os.getenv("ORDER_EDITOR_REPLAY_DIR"), "Private comparisons optional"
    )
    def test_enabled_terms_and_quote_direction(self):
        folder = Path(os.environ["ORDER_EDITOR_REPLAY_DIR"])
        reader = editor.Reader(folder / "editor.npz")
        labels = json.loads((folder / "group-review.json").read_text())
        self.assertTrue(labels)
        with zipfile.ZipFile(folder / "headers.zip") as z:
            for key, truth in labels.items():
                pixels = cv.imdecode(
                    np.frombuffer(z.read(key + ".png"), np.uint8), cv.IMREAD_COLOR
                )
                q = reader.decode(pixels)
                self.assertEqual(q["state"], "populated", key)
                self.assertEqual(
                    {k: str(v) for k, v in q["observed"].items()},
                    {k: truth[k] for k in editor.FIELDS},
                    key,
                )
                take, give = map(Fraction, truth["market"].split(":"))
                self.assertEqual(Fraction(q["displayed_rate"]), take / give)
