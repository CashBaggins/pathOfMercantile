"""Private fixture adapter test plus synthetic regressions. Never starts ascan."""
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from partial_consumer import Consumer
from partial_evaluation import Control, whole_check
from partial_journal import FILE, Journal, digest, encode, parse, verify
from partial_replay import grid
from partial_report import check, report

E, B = "Exalted Orb", "Glassblower's Bauble"
PLAN = dict(
    schema="partial-wallet-plan/v1",
    league="example",
    revision="demo",
    owners={E: "currency", B: "currency"},
    seed={},
    coverage={},
    layouts=[["currency", 1]],
)


def message(i, ex=5, bag=0, held=True, clutter=None, **kw):
    p = dict(
        schema="paired-cells/v1",
        league="example",
        revision="demo",
        panel="currency",
        layout=1,
        session="session",
        character="a",
        scanner="test",
        calibration="ref",
        guarded=True,
        seq=i,
        utc_ms=10000 + 110 * i,
        mono_ms=110 * i,
    )
    p.update(kw)
    capture = f"{p['scanner']}/{i}"
    cells = []
    for slot in grid("currency", 1).slots:
        row = dict(capture=capture, key=slot.key)
        if slot.fixed == E and ex:
            row.update(kind="stack", item=E, count=ex)
        elif slot.fixed == B:
            row.update(
                dict(kind="quantity", item=B, reason="digits")
                if held
                else dict(kind="stack", item=B, count=2)
            )
        elif slot.bag and bag:
            row.update(kind="stack", item=E, count=bag)
            bag = 0
        elif slot.bag and clutter:
            row.update(clutter)
            clutter = None
        else:
            row.update(kind="empty", count=0)
        cells.append(row)
    return encode(dict(p, cells=cells))


def ctrl(i, status="sampling", totals=None, **kw):
    return Control(
        "test/" + str(i), status, totals or {}, 10000 + i * 110 if status == "full" else None, **kw
    )


