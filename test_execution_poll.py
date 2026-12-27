"""Private journal intake and replay. All inputs are synthetic."""
from datetime import datetime
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

import execution_shadow as shadow
import execution_sources as sources
from execution_evidence import elapsed, posting_cards
from test_execution_replay import t
import test_execution_shadow as fixtures


class PollTests(TestCase):
    setUp = fixtures.PrivateSession.setUp
    worker = fixtures.PrivateSession.worker
    packets = fixtures.PrivateSession.packets

    def two_consumers(self):
        self.packets(0, 25)
        (self.plans / "restart-1.result.json").write_text(json.dumps(dict(self.plan, session="restart")))

    def test_two_conflicting_attempts_share_reads_but_never_claim_twice(self):
        self.two_consumers()
        reported = datetime.fromisoformat(t(5)).timestamp()
        (self.live / "merchant").mkdir()
        (self.live / "merchant/health.json").write_text(
            json.dumps(dict(t=reported, exchange=dict(status="observing")))
        )
        with self.worker() as s, patch.object(
            sources, "_read_telemetry", wraps=sources._read_telemetry
        ) as reads, patch.object(sources, "_ledger_rows", wraps=sources._ledger_rows) as ledger:
            intake = shadow.Shadow._inputs
            project = shadow.Shadow._project
            db = s.j.db
            receipts = []
            projections = []

            def collect(*args):
                receipts.append(db.in_transaction)
                return intake(s, *args)

            def replay(*args):
                projections.append(db.in_transaction)
                return project(s, *args)

            with patch.object(s, "_inputs", collect), patch.object(s, "_project", replay):
                views = s.tick(t(25))
            self.assertEqual(receipts, [True, True])
            self.assertEqual(projections, [False, False])
            self.assertEqual(len(views), 2)
            for view in views.values():
                self.assertIsNone(view["totals"])
                self.assertEqual(view["confidence"], "conflict")
            self.assertEqual((reads.call_count, ledger.call_count), (1, 1))
            stamped = json.loads((s.root / "health.json").read_text())
            self.assertEqual(stamped["at"], t(25))
            self.assertEqual(stamped["observer_reported"], reported)
            self.assertEqual(stamped["poll"]["recorder_reads"], 1)
            self.assertEqual(stamped["poll"]["consumers"], 2)
            self.assertGreaterEqual(stamped["poll"]["worker_cpu_ms"], 0)
            self.assertGreaterEqual(stamped["poll"]["recorder_read_ms"], 0)
            self.assertIsNone(stamped["poll"]["previous_health_write_ms"])
            self.assertTrue(all(n >= 0 for n in stamped["poll"]["ms"].values()))
            s.tick(t(26), final=True)
            self.assertGreaterEqual(s.health["poll"]["previous_health_write_ms"], 0)
            self.assertEqual((reads.call_count, ledger.call_count), (2, 2))

    def test_distinct_recorder_windows_get_independent_rows(self):
        self.two_consumers()
        with self.worker() as s:
            s.tick(t(25))
            db = s.j.db
            a, b = [r[0] for r in db.execute("SELECT attempt FROM consumer")]
            with db:
                db.execute("UPDATE telemetry SET committed=? WHERE attempt=?", (t(50), a))
                db.execute("UPDATE telemetry SET committed=? WHERE attempt=?", (t(45), b))
            with patch.object(sources, "_read_telemetry", wraps=sources._read_telemetry) as reads:
                s.tick(t(55), final=True)
                self.assertCountEqual(
                    [c.args[1:] for c in reads.call_args_list], [(t(20), t(55)), (t(15), t(55))]
                )
            self.assertEqual(dict(db.execute("SELECT * FROM telemetry")), {a: t(50), b: t(45)})

    def test_busy_recorder_is_not_cached_as_empty_coverage(self):
        self.two_consumers()
        read = sources._read_telemetry
        windows = []

        def once(*args):
            windows.append(args)
            if len(windows) == 1:
                raise sqlite3.OperationalError("database is locked")
            return read(*args)

        with self.worker() as s, patch.object(sources, "_read_telemetry", once):
            s.tick(t(25))
            self.assertEqual(s.health["poll"]["recorder_reads"], 2)
            self.assertEqual(windows[0], windows[1])
            self.assertEqual(s.health["state"], "degraded")
            self.assertEqual(len(s.health["telemetry_committed"]), 1)
            (failed,) = s.health["retry_attempts"]
            self.assertNotIn(failed, s.health["telemetry_committed"])
            s.tick(t(26))
            self.assertEqual(s.health["errors"], [])
            self.assertIn(failed, s.health["telemetry_committed"])

    def test_bad_panel_rolls_back_only_its_own_links_and_cursor(self):
        self.two_consumers()
        panel = shadow.import_panel
        failed = []

        def bad_panel(j, aids, packet):
            panel(j, aids, packet)
            if not failed:
                failed.extend(aids)
                raise ValueError("incomplete")

        with self.worker() as s, patch.object(shadow, "import_panel", bad_panel):
            s.tick(t(25))
            self.assertEqual(s.health["retry_attempts"], failed)
            cursors = dict(s.j.db.execute("SELECT attempt,cursor FROM consumer"))
            self.assertIsNone(cursors.pop(failed[0]))
            self.assertEqual(list(cursors.values()), [s.health["last_sequence"]])
            self.assertFalse(s.j._rows(failed[0])[0])
        with self.worker() as s:
            result = s.tick(t(26))
            self.assertEqual(s.health["errors"], [])
            self.assertEqual(result[failed[0]]["confidence"], "conflict")
            self.assertTrue(all(v["totals"] is None for v in result.values()))

    def test_recorder_failure_retains_other_sources_and_can_catch_up(self):
        self.two_consumers()
        failed = []

        def busy(j, aid, *args):
            point = sources.import_telemetry(j, aid, *args)
            if not failed:
                failed.append(aid)
                raise sqlite3.OperationalError("busy")
            return point

        with self.worker() as s:
            with patch.object(shadow, "import_telemetry", busy):
                s.tick(t(25))
            self.assertEqual(s.health["retry_attempts"], failed)
            self.assertEqual(len(s.health["telemetry_committed"]), 1)
            self.assertNotIn(failed[0], s.health["telemetry_committed"])
            kinds = {r["kind"] for r in s.j._rows(failed[0])[0].values()}
            self.assertIn("card", kinds)
            self.assertIn("inventory", kinds)
            self.assertNotIn("gold", kinds)
            views = s.tick(t(26))
            self.assertEqual(s.health["errors"], [])
            self.assertEqual(len(s.health["telemetry_committed"]), 2)
            self.assertTrue(all(v["totals"] is None for v in views.values()))

    def test_loss_of_intake_transaction_preserves_staged_feed_for_restart(self):
        self.two_consumers()
        calls = []

        def abort(j, aid, *args):
            calls.append(aid)
            if len(calls) == 2:
                j.db.rollback()
                raise sqlite3.OperationalError("transaction aborted")
            return sources.import_telemetry(j, aid, *args)

        with self.worker() as s, patch.object(shadow, "import_telemetry", abort):
            with self.assertRaisesRegex(sqlite3.OperationalError, "transaction lost"):
                s.tick(t(25))
            seq = s.health["last_sequence"]
            self.assertGreater(seq, 0)
            self.assertEqual(s.j.db.execute("SELECT count(*) FROM queue").fetchone()[0], seq)
            self.assertEqual(
                list(s.j.db.execute("SELECT cursor,through FROM consumer")), [(None, None)] * 2
            )
            self.assertFalse(s.cache)
        with self.worker() as s:
            views = s.tick(t(26))
            self.assertEqual(list(s.j.db.execute("SELECT cursor FROM consumer")), [(seq,)] * 2)
            self.assertEqual(len(views), 2)
            self.assertTrue(all(v["confidence"] == "conflict" for v in views.values()))


class PostingWindowTests(TestCase):
    def test_matches_inclusive_scan_in_delivery_order(self):
        cards = [dict(at=t(n), index=i) for i, n in enumerate((13, 8.999999, 9, 12, 13.000001, 9, 10))]
        cards.append(dict(at="2025-01-01T01:00:13+01:00"))
        near = posting_cards(cards)
        for stamp in (t(10), t(7), t(11.000001), t(100)):
            self.assertEqual(near(stamp), [r for r in cards if -1 <= elapsed(stamp, r["at"]) <= 3])
        self.assertEqual(posting_cards([])(t(1)), [])
