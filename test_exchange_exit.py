"""Exchange shutdown through the real isolated companion using synthetic panels."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
from threading import Event, Timer
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

import execution_pending
from execution_shadow import Shadow
from merchant_capture import bridge, runtime
from merchant_capture.producer import ownership
from order_cards.archive import Store, capture_folder, read_events, spool_path
import test_order_cards as fixtures
from test_order_cards import render, sample
from test_order_pipeline import eventually


class CompanionExit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.TestCards.setUpClass()
        cls.reader = fixtures.TestCards.r

    def setUp(self):
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.profile / "live" / "merchant"
        self.folder.mkdir(parents=True)
        shapes = dict(
            close=(22, 23),
            merchant=(26, 116),
            earnings=(20, 197),
            page=(37, 71),
            ex=(23, 34),
            empty=(38, 38),
        )
        rng = np.random.default_rng(8)
        np.savez(
            self.folder / "refs.npz",
            **{
                k: rng.integers(0, 255, shape, dtype=np.uint8)
                for k, shape in shapes.items()
            },
        )
        capture_folder(self.profile).mkdir()
        (capture_folder(self.profile) / "controls.npz").touch()
        self.path = spool_path(self.profile)
        self.frames = [
            sample((19, 221, render("listed", ("4", "10")))),
            sample((19, 221, render("completed", ("24", "0"))), sec=1),
            sample(sec=2),
        ]
        self.consumer = Mock(status="test", last_error=None)
        self.enterContext(patch.object(runtime, "ocr_binary", return_value=None))
        self.enterContext(patch("merchant_capture.live.LocalOCR"))
        self.enterContext(patch.object(runtime, "attach", return_value=self.consumer))
        self.enterContext(patch("order_cards.capture.Reader", return_value=self.reader))
        self.release = Event()

    def play(self, *, checkpoint=True, short=False, disconnected=False):
        entered = Event()
        release = self.release

        class Delayed(Store):
            def publish(self, *args):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError
                return super().publish(*args)

        def tick(owner, msg):
            obs = self.obs = owner.exchange
            self.addCleanup(obs.decoder.join, 6)
            self.addCleanup(obs.worker.join, 6)
            self.addCleanup(release.set)
            eventually(lambda: obs.ready)
            # At most one raw checkpoint. Remaining panels retain decoded facts only.
            obs.pending.images = self.frames[0]["pixels"].nbytes if checkpoint else 0
            for frame in self.frames:
                obs.accepted += 1
                obs.last_sample = frame["at"]
                obs.sampler.out.put(frame, timeout=2)
            self.assertTrue(entered.wait(2))
            eventually(lambda: obs.recognized == 3 or obs.fault)
            if short:
                Timer(0.9, release.set).start()
            self.stop = time.monotonic()

        self.enterContext(patch("order_cards.capture.Store", Delayed))
        messages = ["{}"]
        if not disconnected:
            messages.append('{"stop":true,"final":true}')
        return runtime.serve(self.profile, "test", messages, Mock(tick=tick))

    def report(self):
        info = json.loads((self.folder / "health.json").read_text())
        self.assertEqual(info["state"], "closed")
        return info["exchange"]

    def check_tail(self):
        events = read_events(self.path)
        self.assertEqual(
            [e["at"] for e in events if e["kind"] == "panel"],
            [f["at"] for f in self.frames],
        )
        self.assertEqual(events[-1]["packet"]["reason"], "observer_stop")
        self.assertEqual(self.obs.pending.omitted, 2)
        with closing(Store(self.path)) as store:
            self.assertEqual(store.recover(self.reader), (0, 0))

    def test_normal_stop_drains_short_stall_and_body_only_tail(self):
        self.assertTrue(self.play(short=True))
        self.check_tail()
        report = self.report()
        self.assertTrue(report["finished"])
        self.assertFalse(report["pressure"]["worker_alive"])
        self.assertEqual(report["persistence"]["volatile"], 0)
        self.assertEqual(
            execution_pending.witnesses(self.obs.sampler.out.buffer, report, "test"),
            set(),
        )
        self.assertTrue(self.consumer.close.call_args.kwargs["producer_closed"])
        self.assertLess(
            self.consumer.close.call_args.kwargs["timeout"], runtime.DRAIN_SECONDS - 0.5
        )

    def test_timeout_keeps_one_owner_and_pending_receipt_until_real_commit(self):
        with patch.object(runtime, "DRAIN_SECONDS", 0.2), self.assertLogs(runtime.LOG):
            self.assertFalse(self.play())
        self.assertLess(time.monotonic() - self.stop, 1.5)
        report = self.report()
        self.assertEqual(report["status"], "unfinished")
        self.assertFalse(report["finished"])
        self.assertEqual(report["persistence"]["checkpoint"], 2)
        self.assertEqual(report["persistence"]["volatile"], 2)
        self.assertEqual(self.consumer.close.call_args.kwargs["timeout"], 0)
        with self.assertRaises(TimeoutError), ownership(self.folder, timeout=0):
            self.fail("Concurrent writer admitted")
        with Shadow(self.profile, stream=self.path) as shadow:
            info = {}
            shadow._stage(info)
            self.assertEqual(info["last_sequence"], 1)
            self.assertTrue(info["decode_pending_utc"])
            self.assertTrue(shadow.admissions)
            self.release.set()
            self.obs.worker.join(3)
            self.assertFalse(self.obs.worker.is_alive())
            with ownership(self.folder, timeout=0):
                self.check_tail()
            for _ in range(2):
                shadow._stage(info)
                self.assertIsNone(info["decode_pending_utc"])
                self.assertEqual(info["last_sequence"], 5)
                self.assertEqual(
                    shadow.j.db.execute("SELECT count(*) FROM queue").fetchone()[0], 5
                )

    def test_no_checkpoint_cannot_claim_recovery(self):
        with patch.object(runtime, "DRAIN_SECONDS", 0.2), self.assertLogs(runtime.LOG):
            self.assertFalse(self.play(checkpoint=False))
        report = self.report()
        self.assertIsNone(report["persistence"]["checkpoint"])
        self.assertEqual(report["persistence"]["volatile"], 3)
        self.assertTrue(execution_pending.witnesses(None, report, "test"))
        self.assertEqual(len(read_events(self.path)), 1)

    def test_failed_publication_recovers_only_real_checkpoint_once(self):
        self.release.set()
        with patch.object(Store, "publish", side_effect=OSError), self.assertLogs():
            self.assertFalse(self.play())
        self.assertEqual(self.report()["status"], "failed")
        with closing(Store(self.path)) as store:
            self.assertEqual(store.recover(self.reader), (1, 0))
            self.assertEqual(store.recover(self.reader), (0, 0))
        self.assertEqual([e["kind"] for e in read_events(self.path)], ["gap", "panel"])

    def test_disconnect_and_failed_earnings_preserve_order_drain(self):
        self.consumer.close.side_effect = OSError
        with self.assertLogs(runtime.LOG):
            self.assertTrue(self.play(short=True, disconnected=True))
        self.assertFalse(self.consumer.close.call_args.kwargs["producer_closed"])
        info = json.loads((self.folder / "health.json").read_text())
        self.assertEqual(info["state"], "paused")
        self.assertTrue(info["exchange"]["finished"])
        self.check_tail()

    def test_failed_merchant_close_does_not_skip_exchange_drain(self):
        original = runtime.Session.close

        def fail(owner, **kwargs):
            original(owner, **kwargs)
            raise OSError("merchant close")

        with patch.object(runtime.Session, "close", fail), self.assertRaises(OSError):
            self.play(short=True)
        self.check_tail()
        self.assertTrue(self.obs.done)
        self.consumer.close.assert_not_called()

    def test_blocked_final_health_cannot_delay_evidence_or_publish_late(self):
        blocked, resume, finished = Event(), Event(), Event()
        publish = runtime._publish

        def stalled(path, info, cancelled=None):
            if info["state"] == "open":
                return publish(path, info, cancelled)
            blocked.set()
            resume.wait(4)
            try:
                return publish(path, info, cancelled)
            finally:
                finished.set()

        with patch.object(runtime, "_publish", stalled), self.assertLogs(runtime.LOG):
            try:
                self.assertTrue(self.play(short=True))
                self.assertTrue(blocked.is_set())
                self.assertFalse(finished.is_set())
                self.check_tail()
            finally:
                resume.set()
            self.assertTrue(finished.wait(2))
        self.assertEqual(
            json.loads((self.folder / "health.json").read_text())["state"], "open"
        )

    def test_bridge_reports_only_exchange_failure_without_forcing_exit(self):
        parent = bridge.Bridge(self.profile, "test")
        parent.game_ended = True
        child = parent.child = Mock()
        child.wait.return_value = bridge.EXCHANGE_UNFINISHED
        with patch("builtins.print") as output:
            parent.close()
        self.assertIn("Exchange", output.call_args.args[0])
        self.assertFalse(parent.warned)
        self.assertEqual(parent.pending.get_nowait(), {"stop": True, "final": True})
        child.wait.assert_called_once_with(timeout=bridge.CHILD_WAIT)
        child.kill.assert_not_called()
        child.terminate.assert_not_called()
