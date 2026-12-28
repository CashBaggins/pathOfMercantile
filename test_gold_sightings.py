"""Guarded wallet capture without a game, a screen, or a live journal."""
from contextlib import closing, nullcontext, redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import campaign_gold as gold
import capture_evidence
from exchange_digits import COMPACT_FONTS
import wallet_compact as compact
import wallet_reader


def render(text, scale, *, offset=0):
    """Use the separate exchange glyph calibration wherever the ink is identical."""
    font = COMPACT_FONTS[("bc", "f0", "fc", "5d00")[scale]]
    raw = np.zeros((60, 150, 3), np.uint8)
    end = 131 + offset
    for c in reversed(text):
        if c == "," or (scale == 3 and c == "0"):
            width, height, bits = compact.FACES[scale][c]
        else:
            width, height, _, bits = font[c]
        ink = np.unpackbits(np.frombuffer(bytes.fromhex(bits), np.uint8))[:width*height]
        bottom = (43 if c == "," else 42 if c in "34579" else 40) + int(scale == 2)
        raw[bottom-height:bottom, end-width:end][ink.reshape(height, width) > 0] = (255, 235, 111)
        end -= width + (3 if scale == 3 else 1)
    return Image.fromarray(raw)


class GoldFonts(unittest.TestCase):
    def test_independent_alphabet_and_spacing(self):
        for face in (2, 3):
            for text in ("1,070,831", "1,010,801", "1,046,640", "1,090,659", "2,345,789"):
                im = render(text, face)
                self.assertEqual(compact.read_compact(im), int(text.replace(",", "")))
                self.assertIsNone(wallet_reader.read_balance(im))  # absent coin
            for text in ("1001081", "0,001,081", "1,001,08", "1,00,1081"):
                self.assertIsNone(compact.read_compact(render(text, face)))
            self.assertIsNone(compact.read_compact(render("1,070,831", face, offset=-5)))

    def test_hidden_clipped_white_and_mixed_ink(self):
        for face in (2, 3):
            im = render("1,070,831", face)
            a = np.asarray(im)
            for y, x in list(zip(*np.where(a[:, :, 0])))[::11]:
                bad = im.copy()
                bad.putpixel((int(x), int(y)), (24, 24, 24))
                self.assertIsNone(compact.read_compact(bad))
            white = a.copy()
            white[white[:, :, 0] > 0] = 255
            self.assertIsNone(compact.read_compact(Image.fromarray(white)))
            mixed = im.copy()
            mixed.paste(render("1,070,831", 1).crop((90, 20, 138, 46)), (90, 20))
            self.assertIsNone(compact.read_compact(mixed))

    def test_native_dim_edge_must_really_exist(self):
        im = render("1,076,684", 1)
        self.assertEqual(im.getpixel((121, 37)), (255, 235, 111))
        for ink, expected in [((190, 165, 86), 1076684), ((20, 20, 20), None),
                              ((165, 165, 165), None), ((255, 255, 255), None)]:
            im.putpixel((121, 37), ink)
            self.assertEqual(compact.read_compact(im), expected)

    @unittest.skipUnless(os.getenv("PRIVATE_GOLD_CASES"), "optional private reviewed crops")
    def test_native_wallet_corpus(self):
        root = Path(os.environ["PRIVATE_GOLD_CASES"])
        for row in json.loads((root / "cases.json").read_bytes()):
            raw = (root / row["file"]).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), row["sha256"])
            with Image.open(root / row["file"]) as im:
                self.assertEqual(wallet_reader.read_balance(im.convert("RGB")), row["value"])


class Sightings(unittest.TestCase):
    def test_stable_evidence_has_no_per_tick_churn(self):
        run = gold.WalletSightings()
        rows = [run.observe("visible", str(t), 100, None, 1, t >= 2, False) for t in range(100)]
        self.assertEqual([r["n"] for r in rows[:4]], [1, 2, 3, 3])
        self.assertIs(rows[2], rows[-1])
        self.assertEqual(rows[-1]["at"], "2")
        edge = run.observe("visible", "100", 90, None, 1, False, False)
        self.assertEqual((edge["previous"], edge["first"], edge["state"]), ("99", "100", "seen"))
        for key, interrupted in ((2, False), (2, True)):
            step = run.observe("visible", "101", 90, None, key, False, interrupted)
            self.assertEqual(step["n"], 1)
            self.assertNotIn("previous", step)
        self.assertEqual(run.observe("unknown", None, None, None, 2, False, False)["last"], "101")
        self.assertIsNone(run.observe("hidden", None, None, None, 2, False, False))
        self.assertNotIn("previous", run.observe("visible", "102", 70, None, 2, False, False))

    def test_rejection_not_a_wallet_and_retry_is_bounded(self):
        run = gold.WalletSightings()
        delays = []
        for t in range(5):
            p = run.observe("unreadable", str(t), None, b"test", 1, False, False)
            delays.append(gold.wallet_delay("unreadable", p, False, .25))
            self.assertEqual(p["state"], "unreadable")
            self.assertIsNone(p["value"])
        self.assertEqual(delays, [.08, .08, .25, .25, .25])
        self.assertEqual(gold.wallet_delay("unreadable", p, True, .25), .10)
        self.assertEqual(gold.wallet_delay("unknown", None, False, .25), .25)

    def test_same_rejection_is_resampled_after_absence(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, POM_CAPTURE_EVIDENCE="1"):
            with capture_evidence.Evidence(Path(folder), "gold", "offline") as sink:
                with patch.object(sink, "_enqueue") as enqueue:
                    start = sink.tick
                    for sec in (0, .15, .3, 1.7, 31, 31.25):
                        with patch.object(capture_evidence.time, "monotonic", return_value=start+sec):
                            sink.record("wallet", (0, 0), lambda: bytes(27000), None,
                                        reason="digits", signature=b"same", at=str(sec))
                    self.assertEqual(enqueue.call_count, 2)
                    last = enqueue.call_args.args[2]
                    self.assertEqual((last["utc"], last["print"]), ("31", b"same".hex()))


