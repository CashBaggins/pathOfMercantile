"""Private synthetic journals. No live recorder, system notifications or game."""
import csv
import json
from sqlite3 import OperationalError
from unittest import TestCase
from unittest.mock import patch

import desk_journal
import execution_pending as pending
import order_notice as notice
from session_review import trading_results
import test_execution_pending as fixtures
from test_execution_pending import one
from test_execution_replay import t
from test_execution_shadow import interrupted, interpret


def publish(at):
    buf = bytearray(notice._SLOT * 2)
    notice._write(buf, 0, ["run", "g", [[1, t(at), "frame"]]])
    return buf


class Admission(TestCase):
    worker = fixtures.Witnesses.worker
    packets = fixtures.Witnesses.packets
    write_health = fixtures.Witnesses.write_health
    panel = fixtures.Witnesses.panel
    gap = fixtures.Witnesses.gap

    def setUp(self):
        fixtures.Witnesses.setUp(self)
        self.plan["rates"] = {"A": 1, "B": 0.25}
        self.plan_path.write_text(json.dumps(self.plan))

    def check_hold(self, worker, view):
        self.assertEqual(view["confidence"], "pending")
        self.assertTrue(view["order_receipts"]["withheld"])
        self.assertIsNone(view["totals"])
        self.assertTrue(view["collection"]["complete"])
        self.assertEqual(len(view["collection"]["withdrawals"]), 6)
        self.assertIn(view, desk_journal.read(self.profile)[0])
        self.assertIsNone(trading_results(self.profile, "g"))
        self.assertEqual(
            worker.j.db.execute("SELECT count(*) FROM claims").fetchone()[0], 0
        )

    def test_quiet_first_pickup_witness_survives_channel_loss(self):
        self.packets(0, 8)
        with self.worker() as worker:
            first = one(worker, 8)
            self.assertFalse(first["collection"]["claims"])
            with patch.object(worker, "channel", publish(8.2)):
                seen = one(worker, 8.25)
                self.assertEqual(
                    seen["order_receipts"]["unconfirmed"], [["g", t(8.2), "frame"]]
                )
        self.packets(8, 25)
        with self.worker() as worker:
            self.check_hold(worker, one(worker, 26))
            self.panel(8.2, digest="other")
            self.check_hold(worker, one(worker, 27))
            self.panel(8.2, digest="frame")
            self.assertEqual(one(worker, 28)["status"], "reconciled")
            self.assertEqual(len(trading_results(self.profile, "g")["rows"]), 1)

    def test_capture_after_poll_clock_survives_immediate_restart(self):
        self.packets(0, 25)
        with self.worker() as worker, patch.object(worker, "channel", publish(22)):
            self.assertNotIn("order_receipts", one(worker, 21.999))
        with self.worker() as worker:
            self.check_hold(worker, one(worker, 26))
            self.panel(22, digest="frame")
            self.assertEqual(one(worker, 27)["status"], "reconciled")

    def test_admission_after_scheduling_protects_exposed_credit(self):
        self.packets(0, 25)
        with self.worker() as worker:
            self.assertEqual(one(worker, 25)["status"], "reconciled")
            with patch.object(
                pending, "witnesses", side_effect=[set(), {("g", t(22), "frame")}]
            ):
                self.check_hold(worker, one(worker, 26))
            self.assertEqual(worker.health["poll"]["consumers"], 0)
        with self.worker() as worker:
            self.check_hold(worker, one(worker, 27))
            self.panel(22, digest="frame")
            self.assertEqual(one(worker, 28)["status"], "reconciled")

    def test_projection_error_keeps_history_without_prior_credit(self):
        self.packets(0, 25)
        with self.worker() as worker:
            prior = one(worker, 25)
            self.assertEqual(prior["status"], "reconciled")
            path = self.write_health()
            with patch.object(
                worker, "_project", side_effect=OperationalError("fixture")
            ):
                view = one(worker, 26)
                self.check_hold(worker, view)
                self.assertEqual(view["orders"], prior["orders"])
                self.assertTrue(worker.health["retry_attempts"])
            path.unlink()
            self.check_hold(worker, one(worker, 27))
            self.panel(22)
            self.assertEqual(one(worker, 28)["status"], "reconciled")

    def test_interruption_after_stage_withdraws_only_exposed_earnings(self):
        self.packets(0, 25)
        with self.worker() as worker:
            one(worker, 25)
            path = worker.root / "cohort.json"
            report = json.loads(path.read_bytes())
            other = dict(report["opportunities"][0], attempt_id="independent")
            report["opportunities"].append(other)
            path.write_text(json.dumps(report))
            stage = worker._stage

            def interrupt():
                stage()
                raise KeyboardInterrupt

            with patch.object(worker, "_stage", interrupt), patch.object(
                worker, "channel", publish(22)
            ):
                with self.assertRaises(KeyboardInterrupt):
                    one(worker, 26)
            masked = json.loads(path.read_bytes())
            target, independent = masked["opportunities"]
            self.assertIsNone(target["earnings"])
            self.assertEqual(independent, other)
            self.assertEqual(masked["trading_earnings"]["marked_div"], 2.5)
        with self.worker() as worker:
            self.check_hold(worker, one(worker, 27))

    def test_retry_in_same_worker_after_interrupted_projection(self):
        self.packets(0, 25)
        with self.worker() as worker:
            one(worker, 25)
            with patch.object(worker, "_project", side_effect=KeyboardInterrupt):
                with patch.object(worker, "channel", publish(22)), self.assertRaises(KeyboardInterrupt):
                    one(worker, 26)
            self.assertIsNone(trading_results(self.profile, "g"))
            self.check_hold(worker, one(worker, 27))
            self.panel(22, digest="frame")
            self.assertEqual(one(worker, 28)["status"], "reconciled")

    def test_report_identifies_different_or_unknown_recorder(self):
        self.packets(0, 25)
        path = self.write_health()
        source = json.loads(path.read_bytes())
        with self.worker() as worker:
            path.write_text(json.dumps(dict(source, gold="new")))
            self.assertEqual(one(worker, 25)["status"], "reconciled")
            self.assertEqual(worker.health["observer_recorder"], "new")
            self.assertEqual(worker.health["observer"]["session"], "g")
            path.unlink()
            one(worker, 26)
            self.assertIsNone(worker.health.get("observer_recorder"))
            path.write_text(json.dumps(source))
            self.check_hold(worker, one(worker, 27))
            self.assertEqual(worker.health["observer_recorder"], "g")

    def test_interruption_before_render_and_conflicting_owner(self):
        self.packets(0, 25)
        with self.worker() as worker:
            one(worker, 25)
            with patch.object(worker, "render", side_effect=KeyboardInterrupt):
                self.write_health()
                with self.assertRaises(KeyboardInterrupt):
                    one(worker, 26)
            self.assertIsNone(trading_results(self.profile, "g"))
        with self.worker() as worker:
            self.check_hold(worker, one(worker, 27))
            (self.plans / "desk-2.result.json").write_text(
                json.dumps(dict(self.plan, scan_id=2))
            )
            twins = worker.tick(t(28))
            self.assertEqual(len(twins), 2)
            for view in twins.values():
                self.assertEqual(view["confidence"], "conflict")
                self.assertFalse(view["collection"]["withdrawals"])
            self.assertIsNone(trading_results(self.profile, "g"))

    def test_unrelated_visit_cannot_revoke_pickups_awaiting_wallet(self):
        self.packets(0, 25)
        path = self.live / "wealth_log.csv"
        with path.open(newline="") as file:
            rows = list(csv.DictReader(file))
        with path.open("w", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(r for r in rows if r["Timestamp"] <= t(21))
        with self.worker() as worker:
            seen = one(worker, 25)
            self.assertEqual(len(seen["collection"]["withdrawals"]), 6)
            self.gap(997, "observer_start", "other")
            self.panel(998, sid="other")
            one(worker, 999)
            self.write_health(1000, "other")
            later = one(worker, 1001)
            self.assertEqual(later["status"], "awaiting_wallet")
            self.assertEqual(seen["collection"], later["collection"])
            self.assertNotIn("order_receipts", later)
            self.write_health(1002)
            current = one(worker, 1003)
            self.assertEqual(current["collection"], seen["collection"])
            self.assertEqual(current["status"], "awaiting_wallet")
            self.assertTrue(current["order_receipts"]["unconfirmed"])
            self.assertIsNone(trading_results(self.profile, "g"))

    def test_decode_placeholder_from_another_recorder_does_not_block(self):
        self.packets(0, 25)
        with self.feed:
            self.feed.execute(
                "INSERT INTO events(session,at,kind,body) VALUES(?,?,'panel',NULL)",
                ("other", t(22)),
            )
        with self.worker() as worker:
            self.assertEqual(one(worker, 25)["status"], "reconciled")
            self.assertEqual(len(trading_results(self.profile, "g")["rows"]), 1)

    def test_real_continuation_links_previous_candidate(self):
        report = interrupted()
        cache = 0, {}, report["evidence"]
        first = interpret(report, t(7))
        linked = pending.linked_sessions(first, report["forecast"], cache)
        self.assertEqual(linked, {"g"})
        candidate = ("returned", t(7), "stamp")
        self.assertFalse(pending.check({candidate}, {}, first, t(7), linked, cache))
        self.assertEqual(first["order_receipts"]["candidates"], [list(candidate)])
        continued = interpret(report, t(25))
        linked = pending.linked_sessions(continued, report["forecast"], cache)
        self.assertEqual(linked, {"g", "returned"})
        self.assertTrue(pending.check(set(), first, continued, t(25), linked, cache))
        self.assertEqual(continued["order_receipts"]["unconfirmed"], [list(candidate)])
