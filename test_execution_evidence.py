"""Synthetic fixtures only. No game, desktop, shared storage or production profiles."""
import csv
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

import execution_capture as capture
from execution_evidence import Journal, context_seconds
from execution_sources import (
    card_candidates,
    import_book,
    import_telemetry,
    import_wallet,
    import_panel,
    oriented_book,
)
from trade_log import wallet_id


def at(n):
    return (datetime(2025, 2, 1, tzinfo=timezone.utc) + timedelta(seconds=n)).isoformat(
        timespec="microseconds"
    )


T = dict(give="A", take="B", offered=10, requested=20)
ALT = dict(T, offered=6, requested=10)
ALERT = dict(
    timestamp=at(10),
    scan_timestamp=at(5),
    scan_id=1,
    session="desk",
    sizing_wallet_id=wallet_id({"A": 10}),
    best_loop=dict(orders=[T]),
)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.base = Path(d.name)
        self.db = self.base / "evidence.db"
        self.j = Journal(self.db)
        self.addCleanup(lambda: self.j.db.close())
        self.a = self.j.start("one", ALERT)

    def read(self, kind, sec, **fields):
        return self.j.observe(self.a, kind, at(sec), "test", f"{kind}.{sec}", fields)

    def report(self):
        return self.j.export(self.a)

    def claim(self, kind, sec, oid="x", terms=T, *, data=None, proof=(), **kw):
        rid = self.read("card", sec, **terms, **(data or {}))
        return self.j.attribute(self.a, kind, oid, [rid, *proof], method="reviewed", **kw)

    def post(self, sec=15, oid="x", terms=T, price=4, **kw):
        edit = self.read("editor", sec - 2, **terms, displayed_fee=price)
        fee = self.read(
            "gold", sec - 1, net=-price, previous_utc=at(sec - 2), crossed_areas=[], visibility="visible"
        )
        return self.claim(
            "post",
            sec,
            oid,
            terms,
            proof=[edit, fee],
            data=dict(remaining=terms["offered"], collectible=0, status="listed"),
            initial=dict(kind="listed", spent=0, received=0),
            leg=1,
            earliest=at(sec - 2),
            latest=at(sec - 1),
            displayed_fee=price,
            **terms,
            **kw,
        )

    def partial_cancel(self):
        self.post()
        self.claim(
            "partial", 19, spent=4, received=8, data=dict(status="partial", remaining=6, collectible=8)
        )
        self.claim("collected", 20, total=8, data={"collected": 8})
        self.claim(
            "cancelled",
            23,
            spent=4,
            received=8,
            data=dict(status="cancelled", remaining=6, collectible=0),
        )

    def test_scan_identity_idempotency_and_scope(self):
        self.assertEqual(self.a, self.j.start("one", ALERT))
        self.assertNotEqual(self.a, self.j.start("one", dict(ALERT, timestamp=at(11))))
        self.assertNotEqual(self.a, self.j.start("two", ALERT))
        with self.assertRaises(ValueError):
            self.j.start("one", dict(ALERT, scan_timestamp=at(20)))
        with self.assertRaises(ValueError):
            self.j.start("one", dict(ALERT, new=True))
        self.assertEqual(self.post(), self.post())
        self.assertEqual(len(self.report()["orders"]), 1)
        with self.assertRaises(ValueError):
            self.read("card", 15, conflicting=True)

    def test_restart_later_gameplay_and_scan_do_not_close_an_order(self):
        self.post()
        self.read("ledger", 16, Event="Scan")
        self.read("inventory", 20, counts={"A": 0, "B": 20})
        self.read("gold", 22, net=4)
        self.read("gap", 100, start=at(22), stop=at(100), reason="new session")
        self.j.db.close()
        self.j = Journal(self.db)
        self.j.start("one", dict(ALERT, scan_id=2, timestamp=at(88)))
        self.assertIn(self.a, self.j.pending("one"))
        self.assertEqual(self.report()["orders"][0]["locked_at_last_read"], 10)
        self.assertEqual(self.report()["observations"]["confirmed_refunds"], 0)
        self.claim(
            "completed",
            86401,
            spent=10,
            received=21,
            data=dict(status="completed", remaining=0, collectible=21),
        )
        o = self.report()["orders"][0]
        self.assertEqual(o["wait_s"], [1, 86388])
        self.assertEqual(o["fill_rate"], 2.1)
        self.assertIsNone(self.report()["observations"]["realized_net"])
        self.claim("collected", 86402, total=21, data={"collected": 21})
        self.assertEqual(self.report()["observations"]["realized_net"], {"A": -10, "B": 21})
        self.assertNotIn(self.a, self.j.pending("one"))

    def test_replacement_and_partial_are_distinct(self):
        self.partial_cancel()
        self.assertEqual(self.report()["orders"][0]["return_due"], 6)
        self.claim("returned", 24, total=6, data={"returned": 6})
        self.claim("forfeited", 25, data={"forfeited": 4})
        self.post(31, "y", ALT, replaces="x")
        self.claim(
            "completed",
            33,
            "y",
            ALT,
            spent=6,
            received=10,
            data=dict(status="completed", remaining=0, collectible=10),
        )
        self.claim("collected", 34, "y", ALT, total=10, data={"collected": 10})
        report = self.report()
        self.assertEqual(report["observations"]["realized_net"], {"A": -10, "B": 18})
        self.assertEqual(report["observations"]["confirmed_charges"], 8)
        self.assertEqual(report["orders"][1]["replaces"], "x")
        self.assertEqual(report["orders"][1]["predicted_rate"], 2)
        self.assertAlmostEqual(report["orders"][1]["posted_rate"], 10 / 6)

    def test_no_refund_from_unrelated_credit_or_cancel(self):
        self.partial_cancel()
        self.read("gold", 25, net=4)
        self.assertIsNone(self.report()["orders"][0]["forfeited"])
        self.assertEqual(self.report()["observations"]["confirmed_refunds"], 0)
        rid = self.read("gold", 26, net=2, visibility="visible", previous_utc=at(25), crossed_areas=[])
        with self.assertRaises(ValueError):
            self.claim("refund", 27, proof=[rid], data={"refund": 3})
        self.claim("refund", 28, proof=[rid], data={"refund": 2})
        self.assertEqual(self.report()["observations"]["gold_outflow_observed"], 2)

    def test_abandonment_is_not_cancellation(self):
        self.post()
        self.j.attribute(self.a, "abandoned", None, [self.read("commentary", 40)], method="reviewed")
        self.assertEqual(self.report()["observations"]["state"], "unresolved")
        self.assertEqual(self.report()["orders"][0]["state"], "listed")

    def test_bad_identity_and_partial_evidence_fail_closed(self):
        self.post()
        evidence = self.read("card", 18, **T, native_id="someone-else", confirmed=True)
        with self.assertRaises(ValueError):
            self.j.attribute(
                self.a, "completed", "x", [evidence], method="native_id", spent=10, received=20
            )
        with self.assertRaises(ValueError):
            self.claim(
                "partial",
                19,
                spent=4,
                received=8,
                data=dict(status="partial", remaining=6, collectible=8, occluded=True),
            )
        with self.assertRaises(ValueError):
            self.claim(
                "completed",
                20,
                spent=10,
                received=20,
                data=dict(status="listed", remaining=0, collectible=20),
            )
        with self.assertRaises(ValueError):
            self.post(25, "y", replaces="x")
        self.claim(
            "partial", 29, spent=4, received=8, data=dict(status="partial", remaining=6, collectible=8)
        )
        with self.assertRaises(ValueError):
            self.claim(
                "partial",
                30,
                spent=3,
                received=6,
                data=dict(status="partial", remaining=7, collectible=6),
            )
        self.assertEqual(self.report()["orders"][0]["spent"], 4)

    def test_fee_cannot_be_used_twice_even_by_another_attempt(self):
        self.post()
        self.a = self.j.start("one", dict(ALERT, scan_id=2))
        with self.assertRaises(sqlite3.IntegrityError):
            self.post(15, "new-id")
        self.assertEqual(self.report()["orders"], [])
        self.assertEqual(len(self.report()["evidence"]), 3)

    def test_two_identical_orders_remain_ambiguous(self):
        self.post()
        self.post(30, "z")
        self.read("card", 31, **T, slot=2, status="completed")
        r = self.report()
        self.assertEqual(len(card_candidates([r], "one", r["evidence"][-1])), 2)
        self.assertEqual(card_candidates([r], "other", r["evidence"][-1]), [])
        self.assertIsNone(r["observations"]["realized_net"])

    def test_delayed_alert_only_uses_scan_stamp_for_exact_join(self):
        p = self.base / "wallet.csv"
        with p.open("w", newline="") as out:
            w = csv.writer(out)
            w.writerow(["Timestamp", "Event", "ScanID", "A"])
            for sec, event in [(5, "Scan"), (9, "Edit"), (12, "Refresh"), (13, "Inventory")]:
                w.writerow([at(sec), event, 1, 10])
        import_wallet(self.j, self.a, p, at(14))
        rows = self.report()["evidence"]
        self.assertTrue(rows[0]["facts"]["sizing_matches"])
        self.assertTrue(rows[2]["facts"]["price_only"])
        self.assertEqual(rows[3]["kind"], "inventory")
        self.assertEqual(self.report()["observations"]["state"], "unobserved")
        with self.assertRaises(ValueError):
            self.post(9)

    def test_reverse_book_units_and_times(self):
        meta = dict(
            lot_id="lot",
            scan_id=1,
            timestamp_utc=at(3),
            currency_want="A",
            currency_have="B",
            session="desk",
        )
        p = self.base / "book.csv"
        with p.open("w", newline="") as out:
            w = csv.DictWriter(out, fieldnames=[*meta, "trade_type", "row_num", "ratio", "stock"])
            w.writeheader()
            for side, ratio, stock in [("available_trades", ".4", 10), ("competing_trades", ".5", 20)]:
                w.writerow(dict(meta, trade_type=side, ratio=ratio, stock=stock, row_num=1))
        rid = import_book(self.j, self.a, meta, p, "scan/lot")
        self.post(quote_id=rid)
        o = self.report()["orders"][0]
        self.assertEqual(o["quote_to_post_s"], [10, 11])
        self.assertEqual(o["quote_to_alert_s"], 7)
        book = o["books"]["before"]
        self.assertEqual(book["available"], [dict(rate=2.0, unit="B", stock=20, level=1)])
        self.assertEqual(book["competing"][0]["unit"], "A")
        self.assertEqual(book["spread"], 0.5)
        self.assertEqual(
            oriented_book(self.report()["evidence"][0], "B", "A")["available"][0]["unit"], "A"
        )

    def test_automatically_found_fee_is_only_a_hint(self):
        forecast = dict(
            ALERT,
            session="new",
            gold_read=dict(session="recorder"),
            best_loop=dict(orders=[dict(T, fee=4), dict(T, fee=8)]),
        )
        self.a = self.j.start("one", forecast)
        self.read("ledger", 5, baseline_join=True, sizing_matches=True)

        def gold(sec, amount):
            self.read(
                "gold",
                sec,
                previous_utc=at(sec - 1),
                net=amount,
                visibility="visible",
                crossed_areas=[],
                segment="recorder",
            )

        gold(15, -4)
        self.read("ledger", 16, row=dict(Event="Refresh"))
        gold(1800, -8)
        self.assertEqual([r["fee"] for r in self.report()["observations"]["posting_hints"]], [4, 8])
        self.assertEqual(self.report()["observations"]["confirmed_charges"], 0)
        self.read("ledger", 18, row=dict(Event="Scan"))
        self.assertEqual(len(self.report()["observations"]["posting_hints"]), 1)
        gold(7, -4)
        self.assertEqual(self.report()["observations"]["posting_hints"], [])

    def test_unrelated_ledger_does_not_become_a_decline(self):
        self.read("inventory", 12, change=10)
        self.assertIn(self.a, self.j.pending("one"))
        self.j.attribute(self.a, "declined", None, [self.read("commentary", 14)], method="reviewed")
        self.assertEqual(self.report()["observations"]["state"], "declined")
        self.assertNotIn(self.a, self.j.pending("one"))

    def test_limiting_evidence_survives_close_and_reopen(self):
        self.post()
        self.read("gap", 55, start=at(20), stop=at(55))
        self.claim(
            "listed", 83, spent=0, received=0, data=dict(status="listed", remaining=10, collectible=0)
        )
        self.claim(
            "completed",
            103,
            spent=10,
            received=20,
            data=dict(status="completed", remaining=0, collectible=20),
        )
        self.assertEqual(self.report()["orders"][0]["wait_s"], [69, 90])
        self.assertEqual(self.report()["orders"][0]["open_context_seconds"], {"unknown": 69})
        with self.assertRaises(ValueError):
            self.claim(
                "listed",
                123,
                spent=0,
                received=0,
                data=dict(status="listed", remaining=10, collectible=0),
            )

    def test_bad_confirmation_cannot_link_across_sessions(self):
        self.post()
        card = self.read(
            "card",
            55,
            **T,
            native_id="x",
            status="completed",
            remaining=0,
            collectible=20,
            confirmed=False,
        )
        with self.assertRaises(ValueError):
            self.j.attribute(self.a, "completed", "x", [card], method="native_id", spent=10, received=20)
        card = self.read(
            "card",
            56,
            **T,
            native_id="x",
            status="completed",
            remaining=0,
            collectible=20,
            confirmed=True,
        )
        self.j.attribute(self.a, "completed", "x", [card], method="native_id", spent=10, received=20)
        self.assertEqual(self.report()["orders"][0]["state"], "completed")

    def test_completed_label_with_two_counters_preserves_residue_and_uncertainty(self):
        self.post(price=40)
        self.claim(
            "partial",
            30,
            spent=2,
            received=5,
            data=dict(status="partial", label="listed", remaining=8, collectible=5),
        )
        self.claim(
            "terminal_review",
            45,
            data=dict(
                label="completed",
                status="completed",
                ambiguous=True,
                reasons=["terminal_counters"],
                buy_badge=16,
                sell_badge=3,
            ),
        )
        o = self.report()["orders"][0]
        self.assertEqual(o["first_fill_window"], [at(15), at(30)])
        self.assertEqual(o["wait_s"], [16, 32])
        self.assertEqual(o["terminal_display"]["sell_badge"], 3)
        self.assertIsNone(o["return_due"])
        self.assertEqual(o["received"], 5)
        self.assertIsNone(self.report()["observations"]["realized_net"])
        with self.assertRaises(ValueError):
            self.claim("returned", 46, total=3, data=dict(returned=3))
        self.claim(
            "completed",
            48,
            spent=7,
            received=16,
            data=dict(status="completed", remaining=3, verified_residual=3, collectible=16),
        )
        self.claim("collected", 49, total=16, data=dict(collected=16))
        self.assertIsNone(self.report()["observations"]["realized_net"])
        self.claim("returned", 50, total=3, data=dict(returned=3))
        self.assertIsNone(self.report()["observations"]["realized_net"])
        credit = self.read(
            "gold", 51, net=8, visibility="visible", previous_utc=at(50), crossed_areas=[]
        )
        self.claim("refund", 52, proof=[credit], data=dict(refund=8))
        self.assertEqual(self.report()["observations"]["gold_outflow_observed"], 32)
        self.assertEqual(self.report()["observations"]["realized_net"], {"A": -7, "B": 16})
        with self.assertRaises(ValueError):
            self.post(55, "bad", ALT, relisted_from="x")
        self.post(60, "good", dict(ALT, offered=3), relisted_from="x")

    def test_reader_packet_linked_across_attempts_and_empty_grid_does_not_close(self):
        self.post()
        b = self.j.start("one", dict(ALERT, scan_id=3))
        data = dict(
            **T,
            session="next",
            layout="inventory",
            frame_digest="abc",
            ambiguous=True,
            reasons=["sell_badge"],
            buy_badge=2,
            sell_badge=None,
        )
        packet = dict(
            schema="order-card/1",
            session="next",
            layout="inventory",
            at=at(80),
            digest="abc",
            cards=[data],
            gaps=[dict(start=at(27), stop=at(80), reason="away")],
        )
        ids = import_panel(self.j, [self.a, b], packet)
        self.assertEqual(ids, import_panel(self.j, [b], packet))
        self.assertEqual(len(self.j.export(b)["evidence"]), 3)
        hint = self.j.export(b)["observations"]["unassigned_sightings"][0]
        self.assertTrue(hint["uncertain"])
        self.assertEqual(hint["possible_legs"], [1])
        self.assertIsNone(hint["sell_badge"])
        self.assertEqual(self.j.export(b)["orders"], [])
        import_panel(self.j, [self.a], dict(packet, at=at(83), cards=[], empty_counter=True))
        self.assertEqual(self.report()["orders"][0]["state"], "listed")
        with self.assertRaises(ValueError):
            import_panel(self.j, [self.a], dict(packet, digest="not-the-same-frame"))
        with self.assertRaises(ValueError):
            import_panel(self.j, [self.a, self.j.start("other", ALERT)], packet)

    def test_sqlite_import_read_only_and_repeated(self):
        source = self.base / "snapshot.sqlite3"
        with closing(sqlite3.connect(source)) as db:
            db.executescript(
                """
            CREATE TABLE wallet(id,observed_utc,net,crossed_areas);
            CREATE TABLE currency_checks(confirmed_utc);
            CREATE TABLE gold_states(session,start,stop,focus,wallet_state,area,scene,panel,bag);
            """
            )
            db.execute("INSERT INTO wallet VALUES(?,?,?,?)", ("event", at(11), -4, "[]"))
            db.execute("INSERT INTO currency_checks VALUES(?)", (at(12),))
            ts = datetime.fromisoformat(at(11)).timestamp()
            db.execute(
                "INSERT INTO gold_states VALUES(?,?,?,?,?,?,?,?,?)",
                ("a", ts, ts + 2, "foreground", "visible", "", "", "exchange", '{"counts":{}}'),
            )
            db.commit()
        before = source.read_bytes()
        for _ in range(2):
            import_telemetry(self.j, self.a, source, at(10), at(30))
        self.assertEqual(before, source.read_bytes())
        self.assertEqual(len(self.report()["evidence"]), 3)
        self.assertEqual(self.report()["observations"]["confirmed_charges"], 0)
        with self.assertRaises(ValueError):
            Journal(source)
        self.assertEqual(before, source.read_bytes())

    def test_overlaps_and_gaps_are_not_active_time(self):
        def row(a, b, kind="context", **kw):
            return dict(
                kind=kind,
                facts=dict(start=at(a), stop=at(b), focus="foreground", panel="exchange", **kw),
            )

        rows = [row(1, 6), row(2, 6), row(4, 5, "gap"), row(3, 4, "activity", label="managing")]
        self.assertEqual(
            context_seconds(rows, at(0), at(7)), dict(exchange_visible=3, managing=1, unknown=3)
        )