@unittest.skipUnless(os.name == "nt", "stubbed Windows watch loop")
class GuardedRecorder(unittest.TestCase):
    def run_frames(self, frames, *, lock=False, stall=None, background=False):
        """Integers are simulated OCR results. Bytes use the actual pixel reader."""
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "observations.sqlite3"
        db = self.enterContext(closing(sqlite3.connect(path)))
        gold.initialize(db)
        session = gold.Session(db, 100, background=background)
        other = self.enterContext(closing(sqlite3.connect(path)))
        if lock:
            other.execute("BEGIN")
            other.execute("SELECT * FROM gold_sessions").fetchall()
        zone = gold.Context(root / "missing")
        zone.code, zone.scene, zone.level = "HideoutTest", "Test Hideout", 67
        tick = 0
        delays = []

        def wait(seconds):
            nonlocal tick
            tick += 1
            delays.append(seconds)
            if lock and tick == len(frames) - 1:
                other.rollback()

        def grab(box):
            self.assertEqual(box, (1694, 1140, 1844, 1200))
            sample = frames[tick]
            self.assertNotEqual(sample, "away")
            return SimpleNamespace(rgb=sample if isinstance(sample, bytes) else bytes([tick+1])*27000)

        def read(image):
            sample = frames[tick]
            if isinstance(sample, bytes):
                return wallet_reader.read_balance(image)
            return sample if isinstance(sample, int) else None

        def now():
            return 100 + tick * .15 + (10 if stall is not None and tick >= stall else 0)

        timer = SimpleNamespace(time=now, sleep=wait)
        dt = SimpleNamespace(now=lambda tz: datetime.fromtimestamp(timer.time(), timezone.utc))
        panel = Mock(candidate=None, selector_hint=None)
        panel.poll.return_value = (None, None)
        for stub in (
            patch.dict(os.environ, POM_DESKTOP_GAME="42"),
            patch("session.desktop_stop", return_value=None),
            patch.multiple("win32gui", FindWindow=lambda *_: 10,
                           GetForegroundWindow=lambda: 11 if frames[tick] == "away" else 10,
                           GetClientRect=lambda _: (0, 0, 2560, 1440),
                           ClientToScreen=lambda _, xy: xy, WindowFromPoint=lambda _: 10),
            patch("win32process.GetWindowThreadProcessId", return_value=(3, 42)),
            patch("win32api.OpenProcess", return_value=77),
            patch("win32event.WaitForSingleObject", side_effect=lambda *_: 0 if tick >= len(frames) else 258),
        ):
            self.enterContext(stub)
        with (
            patch("mss.mss") as screen,
            patch("ascan.league_clock"), patch("ascan_settings.read_json", return_value={}),
            patch("capture_evidence.Evidence"), patch("activity_reader.Probe", return_value=panel),
            patch("grind_reader.PlayProbe", return_value=None), patch("monitor_xp.BarSampler") as xp,
            patch("currency_status.CurrencyFeed", return_value=None),
            patch("device_capture.optional", return_value=None),
            patch("inventory_feed.Recorder", return_value=None),
            patch.object(gold, "inventory_points", return_value=nullcontext()),
            patch.object(gold, "Context", return_value=zone),
            patch.object(zone, "poll", return_value=(zone.code, zone.scene, 1)),
            patch.object(gold, "time", timer), patch.object(gold, "datetime", dt),
            patch.object(gold, "read_balance", side_effect=read),
            patch.object(gold, "has_wallet_icon", side_effect=lambda _: frames[tick] == "flash"),
            redirect_stdout(StringIO()),
        ):
            screen.return_value.__enter__.return_value.grab.side_effect = grab
            xp.return_value.poll.return_value = None
            gold.observe(db, session)
            self.assertTrue(session.finish())
        if stall is not None:
            gap = db.execute("SELECT max(stop-start) FROM gold_states WHERE focus='unobserved' "
                             "AND trace IS NULL").fetchone()[0]
            self.assertGreaterEqual(gap, 10)
        rows = [json.loads(row[0]).get("gold_v1") for row in db.execute(
            "SELECT trace FROM gold_states WHERE trace IS NOT NULL ORDER BY start")]
        events = db.execute("SELECT balance,net,visibility FROM wallet ORDER BY rowid").fetchall()
        return [row for row in rows if row], events, panel.poll.call_args_list, delays

    def test_loss_short_order_and_later_confirmation_under_reader_lock(self):
        frames = [500]*3 + [410, 410, "away", "flash", 350, "closed"] + [325]*3
        rows, events, calls, _ = self.run_frames(frames, lock=True)
        self.assertEqual(events, [(500, None, "initial"), (325, -175, "interrupted")])
        self.assertEqual([r["n"] for r in rows if r.get("value") == 410], [1, 2])
        self.assertEqual([r["state"] for r in rows if r.get("value") == 350], ["seen"])
        self.assertEqual(sum(r["state"] == "lost" for r in rows), 2)
        self.assertEqual([args.args[2] for args in calls][5:8], [True, True, False])
        self.assertEqual(next(r for r in rows if r.get("value") == 410)["first"],
                         datetime.fromtimestamp(100.45, timezone.utc).isoformat())

    def test_unchanged_balance_reopens_before_order(self):
        rows, events, _, _ = self.run_frames([500]*4 + ["closed"]*2 + [500]*4 + [490]*3)
        self.assertEqual(events, [(500, None, "initial"), (500, 0, "gap"), (490, -10, "visible")])
        confirmed = [r for r in rows if r["state"] == "confirmed"]
        self.assertEqual([r["value"] for r in confirmed], [500, 500, 490])
        self.assertNotIn("previous", confirmed[1])
        self.assertNotEqual(confirmed[0]["first"], confirmed[1]["first"])

    def test_mid_confirmation_stall_does_not_join_two_short_runs(self):
        rows, events, _, _ = self.run_frames([500]*3 + [490]*4 + ["closed"], stall=5)
        self.assertEqual(events, [(500, None, "initial")])
        short = [r for r in rows if r.get("value") == 490]
        self.assertEqual([r["n"] for r in short], [1, 2, 1, 2])
        self.assertNotIn("previous", short[2])

    def test_background_writer_preserves_guarded_transitions(self):
        frames = [500]*3 + [490]*2 + ["away", "closed"] + [470]*3 + ["closed"]
        expected = self.run_frames(frames, lock=True)
        actual = self.run_frames(frames, lock=True, background=True)
        # Same samples, losses and clock. Two reads of 490 are not a payment.
        self.assertEqual(actual[:2], expected[:2])
        self.assertEqual(actual[-1], expected[-1])
        self.assertEqual([e[0] for e in actual[1]], [500, 470])

    def test_stable_order_then_immediate_close(self):
        rows, events, _, _ = self.run_frames([900]*4 + [580]*3 + ["closed"])
        self.assertEqual(events, [(900, None, "initial"), (580, -320, "visible")])
        self.assertEqual(rows[-1]["state"], "lost")
        self.assertEqual(rows[-2]["state"], "confirmed")

    @unittest.skipUnless(os.getenv("PRIVATE_ENDPOINTS"), "private session endpoints")
    def test_native_endpoints_single_print_and_simulated_repeats(self):
        root = Path(os.environ["PRIVATE_ENDPOINTS"])
        cases = json.loads((root / "footer.json").read_bytes())
        frames, labels = [], []
        for case in cases:
            if case["expected"] is None or case["expected"] in labels:
                continue
            with Image.open(root / case["file"]) as image:
                frames.append(image.convert("RGB").tobytes())
            labels.append(case["expected"])
        seen, events, _, _ = self.run_frames(frames)
        self.assertFalse(events)
        self.assertEqual([s["value"] for s in seen], labels)
        _, events, _, _ = self.run_frames([f for f in frames for _ in range(4)], lock=True)
        self.assertEqual([x[0] for x in events], labels)
        self.assertEqual(sum(n or 0 for _, n, _ in events), labels[-1] - labels[0])

    @unittest.skipUnless(os.getenv("PRIVATE_GOLD_CASES"), "optional private incident")
    def test_native_sequence_no_merchant_or_panel_signal(self):
        root = Path(os.environ["PRIVATE_GOLD_CASES"])
        case = json.loads((root / "sequence.json").read_bytes())
        frames = []
        for name in case["sequence"]:
            with Image.open(root / name) as image:
                frames.extend([image.convert("RGB").tobytes()] * 4)
        for background in (False, True):
            _, events, _, _ = self.run_frames(frames + ["closed"], lock=True, background=background)
            self.assertEqual([r[1] for r in events], [None, *case["changes"]])
