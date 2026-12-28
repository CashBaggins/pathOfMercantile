"""Private profile fixtures only. No desktop, recorder, settings or ledger writes."""
from contextlib import closing
import json
from threading import Event
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch
import os

import execution_pending
from execution_shadow import Shadow, Supervisor
import order_notice as notice
from order_cards.archive import Store, spool_path
from order_cards.capture import Observer
from merchant_capture.live import Timings
import test_execution_shadow as cases
from test_execution_replay import t
import test_order_cards as cards
from test_order_pipeline import eventually


def one(s, when, **kw):
    return next(iter(s.tick(t(when), **kw).values()))


class Witnesses(TestCase):
    setUp = cases.PrivateSession.setUp
    worker = cases.PrivateSession.worker
    packets = cases.PrivateSession.packets

    def write_health(self, at=22, sid="g", **extra):
        path = self.live / "merchant/health.json"
        path.parent.mkdir(exist_ok=True)
        observer = dict(session=sid, persistence=dict(pending=1, oldest=t(at)), **extra)
        path.write_text(json.dumps(dict(t=1, gold=sid, exchange=observer)))
        return path

    def panel(self, at, digest="match", sid="g"):
        packet = dict(schema="order-card/1", session=sid, layout="inventory", at=t(at),
                      digest=digest, empty_counter=True, cards=[], gaps=[])
        with self.feed:
            self.feed.execute(
                "INSERT INTO events(session,at,kind,body) VALUES(?,?,'panel',?)",
                (sid, t(at), json.dumps(packet)),
            )

    def gap(self, at, reason, sid="g", *, skip=False, **extra):
        gap = dict(start=t(at), stop=t(at), reason=reason, **extra)
        with self.feed:
            self.feed.execute(
                "INSERT INTO events(seq,session,at,kind,body) VALUES(?,?,?,'gap',?)",
                (12 if skip else None, sid, t(at), json.dumps(gap)),
            )

    def test_invisible_first_commit_reopens_and_clears_only_on_exact_receipt(self):
        self.packets(0, 25)
        path = self.write_health()
        with self.worker() as s:
            view = one(s, 25, final=True)
            self.assertIsNone(view["totals"])
            self.assertIsNone(view["performance"]["actual"])
            self.assertEqual(len(view["orders"]), 4)
            self.assertIn("order receipt unconfirmed", view["issues"])
            self.assertTrue(s.health["stopped"])
            self.assertFalse(s.health["backlog"])
            self.assertFalse(s.health["retry_attempts"])
            self.assertEqual(s.health["last_sequence"], 8)
        path.write_text("[")
        with self.worker() as s:
            self.assertIsNone(one(s, 26)["totals"])
            path.unlink()
            # An unrelated panel cannot clear the witness, even after reopen.
            self.panel(22, sid="other")
            self.assertIsNone(one(s, 27)["totals"])
            self.panel(22.1)
            self.assertIsNone(one(s, 28)["totals"])
            self.panel(22)
            self.write_health()  # heartbeat still lags the receipt
            settled = one(s, 29)
            self.assertEqual(settled["status"], "reconciled", settled["issues"])
            self.assertNotIn("order_receipts", settled)
            self.assertEqual(settled["totals"]["net"], {"A": 2, "B": 2})
            self.assertFalse(s.health["unconfirmed_orders"])
        self.assertEqual(self.ledger.read_bytes(), self.original[1])

    def test_time_and_session_scope_no_heartbeat_is_not_a_global_hold(self):
        self.packets(0, 25)
        with self.worker() as s:
            baseline = one(s, 25)
            for when, at, sid in ((26, 3, "g"), (27, 24, "g"), (28, 22, "other")):
                self.write_health(at, sid)
                self.assertEqual(one(s, when)["totals"], baseline["totals"])
            # A late positive can surface even without a new wallet or feed seq.
            self.write_health()
            self.assertIsNone(one(s, 29)["totals"])
            self.assertFalse(s.health["retry_attempts"])
            one(s, 30)
            self.assertEqual(s.health["poll"]["consumers"], 0)

    def test_positive_does_not_wake_an_old_unselected_offer(self):
        with self.worker() as s:
            first = one(s, 5)
            self.assertEqual(first["status"], "awaiting_post")
            # Simulate the recorder's durable idle checkpoint.
            with s.j.db:
                s.j.db.execute("INSERT OR REPLACE INTO telemetry VALUES(?,?)", (first["attempt_id"], t(1000)))
            self.write_health(1001)
            self.assertEqual(one(s, 1002), first)
            self.assertEqual(s.health["poll"]["consumers"], 0)

    def test_lost_writer_does_not_create_a_permanently_busy_journal(self):
        self.packets(0, 25)
        path = self.write_health()
        with self.worker() as s:
            view = one(s, 25)
            path.unlink()
            one(s, 26)
            self.assertEqual(s.health["poll"]["consumers"], 0)
            self.assertTrue(s.health["unconfirmed_orders"])
            self.gap(27, "observer_start", "later")
            later = one(s, 28)
            self.assertFalse(s.health["unconfirmed_orders"])
            self.assertIn("observer_start", later["order_receipts"]["gaps"])
            self.assertEqual(len(later["orders"]), len(view["orders"]))
            self.assertEqual(later["totals"]["net"], {"A": 2, "B": 2})
            self.assertFalse(s.health["retry_attempts"])

    def test_recognition_failure_ends_wait_without_becoming_a_card(self):
        self.packets(0, 25)
        self.write_health()
        with self.worker() as s:
            first = one(s, 25)
            self.gap(22, "recognition_failed")
            view = one(s, 26)
            self.assertIn("recognition_failed", view["order_receipts"]["gaps"])
            self.assertFalse(view["order_receipts"]["unconfirmed"])
            self.assertEqual(view["totals"]["net"], {"A": 2, "B": 2})
            self.assertEqual(len(first["orders"]), len(view["orders"]))
            self.assertEqual(view["gap_reasons"]["recognition_failed"], 1)
            self.assertFalse(s.health["retry_attempts"])
            count = s.j.db.execute("SELECT count(*) FROM changes").fetchone()
            one(s, 27)
            self.assertEqual(s.health["poll"]["consumers"], 0)
            self.assertEqual(s.j.db.execute("SELECT count(*) FROM changes").fetchone(), count)

    def test_expiration_ends_wait_and_existing_gap_policy_still_blocks(self):
        self.packets(0, 25)
        self.write_health(20)
        with self.worker() as s:
            one(s, 25)
            self.gap(22, "sampling_gap", skip=True)
            view = one(s, 26)
            self.assertIn("expired", view["order_receipts"]["gaps"])
            self.assertFalse(s.health["unconfirmed_orders"])
            self.assertIsNone(view["totals"])
            self.assertIn("capture coverage expired", view["issues"])

    def test_late_checkpoint_is_not_a_reason_to_reproject_forever(self):
        self.packets(0, 25)
        with self.worker() as s:
            self.assertEqual(one(s, 25)["status"], "reconciled")
            with self.feed:
                self.feed.execute("INSERT INTO events(session,at,kind) VALUES('g',?,'gap')", (t(22),))
            self.assertIsNone(one(s, 26)["totals"])
            self.assertTrue(s.health["retry_attempts"])
            self.assertIsNone(one(s, 27)["totals"])
            self.assertEqual(s.health["poll"]["consumers"], 0)
            with self.feed:
                self.feed.execute(
                    "UPDATE events SET body=? WHERE body IS NULL",
                    (json.dumps(dict(reason="recognition_failed", start=t(22), stop=t(22))),),
                )
            self.assertEqual(one(s, 28)["status"], "reconciled")
            self.assertFalse(s.health["retry_attempts"])

    def test_crash_after_intake_and_before_projection(self):
        self.packets(0, 25)
        path = self.write_health()
        with self.worker() as s, patch.object(s, "_project", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                s.tick(t(25))
        path.unlink()
        with self.worker() as s:
            self.assertIsNone(one(s, 26)["totals"])
            self.assertFalse(s.j.db.execute("SELECT * FROM settings WHERE k='pending_intake'").fetchall())
            self.panel(22)
            self.assertEqual(one(s, 27)["status"], "reconciled")

    def test_admission_metadata_includes_sampler_and_writer_in_flight(self):
        state = dict(
            session="g", queued=1, last_sample=t(13),
            pressure=dict(oldest_queued=t(12), in_flight=dict(at=t(10))),
            persistence=dict(pending=2, oldest=t(10)),
        )
        self.assertEqual(
            execution_pending.witnesses(None, state, "g"),
            {("g", t(n), "") for n in (10, 12, 13)},
        )
        self.assertFalse(execution_pending.witnesses(None, state, "other"))
        self.assertFalse(execution_pending.witnesses(None, {"session": "g", "last_sample": t(13)}, None))

    def test_gap_needs_exact_identity_stale_heartbeat_cannot_reopen_it(self):
        self.packets(0, 25)
        memory = bytearray(notice._SLOT * 2)
        path = self.write_health()
        with self.worker() as s, patch.object(s, "channel", memory):
            notice._write(memory, 0, ["run", "g", [[1, t(22), "seen"]]])
            self.gap(22, "recognition_failed", source=dict(digest="other"))
            self.gap(22, "recognition_failed", "foreign", source=dict(digest="seen"))
            first = one(s, 25)
            self.assertEqual(first["order_receipts"]["unconfirmed"], [["g", t(22), "seen"]])
            self.assertIsNone(first["totals"])
            self.gap(22, "recognition_failed", source=dict(digest="seen"))
            later = one(s, 26)
            self.assertFalse(later["order_receipts"]["unconfirmed"])
            self.assertEqual(later["status"], "reconciled")
            one(s, 27)
            self.assertEqual(s.health["poll"]["consumers"], 0)
            self.assertFalse(s.health["unconfirmed_orders"])
            path.write_text("[]")
            self.assertEqual(one(s, 28)["totals"], later["totals"])

    def test_unobserved_order_stays_unobserved_after_shutdown_gap(self):
        self.write_health()
        with self.worker() as s:
            self.assertTrue(one(s, 25)["order_receipts"]["unconfirmed"])
            self.gap(26, "observer_stop")
            view = one(s, 27)
            self.assertFalse(s.health["retry_attempts"])
            self.assertFalse(s.health["unconfirmed_orders"])
            self.assertIn("observer_stop", view["order_receipts"]["gaps"])
            self.assertFalse(view["orders"])
            self.assertIsNone(view["totals"])

    def test_same_time_wrong_digest_and_corrupt_notice_cannot_clear(self):
        self.packets(0, 25)
        memory = bytearray(notice._SLOT * 2)
        with patch.object(notice, "channel", return_value=memory):
            q = notice.Admissions(3, self.profile, "g")
            q.put_nowait(dict(at=t(22), digest="real"))
            with self.worker() as s:
                self.assertIsNone(one(s, 25)["totals"])
                memory[12] ^= 1
                self.panel(22, "different")
                self.assertIsNone(one(s, 26)["totals"])
                self.panel(22, "real")
                self.assertEqual(one(s, 27)["status"], "reconciled")
                s.channel = None


@skipUnless(os.name == "nt", "Windows anonymous mapping")
class LivePair(TestCase):
    """Use the real observer threads, recognition, spool and shadow in a temp profile."""
    setUp = cases.PrivateSession.setUp
    packets = cases.PrivateSession.packets

    def test_stalled_first_save_before_sqlite_despite_absent_health(self):
        cards.TestCards.setUpClass()
        path = spool_path(self.profile)
        path.parent.mkdir(parents=True)
        self.packets(0, 25)
        entered, release = Event(), Event()

        class Blocked(Store):
            def save(self, *args):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError
                return super().save(*args)

        # The earlier test packets precede the new empty panel.
        with closing(Store(path)) as store, store.db:
            for row in self.feed.execute("SELECT * FROM events ORDER BY seq"):
                store.db.execute("INSERT INTO events(seq,session,at,kind,body) VALUES(?,?,?,?,?)", row)
        observer = Observer(self.profile, "g", Timings())
        with patch("order_cards.capture.Reader", return_value=cards.TestCards.r), patch(
            "order_cards.capture.Store", Blocked
        ), patch("order_cards.capture.utc", side_effect=lambda: t(1)):
            observer.worker.start()
            try:
                eventually(lambda: observer.ready)
                frame = dict(cards.sample(), at=t(22))
                observer.sampler.out.put_nowait(frame)
                self.assertTrue(entered.wait(5))
                with Shadow(self.profile, now=t(4)) as s:
                    before = one(s, 25)
                    self.assertEqual(s.health["last_sequence"], 9)
                    self.assertIsNone(s.health["decode_pending_utc"])
                    self.assertIsNone(before["totals"])
                    self.assertEqual(before["order_receipts"]["unconfirmed"], [["g", t(22), frame["digest"]]])
                    self.assertEqual(notice.committed(s.channel, waiting=True), 0)
                    release.set()
                    eventually(lambda: observer.decoded == 1)
                    self.assertEqual(notice.committed(s.channel, waiting=True), 10)
                    self.assertEqual(one(s, 26)["status"], "reconciled")
                    self.assertEqual(s.health["last_sequence"], 10)
            finally:
                release.set()
                observer.close(5)


class Notifications(TestCase):
    def setUp(self):
        self.buffer = bytearray(2 * notice._SLOT)
        with patch.object(notice, "channel", return_value=self.buffer):
            self.writer = notice.Admissions(3, "profile", "test")
        self.card = dict(cards=[{}])

    def commit(self, n, packet):
        self.writer.put_nowait(dict(at=t(n), digest=str(n)))
        self.writer.get_nowait()
        self.writer.published(n, packet)

    def test_burst_loss_and_unchanged_hint_are_bounded(self):
        wake = notice.Wake()
        self.assertEqual(wake.deadline(10, False), 15)
        self.commit(1, dict(cards=[]))
        self.assertFalse(wake.advance(self.buffer, {}))
        self.assertEqual(notice.committed(self.buffer, waiting=True), 1)
        for n in range(2, 6):
            self.commit(n, self.card)
        self.assertTrue(wake.advance(self.buffer, {}))
        self.assertEqual(wake.deadline(11, False), 15)
        self.commit(6, dict(cards=[]))
        self.assertFalse(wake.advance(self.buffer, {}))
        self.assertEqual(wake.deadline(15, False), 20)
        self.assertTrue(wake.advance(self.buffer, {"last_sequence": 5}))
        self.assertEqual(wake.deadline(20, False), 25)
        # A retrying or interrupted reader must not spin on the same hint.
        self.assertFalse(wake.advance(self.buffer, {"last_sequence": 5}))
        self.commit(7, None)
        self.assertTrue(wake.advance(self.buffer, {}))
        self.assertEqual(wake.deadline(21, True), 21.25)
        self.commit(8, self.card)
        self.assertFalse(wake.advance(self.buffer, {}))
        self.assertEqual(wake.deadline(21.25, False), 26.25)
        self.assertFalse(wake.advance(self.buffer, {"last_sequence": 8}))
        self.buffer[notice._SLOT + 9] ^= 1
        self.assertFalse(wake.advance(self.buffer, {}))
        self.assertFalse(wake.advance(None, {}))

    def test_old_ack_does_not_clear_reconnected_writer_or_create_commit(self):
        self.commit(3, self.card)
        with patch.object(notice, "channel", return_value=self.buffer):
            writer = notice.Admissions(2, "profile", "next")
        writer.published(4, self.card)  # no queue admission
        writer.put_nowait(dict(at=t(5), digest="new"))
        self.assertEqual(notice.outstanding(self.buffer), [("next", t(5), "new")])
        self.assertEqual(notice.committed(self.buffer, waiting=True), 3)
        writer.published(7, dict(cards=[]))
        self.assertFalse(notice.outstanding(self.buffer))
        wake = notice.Wake()
        wake.deadline(1, False)
        self.assertTrue(wake.advance(self.buffer, {"volatile_panel_utc": t(5)}))

    def test_orphan_warning_does_not_wake_on_unrelated_empty_panels(self):
        mem = bytearray(2 * notice._SLOT)
        with patch.object(notice, "channel", return_value=mem):
            q = notice.Admissions(3, "profile", "new")
        q.put_nowait(dict(at=t(9), digest="later"))
        q.published(5, dict(cards=[]))
        wake = notice.Wake()
        wake.deadline(1, False)
        self.assertFalse(wake.advance(mem, {"unconfirmed_orders": ["old"]}))
        self.assertTrue(wake.advance(mem, {"volatile_panel_utc": t(9)}))

    def test_hint_failure_does_not_block_the_real_queue(self):
        sample = dict(at=t(8), digest="source")
        with patch.object(notice, "_write", side_effect=OSError):
            self.writer.put_nowait(sample)
            self.assertIs(self.writer.get_nowait(), sample)
            self.writer.published(3, self.card)
        self.assertIsNone(self.writer.buffer)
        self.assertEqual(notice.committed(self.buffer, waiting=True), 0)

    @skipUnless(os.name == "nt", "Windows anonymous mapping")
    def test_process_boundary_and_abrupt_exit(self):
        with tempfile.TemporaryDirectory() as folder, closing(notice.channel(folder)) as shared:
            script = """
import order_notice as notice
import sys
q = notice.Admissions(3, sys.argv[1], 'recorder')
q.put_nowait(dict(at='first', digest='one'))
q.get_nowait()
q.published(4, dict(cards=[{}]))
q.put_nowait(dict(at='second', digest='two'))
"""
            subprocess.run([sys.executable, "-B", "-c", script, folder],
                           cwd=Path(__file__).resolve().parent, check=True, timeout=20)
            self.assertEqual(notice.committed(shared), 4)
            self.assertEqual(notice.outstanding(shared), [("recorder", "second", "two")])

    def test_real_supervisor_wait_loop_falls_back_and_coalesces(self):
        with patch("execution_shadow.threading.Thread"), patch("execution_shadow._startup"), patch(
            "execution_shadow.Shadow"
        ) as shadow, patch("execution_shadow.clock", return_value=t(8)):
            runner = Supervisor("isolated")
            reader = shadow.return_value.__enter__.return_value
            reader.health = {"at": t(8), "last_sequence": 0, "backlog": False}
            reader.channel = self.buffer
            calls = []
            now = [1.0]

            def wait(delay):
                now[0] += delay
                if len(calls) == 1 and now[0] < 1.2:
                    self.commit(1, self.card)
                if len(calls) == 2 and now[0] < 1.4:
                    self.commit(2, self.card)
                    self.buffer[notice._SLOT + 9] ^= 1

            def tick(*, final):
                calls.append((round(now[0], 2), final))
                if len(calls) >= 3:
                    runner.stop.set()

            reader.tick.side_effect = tick
            with patch("execution_shadow.time.monotonic", side_effect=lambda: now[0]), patch.object(
                runner.stop, "wait", side_effect=wait
            ):
                runner._observe(None)
            self.assertEqual(calls, [(1, False), (1.15, False), (6, False), (6, True)])
