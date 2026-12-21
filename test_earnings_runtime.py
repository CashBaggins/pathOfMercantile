"""Isolated end-to-end tests. Synthetic producer facts and disposable wallet history."""
from contextlib import closing
import csv
import json
import random
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import campaign_gold
import earnings_runtime as rt
import earnings_summary
from earnings import canonical
from earnings_shadow import Shadow, digest
from gold_sessions import iso
from wealth import FIELDS, EX
from merchant_capture.events import derive

CHAOS = "Chaos Orb"


def notice(t, price=None, through=None):
    read = dict(
        item="Sample cuffs",
        quantity=1,
        price=price,
        currency=EX,
        quantity_printed=False,
    )
    row = dict(t=t, kind="notice", rows=[dict(side=1881, read=read)] if price else [])
    if through is not None:
        row.update(through=through)
    return row


def pair(t, shop, bag):
    items = [
        dict(name=a, n=v, reason=None, side=side, slot=i)
        for side, counts in (("merchant", shop), ("bag", bag))
        for i, (a, v) in enumerate(counts.items())
        if v
    ]
    return [
        dict(
            t=t + delay,
            kind="balance",
            visible=True,
            native=True,
            native_bag=bag,
            controls=dict(bag=0.96),
            items=items,
            problems=[],
        )
        for delay in (0, 0.2)
    ]