class Pilot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def journal(self, plan=PLAN, mode="simulated"):
        j = Journal(self.root, plan, mode)
        self.addCleanup(j.close)
        return j

    def test_lead_clutter_and_independent_accuracy(self):
        j = self.journal()
        for i in range(1, 7):
            r = j.append(
                message(
                    i, held=i <= 3, ex=5 if i <= 3 else 6, clutter=dict(kind="excluded", evidence="proof")
                ),
                ctrl(i, "failed") if i == 3 else ctrl(i, "full", {E: 6, B: 2}) if i == 6 else ctrl(i),
            )
            self.assertFalse(r.bookable or r.spendable)
        j.close()
        a = report(self.root)
        self.assertIsNone(a["accuracy"]["accuracy"])
        self.assertEqual(a["report"]["counts"]["subsequent_different"], 1)
        self.assertEqual(a["report"]["counts"]["recovered"], 1)
        self.assertEqual(a["report"]["mean_lead_ms"], 330)
        self.assertEqual(a["report"]["clutter"]["1-5"]["recovered"], 1)
        ref = digest(parse(message(3, clutter=dict(kind="excluded", evidence="proof"))))
        lab = dict(
            schema="wallet-independent-label/v1",
            reviewer="fixture",
            source="fixture",
            poll_digest=ref,
            item=E,
            quantity=5,
            independent=True,
        )
        self.assertEqual(report(self.root, [lab])["accuracy"]["accuracy"], 1)
        self.assertEqual(report(self.root, [dict(lab, quantity=3)])["accuracy"]["incorrect"], 1)
        self.assertEqual(
            report(self.root, [dict(lab, poll_digest="wrong")])["accuracy"]["unmatched_labels"], 1
        )
        for labels in ([lab, lab], [dict(lab, independent=False)]):
            with self.assertRaises(ValueError):
                report(self.root, labels)

    def test_actual_balance_sync_and_guard_adapter(self):
        from currency_tab import BalanceSync, Reading

        (self.root / "league.json").write_text('{"league":"Fixture","start_utc":"2025-01-01T00:00:00Z"}')
        (self.root / "my_currency.json").write_text(json.dumps({E: 5, B: 2}))
        sync = BalanceSync(self.root)
        held = Reading({E: 5, B: 0}, {E: 0, B: 0}, ("Tab (Glassblower's Bauble)",))
        good = Reading({E: 5, B: 2}, {E: 0, B: 0}, ())
        incomplete = Reading({E: 0, B: 0}, {E: 0}, ())
        j = self.journal()
        statuses = []
        t = int(time.time() * 1000)
        for i, reading in enumerate([held] * 3 + [good] * 4 + [incomplete] * 3, 1):
            before = sync.last_read
            sync.observe(reading)
            c = whole_check(f"test/{i}", reading, sync, before)
            statuses.append(c.status)
            j.append(message(i, held=reading is held, utc_ms=t + i), c)
        self.assertEqual(statuses[2:7], ["failed", "sampling", "sampling", "full", "sampling"])
        self.assertTrue(c.veto)
        self.assertEqual(j.study.metrics.counts["recovered"], 1)
        self.assertEqual(j.study.metrics.counts["full"], 1)

    def test_unknown_reference_never_scores_and_manual_edit_invalidates(self):
        j = self.journal()
        for i in range(1, 4):
            j.append(message(i))
        self.assertFalse(j.study.metrics.counts["recovered"])
        j.append(message(4), ctrl(4, "manual"))
        for i in range(5, 8):
            self.assertEqual(j.append(message(i, ex=100)).kind, "gap")
        self.assertEqual(j.study.shadow.confirmed[E].total, 5)
        j.close()
        self.assertTrue(verify(self.root)["invalidated"])
        j = self.journal(dict(PLAN, revision="edit", coverage={"manual": [E]}))
        for i in range(8, 11):
            r = j.append(message(i, revision="edit", ex=100))
        self.assertIn("manual", r.items[E].reasons)
        self.assertEqual(r.items[E].retained.total, 5)
        self.assertEqual(r.items[E].retained.at_ms, 10330)

    def test_replan_in_same_worker_and_retired_revision(self):
        sink = Consumer(self.root, encode(PLAN), mode="simulated")
        self.addCleanup(sink.close)
        for i in range(1, 4):
            self.assertTrue(sink.offer(message(i), ctrl(i)))
        plan = dict(PLAN, revision="next", coverage={"manual": [E]})
        for i in range(4, 7):
            self.assertTrue(
                sink.offer(
                    message(i, revision="next"),
                    ctrl(i, "failed" if i == 6 else "sampling"),
                    revised_plan=encode(plan) if i == 4 else None,
                )
            )
        self.assertTrue(sink.close())
        self.assertEqual(sink.health()["revision"], "next")
        checked = verify(self.root)
        self.assertEqual(checked["revision_retained"], 3)
        self.assertEqual(checked["report"]["items"][E]["carried"], 1)
        with self.assertRaises(ValueError):
            self.journal()

    def test_zero_receipt_then_reload_does_not_lock_out_a_new_positive(self):
        plan = dict(PLAN, observation_policy="paired-evidence/v2")
        j = self.journal(plan)
        for i in range(1, 7):
            r = j.append(message(i, ex=5 if i <= 3 else 0),
                         ctrl(i, "failed" if i == 6 else "sampling"))
        self.assertEqual(r.items[E].retained.total, 0)
        self.assertEqual(r.items[B].status, "stale")
        self.assertEqual(j.study.metrics.counts["recovered"], 1)
        self.assertFalse(r.spendable or r.bookable)
        j.close()
        j = self.journal(dict(plan, revision="next"))
        for i in range(7, 10):
            r = j.append(message(i, revision="next", ex=99), ctrl(i))
        self.assertEqual(r.items[E].retained.total, 99)
        self.assertEqual(r.items[E].status, "first_seen")
        j.close()
        self.assertEqual(verify(self.root, all_revisions=True)["revision_retained"], 3)

    def test_empty_only_without_an_opening_does_not_inflate_recovery(self):
        j = self.journal(dict(PLAN, observation_policy="paired-evidence/v2"))
        for i in range(1, 4):
            r = j.append(message(i, ex=0), ctrl(i, "failed" if i == 3 else "sampling"))
        self.assertEqual(r.items[E].retained.total, 0)
        self.assertEqual(j.study.metrics.counts["vacancy_confirmations"], 1)
        self.assertEqual(j.study.metrics.counts["recovered"], 0)

    def test_duplicate_control_cannot_inflate_recovery_or_time(self):
        j = self.journal()
        for i in range(1, 4):
            j.append(message(i), ctrl(i, "failed" if i == 3 else "sampling"))
        j.append(message(3), ctrl(3, "failed"))
        j.close()
        stats = verify(self.root)["report"]
        self.assertEqual(stats["counts"]["failed"], 1)
        self.assertEqual(stats["counts"]["censored"], 1)
        self.assertEqual(stats["counts"]["rejected_polls"], 1)
        self.assertIsNone(stats["mean_lead_ms"])

    def test_manual_revision_drift_wrong_clock_and_untrusted_inputs(self):
        j = self.journal()
        for corrupt in (b"{}", b"[]", b"{", message(1) + message(2), b"x" * 200000):
            self.assertIsNone(j.append(corrupt))
        self.assertIsNone(j.append(message(1), ctrl(2, "failed")))
        self.assertIsNone(j.append(message(1), Control("test/1", "full", {E: 99}, 100000)))
        self.assertEqual(j.append(message(1, revision="changed")).kind, "gap")
        self.assertTrue(j.study.invalidated)
        j.close()
        self.assertEqual(verify(self.root)["report"]["counts"]["invalid_records"], 7)
        with self.assertRaises(ValueError):
            self.journal(mode="automatic")
        with self.assertRaises(ValueError):
            self.journal(dict(PLAN, coverage={"manual": [E]}))

    def test_splits_interruptions_duplicate_and_character_censor(self):
        j = self.journal()
        for i in range(1, 4):
            j.append(message(i, bag=3), ctrl(i, "failed" if i == 3 else "sampling"))
        for i in range(4, 7):
            r = j.append(message(i, ex=8), ctrl(i))
        self.assertEqual(r.items[E].status, "redistributed")
        self.assertEqual(j.append(message(6), ctrl(6)).kind, "gap")
        for i in range(7, 10):
            r = j.append(message(i, ex=8, character="b"), ctrl(i))
        self.assertEqual(r.items[E].status, "rebase")
        self.assertEqual(j.study.metrics.counts["censored"], 1)
        j.append(message(10, ex=8), ctrl(10))
        self.assertEqual(j.append(message(11), ctrl(11), lost=1).kind, "held")
        j.close()
        self.assertEqual(verify(self.root)["report"]["counts"]["transport_drops"], 1)

    def test_crash_rollback_restart_replay_and_retention(self):
        j = self.journal()
        for i in (1, 2):
            j.append(message(i), ctrl(i))
        j.db.execute("DELETE FROM event")
        j.close()  # implicit transaction rollback
        j = self.journal()
        self.assertEqual(j.append(message(3), ctrl(3)).kind, "held")
        for i in range(4, 38):
            r = j.append(message(i), ctrl(i))
        self.assertEqual(r.items[E].retained.total, 5)
        # Force the same segment eviction as a full journal without writing megabytes.
        j.budget = j.total + 1
        j.append(message(38), ctrl(38))
        j.close()
        a = verify(self.root)
        self.assertTrue(a["rotated"])
        self.assertEqual(a["retained"], 36)
        self.assertEqual(a["report"]["counts"]["polls"], 38)
        j = self.journal()
        self.assertEqual(j.append(message(39, scanner="reloaded")).kind, "held")
        j.close()
        self.assertEqual(verify(self.root)["report"]["counts"]["reloads"], 2)
        db = sqlite3.connect(self.root / FILE)
        with db:
            db.execute("UPDATE event SET checksum='broken'")
        db.close()
        with self.assertRaises(ValueError):
            verify(self.root)

    def test_overflow_does_not_block_or_bridge(self):
        start = Event()
        release = Event()
        original = Journal.append

        def stalled(*args, **kwargs):
            start.set()
            release.wait(4)
            return original(*args, **kwargs)

        with patch.object(Journal, "append", stalled):
            sink = Consumer(self.root, encode(PLAN), mode="simulated", capacity=1)
            self.addCleanup(sink.close)
            self.assertTrue(sink.ready.wait(3))
            self.assertTrue(sink.offer(message(1)))
            self.assertTrue(start.wait(1))
            self.assertTrue(sink.offer(message(2)))
            self.assertFalse(sink.offer(message(3)))
            release.set()
            until = time.monotonic() + 3
            while sink.health()["committed"] < 2 and time.monotonic() < until:
                time.sleep(0.01)
            self.assertTrue(sink.offer(message(4), ctrl(4, "failed")))
            self.assertTrue(sink.close())
            self.assertFalse(sink.offer(message(5)))
            self.assertEqual(sink.health()["dropped"], 1)
            counts = verify(self.root)["report"]["counts"]
            self.assertEqual(counts["transport_drops"], 1)
            self.assertFalse(counts.get("recovered"))

    def test_failure_stays_inside_worker_and_exclusive_writer(self):
        j = self.journal()
        j.append(message(1))
        s = Consumer(self.root, encode(PLAN), mode="simulated")
        self.assertTrue(s.ready.wait(3))
        self.assertTrue(s.close())
        self.assertEqual(s.health()["state"], "failed")
        self.assertFalse(s.offer(message(2)))

    def test_producer_contract_gate(self):
        data = b"\n".join([encode(PLAN), *(message(i) for i in (1, 2, 3))]) + b"\n"
        aux = b"\n".join(encode(ctrl(i, "failed" if i == 3 else "sampling")) for i in (1, 2, 3)) + b"\n"
        r = check(io.BytesIO(data), io.BytesIO(aux))
        self.assertEqual(r["report"]["counts"]["recovered"], 1)
        short = json.loads(message(4))
        short["cells"].pop()
        for bad in (data[:-1], data + message(3) + b"\n", data + encode(short) + b"\n"):
            with self.assertRaises(ValueError):
                check(io.BytesIO(bad))
        with self.assertRaises(ValueError):
            check(io.BytesIO(data), io.BytesIO(aux[:-1]))

    def test_wire_failure_and_tail_loss_are_distinct(self):
        j = self.journal()
        valid = message(1)
        self.assertIsNone(j.append(b'{"seq":20,' + valid[1:]))
        self.assertIsNone(j.append(b'{"score":NaN,' + valid[1:]))
        j.append(valid)
        j.append(None, lost=8)
        j.close()
        counts = verify(self.root)["report"]["counts"]
        self.assertEqual(counts["invalid_records"], 2)
        self.assertEqual(counts["transport_drops"], 8)
        self.assertEqual(counts["polls"], 1)

    def test_ambiguous_bag_missing_evidence_and_nonexclusive_owner(self):
        j = self.journal()
        for i in range(1, 4):
            j.append(
                message(i, clutter=dict(kind="ambiguous", reason="unknown stack")),
                ctrl(i, "failed" if i == 3 else "sampling"),
            )
        for i in range(4, 7):
            j.append(
                message(i, clutter=dict(kind="quantity", item=B, reason="digits")),
                ctrl(i, "failed" if i == 6 else "sampling"),
            )
        for i in range(7, 10):
            j.append(
                message(i, held=False, character="other"),
                ctrl(i, "full", {E: 5, B: 2}) if i == 9 else ctrl(i),
            )
        j.close()
        result = verify(self.root)["report"]
        self.assertEqual(result["clutter"]["unresolved"], {"failed": 1})
        self.assertEqual(result["clutter"]["1-5"]["recovered"], 1)
        self.assertEqual(result["counts"]["censored"], 1)
        self.assertEqual(result["counts"]["simultaneous_same"], 2)
        self.assertEqual(result["items"][E]["held"], 1)
        self.assertIsNone(result["mean_lead_ms"])

    @unittest.skipUnless(os.getenv("POM_PAIRED_EXPORT"), "optional local producer export")
    def test_capture_export(self):
        with Path(os.environ["POM_PAIRED_EXPORT"]).open("rb") as source:
            self.assertGreaterEqual(check(source)["polls"], 3)


if __name__ == "__main__":
    unittest.main()