class CaptureTests(unittest.TestCase):
    def test_visibility_queue_and_heartbeat(self):
        sampler = capture.Sampler(capacity=1)
        fake = np.zeros((1080, 1472, 4), dtype=np.uint8)

        def get(*args):
            self.assertEqual(args, (320, 148, 1472, 1080))
            return fake

        with patch.object(capture, "layout", return_value=0):
            sampler.poll(1, True, "exchange", get)
            sampler.poll(2, True, "exchange", get)
            a = sampler.out.get_nowait()
            self.assertFalse(np.shares_memory(a["pixels"], fake))
            sampler.poll(3, True, "exchange", get)
            self.assertEqual(sampler.out.get_nowait()["gap"]["drops"], 1)
            sampler.poll(4, True, "exchange", get)
            self.assertTrue(sampler.out.empty())
            sampler.poll(5, False, "exchange", None)
            self.assertEqual(sampler.close_gap()["reason"], "away")
            sampler.poll(6, True, "exchange", get)
            self.assertEqual(sampler.out.get_nowait()["gap"]["reason"], "away")
            sampler.poll(7, True, "stash", None)
            self.assertEqual(sampler.close_gap()["reason"], "panel_closed")

    def test_unsupported_covered_or_wrong_screen_rejected(self):
        sampler = capture.Sampler()
        for i, frame in enumerate([None, np.ones((4, 4, 3)), np.zeros((1080, 1472, 4), dtype=np.uint8)]):
            sampler.poll(i + 1, True, "exchange", lambda *_: frame)
        self.assertTrue(sampler.out.empty())


if __name__ == "__main__":
    unittest.main()