def sale_events(t=5, n=12):
    return [notice(t, n), notice(t + 0.25, n), notice(t + 0.75)]


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.output = root / "shadow"
        self.archive = root / "facts.sqlite"
        self.league = root / "league"
        (self.league / "live").mkdir(parents=True)
        self.db = sqlite3.connect(self.archive)
        self.addCleanup(self.db.close)
        self.db.executescript(
            """
        CREATE TABLE input(id TEXT PRIMARY KEY,stream TEXT,t REAL,image BLOB);
        CREATE TABLE fact(id TEXT PRIMARY KEY,body TEXT);
        CREATE TABLE producer(session TEXT PRIMARY KEY,stream TEXT,gold_session TEXT,state TEXT);
        """
        )
        self.gold = sqlite3.connect(self.league / "observations.sqlite3")
        self.addCleanup(self.gold.close)
        campaign_gold.initialize(self.gold)
        self.addCleanup(self.close_workers)
        self.workers = []
        self.session("a", 0, 30)
        self.wallet([(-1, 100), (21, 112)])

    def close_workers(self):
        for worker in self.workers:
            worker.close()

    def session(self, sid, start, end, state="open", gold=None):
        with self.db:
            self.db.execute(
                "INSERT INTO producer VALUES(?,?,?,?)",
                (sid, "live/" + sid, gold or sid, state),
            )
        with self.gold:
            self.gold.execute(
                "INSERT OR IGNORE INTO gold_sessions VALUES(?,?,?,?,NULL)",
                (gold or sid, start, end, end),
            )

    def wallet(self, rows):
        self.csv = self.league / "live" / "wealth_log.csv"
        with self.csv.open("w", encoding="utf8", newline="") as f:
            out = csv.DictWriter(f, fieldnames=[*FIELDS, EX])
            out.writeheader()
            for t, n in rows:
                out.writerow(dict(Timestamp=iso(t), Event="Inventory", **{EX: n}))

    def write(self, sid, rows, pending=False):
        with self.db:
            for row in rows:
                key = f"{sid}-{row['t']}-{row['kind']}"
                v = dict(row, stream="live/" + sid, id=key)
                self.db.execute(
                    "INSERT OR IGNORE INTO input VALUES(?,?,?,?)",
                    (key, v["stream"], row["t"], b"ignored"),
                )
                if not pending:
                    self.db.execute("INSERT INTO fact VALUES(?,?)", (key, canonical(v)))

    def state(self, sid, state):
        with self.db:
            self.db.execute("UPDATE producer SET state=? WHERE session=?", (state, sid))

    def start(self, sid="a", **kw):
        w = rt.start(self.archive, sid, self.league, output=self.output, **kw)
        self.workers.append(w)
        return w

    def stop(self, w, closed=True):
        self.assertTrue(w.close(producer_closed=closed, timeout=6))
        self.assertIsNone(w.last_error)
        manifest = json.loads((self.output / "latest.json").read_text())
        text = (self.output / manifest["report"]).read_text(encoding="utf8")
        self.assertEqual(digest(text), manifest["version"])
        return json.loads(text)

    def test_paused_then_late_recognition_and_catchup(self):
        self.write("a", sale_events())
        self.write(
            "a", pair(9, {EX: 12}, {EX: 4}) + pair(10, {}, {EX: 16}), pending=True
        )
        self.state("a", "paused")
        first = self.stop(self.start())
        self.assertEqual(first["sessions"][0]["phase"], "Paused")
        self.assertTrue(first["provisional"])
        self.assertFalse(list(self.output.glob("predictions/*.json")))
        self.state("a", "drained")
        self.session("b", 32, 42)
        self.write("b", [notice(33, through=39)])
        second = self.stop(self.start("b", exclusive=True))
        self.assertTrue(all(s["phase"] == "Deferred" for s in second["sessions"]))
        self.write("a", pair(9, {EX: 12}, {EX: 4}) + pair(10, {}, {EX: 16}))
        self.state("a", "closed")
        self.state("b", "closed")
        result = self.stop(self.start("b", exclusive=True))
        self.assertEqual([s["phase"] for s in result["sessions"]], ["Complete"] * 2)
        self.assertEqual(
            result["sessions"][0]["summary"]["assets"][EX]["collected"], 12
        )
        self.assertEqual(
            result["sessions"][0]["summary"]["balance"], "Observed changes agree"
        )
        self.assertNotIn(
            "sales", result["sessions"][1]["summary"]["assets"].get(EX, {})
        )
        again = self.stop(self.start("b", exclusive=True))
        self.assertEqual(result, again)
        self.assertEqual(len(list(self.output.glob("predictions/*.json"))), 2)

    def test_same_id_extension_preserves_prior_generation(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        prior = self.stop(self.start())
        self.assertEqual(len(prior["ledger"]), 1)
        self.state("a", "open")
        self.write("a", [notice(10, through=11), *sale_events(12, 4)])
        provisional = self.stop(self.start(), False)
        self.assertTrue(provisional["provisional"])
        self.assertEqual(len(provisional["ledger"]), 2)
        self.state("a", "closed")
        final = self.stop(self.start())
        self.assertEqual(len(final["ledger"]), 2)
        self.assertEqual(final["sessions"][0]["summary"]["assets"][EX]["sales"], 16)
        self.assertEqual(len(list(self.output.glob("predictions/*.json"))), 2)
        with closing(Shadow(self.output, "desktop", "league")) as sh:
            self.assertEqual(len(sh.inputs()[0]), 2)

    def test_partial_mixed_receipts_and_suffix_share_one_session(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        self.session("a.2", 16, 25, "closed", "a")
        self.write(
            "a.2",
            pair(16, {EX: 12, CHAOS: 3}, {EX: 4})
            + pair(17, {EX: 5, CHAOS: 2}, {EX: 11, CHAOS: 1})
            + pair(18, {CHAOS: 2}, {EX: 16, CHAOS: 1}),
        )
        result = self.stop(self.start("a.2"))
        self.assertEqual(result["session"], "a")
        self.assertEqual(len(result["sessions"]), 1)
        s = result["sessions"][0]["summary"]
        self.assertEqual(s["assets"][EX]["unlinked"], 12)
        self.assertEqual(s["assets"][CHAOS]["unlinked"], 1)
        self.assertEqual(s["assets"][CHAOS]["pending"], 1)
        self.assertEqual(s["assets"][EX]["residual"], 0)
        self.assertEqual(len(s["outstanding"]), 1)

    def test_verified_empty_anchor_and_visibility(self):
        self.write(
            "a",
            [
                notice(1, through=4),
                *pair(2, {}, {EX: 4}),
                *sale_events(),
                notice(6, through=13),
                *pair(9, {EX: 12}, {EX: 4}),
                *pair(10, {}, {EX: 16}),
            ],
        )
        self.state("a", "closed")
        result = self.stop(self.start())
        self.assertEqual(result["sessions"][0]["summary"]["assets"][EX]["linked"], 12)
        self.assertEqual(result["sessions"][0]["summary"]["outstanding"], [])
        self.assertEqual(len(result["exceptions"]), 0)

    def test_gap_bars_amount_match(self):
        self.write(
            "a",
            [
                notice(1, through=4),
                *pair(2, {}, {EX: 4}),
                *sale_events(),
                notice(6.3),
                dict(kind="gap", reason="interrupted", t=6.5, through=7),
                notice(8, through=13),
                *pair(9, {EX: 12}, {EX: 4}),
                *pair(10, {}, {EX: 16}),
            ],
        )
        self.state("a", "closed")
        result = self.stop(self.start())
        self.assertEqual(result["sessions"][0]["summary"]["assets"][EX]["linked"], 0)
        self.assertEqual(
            result["sessions"][0]["summary"]["outstanding"][0]["unresolved"], 12
        )

    def test_background_wakeup_and_shutdown_before_recognition(self):
        seen = threading.Event()
        submit = threading.Event()

        def gate(*a, **kw):
            seen.set()
            submit.wait(3)
            return derive(*a, **kw)

        self.write("a", sale_events())
        with patch("merchant_capture.events.derive", gate):
            worker = self.start()
            self.assertTrue(seen.wait(3))
            self.assertTrue(worker.thread.is_alive())
            worker.wake()
            self.assertFalse(worker.close(timeout=0))
            submit.set()
            result = self.stop(worker)
        self.assertTrue(result["provisional"])
        self.assertEqual(len(result["ledger"]), 1)
        self.assertFalse(list(self.output.glob("predictions/*.json")))

    def test_interrupted_stream_never_implicitly_closed(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        self.write("a", [notice(18)], pending=True)
        result = self.stop(self.start())
        self.assertEqual(result["sessions"][0]["phase"], "Deferred")
        self.assertFalse(list(self.output.glob("predictions/*.json")))
        self.assertEqual(result["sessions"][0]["streams"]["a"]["counts"]["pending"], 1)

    def test_fresh_capture_validation_is_locked_before_review(self):
        self.write("a", [notice(1, through=4), *sale_events(5, 12)])
        self.state("a", "closed")
        result = self.stop(self.start())
        key = result["sessions"][0]["streams"]["a"]["lock"]
        lock = json.loads((self.output / "predictions" / (key + ".json")).read_text())
        self.assertEqual(len(lock["quiet_sample"]), 2)
        ref = dict(occurrence="sale/a-5-notice/row/0", amount=12, currency=EX)
        audit = dict(lock=key, checked=[ref["occurrence"], "quiet"], truth=[ref])
        self.assertEqual(earnings_summary.validate(lock, audit)["matched"], 1)
        with self.assertRaises(ValueError):
            earnings_summary.validate(dict(lock, version=5), audit)

    def test_gold_and_unknown_ex(self):
        self.csv.unlink()
        with self.gold:
            for i, n in enumerate([10000, 11500, 11100]):
                self.gold.execute(
                    "INSERT INTO wallet VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(i),
                        "a",
                        iso(5 + i),
                        n,
                        iso(4 + i) if i else None,
                        [None, 1500, -400][i],
                        "Road",
                        "",
                        "field",
                        "visible",
                        1,
                        "[]",
                    ),
                )
        self.write("a", [notice(1, through=3)])
        self.state("a", "closed")
        result = self.stop(self.start())
        s = result["sessions"][0]
        self.assertEqual(s["gold_statement"]["net"], 1100)
        self.assertEqual(s["gold_statement"]["unknown_out"], 400)
        self.assertEqual(s["summary"]["net"], None)
        self.assertNotIn(EX, s["summary"]["assets"])

        # A later reviewed debit refines the cached session on startup. It must
        # never become a second charge or require a fresh merchant observation.
        with closing(Shadow(self.output, "desktop", self.league.name)) as shadow:
            shadow.accept(
                [
                    dict(
                        v=1,
                        account="desktop",
                        league=self.league.name,
                        session="a",
                        kind="spend",
                        id="other-id",
                        wallet_id="2",
                        t=7,
                        proof=["receipt"],
                        category="Purchase fee",
                        flows={"Gold": -400},
                        status="clear",
                    )
                ]
            )
        final = self.stop(self.start())
        self.assertEqual(final["sessions"][0]["gold_statement"]["unknown_out"], 0)
        self.assertEqual(final["sessions"][0]["gold_statement"]["net"], 1100)
        self.assertEqual(
            final["sessions"][0]["gold_statement"]["totals"]["Purchase fee"], -400
        )
        self.assertEqual(
            final["sessions"][0]["summary"]["assets"]["Gold"]["spent"], -400
        )
        self.assertEqual(len(final["ledger"]), 1)

    def test_generated_stream_predictions_lock_before_scoring(self):
        rng = random.Random(3081)
        raw = [notice(0, through=1)]
        amounts = [rng.randrange(1, 61) for _ in range(24)]
        carried = 17
        for i, price in enumerate(amounts):
            t = 2 + 10 * i
            raw.append(notice(t, price))
            if i % 8:
                raw.append(notice(t + 0.3, price))
            raw.append(notice(t + 1, through=t + 9))
            raw.extend(pair(t + 3, {EX: price}, {EX: carried}))
            carried += price
            raw.extend(pair(t + 4, {}, {EX: carried}))
        self.write("a", raw)
        self.state("a", "closed")
        with self.gold:
            self.gold.execute("UPDATE gold_sessions SET seen=250,ended=250")
        self.wallet([(-1, 17), (249, carried)])
        original = hashlib.sha256(self.csv.read_bytes()).digest()
        result = self.stop(self.start())
        key = result["sessions"][0]["streams"]["a"]["lock"]
        lock = json.loads((self.output / "predictions" / (key + ".json")).read_text())
        truth = []
        for i, n in enumerate(amounts):
            t = 2 + 10 * i
            truth.extend(
                [
                    dict(occurrence=f"sale/a-{t}-notice/row/0", amount=n, currency=EX),
                    dict(
                        occurrence=f"collection/a-{t+3}-balance/open",
                        amount=n,
                        currency=EX,
                    ),
                ]
            )
        audit = dict(
            lock=key,
            truth=truth,
            checked=[x["occurrence"] for x in truth + lock["predictions"]],
        )
        self.assertEqual(
            earnings_summary.validate(lock, audit),
            dict(matched=45, missed=3, false_positives=0, duplicate_credits=0),
        )
        self.assertEqual(result["sessions"][0]["summary"]["held"], 3)
        self.assertEqual(result["sessions"][0]["summary"]["assets"][EX]["residual"], 0)
        self.assertEqual(original, hashlib.sha256(self.csv.read_bytes()).digest())

    def test_live_preview_appears_before_writer_finishes(self):
        import time

        self.write("a", sale_events())
        w = self.start()
        page = self.output / "index.html"
        until = time.monotonic() + 4
        while not page.exists() and time.monotonic() < until:
            time.sleep(0.02)
        self.assertIn('"provisional":true', page.read_text(encoding="utf8"))
        self.assertFalse((self.output / "latest.json").exists())
        self.write("a", pair(9, {EX: 12}, {EX: 4}) + pair(10, {}, {EX: 16}))
        self.state("a", "closed")
        result = self.stop(w)
        self.assertEqual(result["sessions"][0]["summary"]["assets"][EX]["change"], 12)
        self.assertFalse(result["provisional"])

    def test_pending_generation_receives_new_facts_without_restart(self):
        with closing(Shadow(self.output, "desktop", "league")) as shadow:
            options = rt.EarningsRuntime(
                self.archive,
                "a",
                self.league,
                account="desktop",
                output=self.output,
                exclusive=True,
                closed_sessions=(),
            )
            self.write("a", sale_events(), pending=True)
            self.state("a", "drained")
            with closing(rt._Consumer(options, shadow)) as worker:
                worker.cycle()
                self.assertEqual(worker.last_success, "Deferred")
                self.write("a", sale_events())
                worker.cycle()
                self.assertEqual(shadow.inputs()[0], [])
                self.state("a", "closed")
                worker.cycle()
                self.assertEqual(worker.last_success, "Complete")
                self.assertEqual(len(shadow.inputs()[0]), 1)
                with patch.object(
                    shadow, "publish", side_effect=AssertionError("idle rewrite")
                ):
                    worker.cycle()

    def test_bad_wallet_row_cannot_hide_or_inflate_sale(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        self.csv.write_text("Timestamp,Event\n2026-01-01")
        result = self.stop(self.start())
        self.assertEqual(result["sessions"][0]["phase"], "Wallet incomplete")
        self.assertEqual(result["sessions"][0]["summary"]["assets"][EX]["sales"], 12)
        self.assertEqual(result["wallet"], [])
        self.assertTrue(result["sessions"][0]["warnings"])

    def test_cross_session_outstanding_payment_is_not_added_to_revenue(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        self.stop(self.start())
        self.session("b", 31, 55, "closed")
        self.wallet([(-1, 4), (21, 4), (49, 16)])
        self.write("b", pair(32, {EX: 12}, {EX: 4}) + pair(34, {}, {EX: 16}))
        result = self.stop(self.start("b"))
        first, second = result["sessions"]
        self.assertEqual(first["summary"]["assets"][EX]["sales"], 12)
        self.assertNotIn("sales", second["summary"]["assets"][EX])
        self.assertEqual(second["summary"]["assets"][EX]["unlinked"], 12)
        self.assertEqual(
            second["summary"]["comparison"], dict(agree=1, intervals=1, cross_session=1)
        )
        self.assertEqual(len(second["summary"]["outstanding"]), 1)

    def test_changed_previously_locked_inputs_are_held(self):
        self.write("a", sale_events())
        self.state("a", "closed")
        self.stop(self.start())
        with self.db:
            self.db.execute(
                "UPDATE fact SET body=replace(body,'Sample cuffs','Changed item')"
            )
        result = self.stop(self.start())
        self.assertEqual(result["sessions"][0]["phase"], "Review capture")
        self.assertEqual([e["item"] for e in result["ledger"]], ["Sample cuffs"])


if __name__ == "__main__":
    unittest.main()
