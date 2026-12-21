"""Synthetic merchant evidence, without footage or an active tracker."""
from contextlib import closing
import sqlite3
from earnings_feed import LiveFeed, catch_up_closed
from earnings_view import render
import json
from pathlib import Path
import tempfile
import unittest

from earnings import post, reconcile, score
from earnings_history import bridge, wallet_intervals
from earnings_shadow import Shadow

S = dict(v=1, account="shared", league="l", session="s")
X, C = "Exalted Orb", "Chaos Orb"


def e(key, kind, t, **kw):
    return {
        **S,
        "kind": kind,
        "id": key,
        "proof": ["row/" + key],
        "t": t,
        "status": "clear",
        **kw,
    }


def sale(key="sold", t=5, n=10, a=X, **kw):
    return e(key, "sale", t, item="Stone", units=1, currency=a, amount=n, **kw)


def take(key="paid", t=10, n=10, **kw):
    return e(
        key,
        "collection",
        t,
        merchant_before={X: n + 4},
        merchant_after={X: 4},
        bag_before={X: 6},
        bag_after={X: 6 + n},
        **kw,
    )


def wallet(delta=10, t=15, start=0):
    return dict(S, asset=X, delta=delta, t=t, start=start, id=str(t))


class Ledger(unittest.TestCase):
    def test_automatic_matching_requires_continuity(self):
        empty = e("empty", "merchant_empty", 1, full_tab=True)
        x = take(continuous_from="empty") | {
            "merchant_before": {X: 10},
            "merchant_after": {X: 0},
        }
        self.assertEqual(post([empty, sale(), x])["ledger"][-1]["links"], {"sold": 10})
        for gap in (e("lost", "gap", 7), sale("uncertain", t=8, status="review")):
            result = post([empty, sale(), gap, x])
            self.assertEqual(result["ledger"][-1]["links"], {})
            self.assertEqual(result["ledger"][-1]["candidates"], ["sold"])
        self.assertFalse(
            post([empty, sale(), take(continuous_from="empty")])["ledger"][-1]["links"]
        )

    def test_automatic_mixed_partial(self):
        empty = e("empty", "merchant_empty", 1, full_tab=True)
        x = e(
            "x",
            "collection",
            18,
            merchant_before={X: 12, C: 4},
            merchant_after={X: 3, C: 0},
            bag_before={X: 10, C: 4},
            bag_after={X: 19, C: 8},
            continuous_from="empty",
        )
        rows = [empty, sale(n=12), sale("c", a=C, n=4), x]
        r = post(rows)
        self.assertEqual(r["ledger"][-1]["links"], {"sold": 9, "c": 4})
        self.assertEqual(r["scopes"][0]["sales"]["sold"]["open"], 3)

    def test_partial_payment_across_sessions(self):
        data = [
            sale(character="one"),
            take("p1", n=6, pool=["sold"]),
            take(
                "p2",
                n=4,
                t=90,
                session="later",
                character="two",
                allocations={"sold": 4},
            ),
        ]
        out = reconcile(list(reversed(data)) * 2, [wallet(6), wallet(4, 99, 15)])
        self.assertEqual([e["revenue"] for e in out["ledger"]], [{X: 10}, {}, {}])
        self.assertEqual(out["scopes"][0]["sales"]["sold"]["open"], 0)
        self.assertEqual([w["residual"] for w in out["wallet"]], [0, 0])
        self.assertEqual(post(data[:2])["scopes"][0]["sales"]["sold"]["open"], 4)

    def test_mixed_currencies_and_preexisting_bag(self):
        payout = e(
            "p",
            "collection",
            12,
            merchant_before={X: 20, C: 4},
            merchant_after={X: 10, C: 2},
            bag_before={X: 91, C: 4},
            bag_after={X: 101, C: 6},
            pool=["s1", "s2"],
        )
        out = post([sale("s1"), sale("s2", a=C, n=2), payout])
        self.assertEqual(out["ledger"][-1]["links"], dict(s1=10, s2=2))
        self.assertEqual(out["ledger"][-1]["flows"], {X: 10, C: 2})

    def test_ambiguous_and_unlinked(self):
        for fields in ({}, {"pool": ["s1", "s2"]}):
            out = post([sale("s1"), sale("s2"), take(**fields)])
            self.assertEqual(out["ledger"][-1]["unassigned"], {X: 10})
            self.assertEqual(len(out["exceptions"]), 1)
            self.assertEqual(
                sum(s["open"] for s in out["scopes"][0]["sales"].values()), 20
            )

    def test_identical_value_without_scope_never_matches(self):
        out = post([sale(account="different"), take(pool=["sold"])])
        self.assertEqual(out["ledger"][-1]["links"], {})
        self.assertTrue(out["exceptions"])

    def test_invalid_overcollection_is_atomic(self):
        out = post([sale("s1"), sale("s2"), take(n=10, allocations=dict(s1=7, s2=7))])
        self.assertEqual(out["ledger"][-1]["links"], {})
        self.assertEqual(out["scopes"][0]["sales"]["s1"]["open"], 10)
        self.assertEqual(out["ledger"][-1]["flows"], {X: 10})

    def test_mismatch_or_missing_side(self):
        for changes in (
            dict(bag_after={X: 15}),
            dict(bag_before={}),
            dict(merchant_after={X: None}),
        ):
            out = post([take() | changes])
            self.assertFalse(out["ledger"])
            self.assertTrue(out["exceptions"])

    def test_lot_listing_price_change_and_withdrawal(self):
        out = post(
            [
                e("a", "acquisition", 1, item="Stone", units=3, costs={"Gold": 15000}),
                e("l", "listing", 2, item="Stone", units=3, lot="a"),
                e("r", "reprice", 3, listing="l"),
                sale(listing="l"),
                e("w", "withdraw", 7, listing="l", units=1),
                sale("other", 9, listing="l") | dict(units=2),
            ]
        )
        book = out["scopes"][0]
        self.assertEqual(book["lots"]["a"], dict(item="Stone", available=1, sold=1))
        self.assertEqual(book["listings"]["l"]["remaining"], 1)
        self.assertEqual(len(out["exceptions"]), 1)
        self.assertEqual(
            [v["flows"] for v in out["ledger"]], [{"Gold": -15000}, {}, {}, {}, {}]
        )

    def test_same_proof_and_conflicting_versions(self):
        for alternative in (sale(n=9), sale("other", proof=["row/sold"])):
            out = post([sale(), alternative])
            self.assertFalse(out["ledger"])
            self.assertTrue(out["exceptions"])

    def test_outstanding_and_pending_are_distinct(self):
        rows = [sale(), take(pool=["sold"])]
        r = reconcile(rows, [])
        self.assertEqual(r["pending"][0]["amount"], 10)
        self.assertEqual(r["scopes"][0]["sales"]["sold"]["open"], 0)
        self.assertFalse(reconcile(rows, [wallet()])["pending"])

    def test_boundary_netting_and_internal_deposit(self):
        events = [
            sale(),
            take(t=15, pool=["sold"]),
            e("trade", "exchange", 12, flows={X: -28, C: 2}, category="trade"),
            e(
                "d",
                "transfer",
                16,
                currency=X,
                amount=10,
                **{"from": "bag", "to": "stash"},
            ),
        ]
        out = reconcile(events, [wallet(-18), wallet(0, 25, 15)])
        self.assertEqual(len(out["wallet"]), 1)
        self.assertEqual(out["wallet"][0]["residual"], 0)
        self.assertEqual(out["wallet"][0]["links"], {"trade": -28, "paid": 10})
        self.assertEqual(out["pending"][0]["asset"], C)

    def test_unexplained_remains_unclassified(self):
        out = reconcile([sale(), take(pool=["sold"])], [wallet(-18)])
        self.assertEqual(out["wallet"][0]["residual"], -28)
        self.assertFalse(any(r["kind"] == "spend" for r in out["ledger"]))

    def test_overlap_rejected(self):
        with self.assertRaises(ValueError):
            reconcile([], [wallet(), wallet(4, 20, 14)])

    def test_no_quote_or_wrong_unit(self):
        a = {X: 0.01, C: 0.12}
        b = {X: 0.01, C: 0.16}
        mark = bridge({X: 7, C: 2}, {X: 17, C: 4}, a, b, {C: 1})
        self.assertAlmostEqual(mark["quantity_ex"], 26)
        self.assertAlmostEqual(mark["revaluation_ex"], 8)
        self.assertAlmostEqual(mark["opening_ex"], 16)
        self.assertAlmostEqual(mark["balance_ex"], 81)
        self.assertIsNone(bridge({}, {C: 1}, a, {X: 1}, {})["quantity_ex"])

    def test_first_discovery_and_same_total(self):
        amounts = [
            (1, {X: 5}, None, {}, "Inventory"),
            (2, {X: 17}, None, {X: 12}, "Inventory"),
            (3, {X: 17}, None, {}, "Inventory"),
        ]
        obs = list(wallet_intervals(S, dict(start=1, seen=4), amounts, {X}))
        self.assertEqual([r["delta"] for r in obs], [0, 0])
        self.assertEqual(obs[0]["opening"], 12)

    def test_partial_tab_does_not_close_unrelated_payment_interval(self):
        audit = dict(
            stash={"Essence": 1},
            bag={},
            coverage=dict(panel="essence", confirmed=["Essence"]),
        )
        amounts = [
            (1, {X: 4}, None, {}, "Inventory"),
            (11, {X: 4, "Essence": 1}, audit, {}, "Inventory"),
            (16, {X: 14, "Essence": 1}, None, {}, "Inventory"),
        ]
        observations = wallet_intervals(S, dict(start=1, seen=20), amounts, {X})
        rows = reconcile([take()], observations)["wallet"]
        self.assertEqual(
            [(r["start"], r["t"], r["residual"]) for r in rows if r["asset"] == X],
            [(1, 16, 0)],
        )

    def test_residuals_do_not_cancel_in_score(self):
        a = dict(occurrence="1", currency=X, amount=3)
        b = dict(a, occurrence="2")
        self.assertEqual(
            score([a, a], [a, b]),
            dict(matched=1, missed=1, false_positives=1, duplicate_credits=1),
        )

    def test_restart_and_audited_review_without_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            held = sale(status="review")
            with closing(Shadow(tmp, "shared", "l")) as s:
                self.assertEqual(s.accept([held, held, take(pool=["sold"])]), 2)
                self.assertTrue(s.flush(observed=[wallet()])["exceptions"])
                self.assertIsNone(s.flush())
            with closing(Shadow(tmp, "shared", "l")) as s:
                self.assertEqual(s.accept([held]), 0)
                s.decide(held, "accept", "Legible source crop", 5.25)
                good = s.flush(observed=[wallet()])
                self.assertFalse(good["exceptions"])
                self.assertEqual(good["review_seconds"], 5.25)
                self.assertEqual(
                    s.db.execute("select count(*) from input").fetchone()[0], 2
                )
                self.assertEqual(len(list((Path(tmp) / "runs").glob("*.json"))), 2)
                self.assertTrue(
                    json.loads((Path(tmp) / "latest.json").read_text())["version"]
                )
            with self.assertRaises(ValueError):
                Shadow(tmp, "other", "l")


class InputTests(unittest.TestCase):
    def test_gaps_are_grouped_only_for_display_and_block_inference(self):
        anchor = e("view", "merchant_empty", 2, full_tab=True)
        gaps = [e(k, "gap", t, evidence={"last": 3}) for k, t in (("a", 1), ("b", 1.5))]
        x = take(continuous_from="view") | {
            "merchant_before": {X: 10},
            "merchant_after": {X: 0},
        }
        result = post([*gaps, anchor, sale(), x])
        self.assertEqual(result["review_groups"][0]["ids"], ["a", "b"])
        self.assertEqual(len(result["exceptions"]), 3)
        self.assertEqual(result["ledger"][-1]["links"], {})
        self.assertEqual(result["ledger"][-1]["proposed_only"], {"sold": 10})

    def test_empty_anchor_retires_older_sales_without_posting_cash(self):
        result = post([sale(), e("empty", "merchant_empty", 8, full_tab=True), take()])
        self.assertEqual(result["scopes"][0]["sales"]["sold"]["unresolved"], 10)
        self.assertEqual(result["ledger"][1]["flows"], {})
        self.assertEqual(result["ledger"][2]["candidates"], [])

    def test_ambiguous_paid_cannot_settle_again(self):
        r = post(
            [
                sale(),
                take(full_tab=True)
                | {"merchant_before": {X: 10}, "merchant_after": {X: 0}},
                take("next", t=20, pool=["sold"]),
            ]
        )
        self.assertEqual(r["scopes"][0]["sales"]["sold"]["unresolved"], 10)
        self.assertEqual(r["ledger"][-1]["unassigned"], {X: 10})

    def test_export_retries_and_source_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir()
            path = inbox / "first.jsonl"
            row = sale(evidence={"stream": "live/s"})
            path.write_text(json.dumps(row))
            with closing(Shadow(tmp, "shared", "l")) as s:
                self.assertEqual(s.catch_up(inbox), 1)
                self.assertEqual(s.receive(path), 0)
                with self.assertRaises(ValueError):
                    s.accept([sale("other", evidence={"stream": "recovery/1"})])
                with self.assertRaises(ValueError):
                    s.accept([sale("other")])
                path.write_text(json.dumps(sale(n=7)))
                with self.assertRaises(ValueError):
                    s.receive(path)
                self.assertEqual(len(s.inputs()[0]), 1)

    def test_read_only_pending_restart_and_finish(self):
        def derive(context, rows, cadence):
            return [
                e(
                    r["id"],
                    r["kind"],
                    r["t"],
                    evidence={"reason": r.get("reason")},
                    item="Stone",
                    units=1,
                    amount=10,
                    currency=X,
                )
                for r in rows
            ]

        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "capture.db"
            with closing(sqlite3.connect(archive)) as db, closing(
                Shadow(tmp, "shared", "l")
            ) as shadow:
                db.executescript(
                    "CREATE TABLE input(id TEXT,stream TEXT,t REAL); CREATE TABLE fact(id TEXT,body TEXT);"
                    "INSERT INTO input VALUES ('item','live/s',5),('other','live/other',4);"
                )
                with closing(LiveFeed(archive, "s", shadow, derive)) as feed:
                    self.assertTrue(feed.refresh())
                    self.assertFalse(feed.refresh())
                    self.assertEqual(len(feed.preview([])["exceptions"]), 1)
                    with self.assertRaises(sqlite3.OperationalError):
                        feed.db.execute("DELETE FROM fact")
                    self.assertIsNone(feed.finish(producer_closed=True))
                    self.assertEqual(shadow.inputs()[0], [])
                    with db:
                        db.execute(
                            "INSERT INTO fact VALUES ('item',?)",
                            (
                                json.dumps(
                                    dict(id="item", stream="live/s", t=5, kind="sale")
                                ),
                            ),
                        )
                    self.assertEqual(len(feed.preview([])["ledger"]), 1)
                    self.assertEqual(len(feed.preview([])["ledger"]), 1)
                with closing(LiveFeed(archive, "s", shadow, derive)) as feed:
                    with self.assertRaises(ValueError):
                        feed.finish(producer_closed=False)
                    self.assertEqual(feed.finish(producer_closed=True), 1)
                self.assertEqual(len(shadow.inputs()[0]), 1)
                with closing(LiveFeed(archive, "s", shadow, derive)) as retry:
                    self.assertEqual(retry.finish(producer_closed=True), 0)
                caught = catch_up_closed(
                    archive, shadow, ["other", "missing", "s"], derive=derive
                )
                self.assertEqual(
                    caught,
                    dict(imported={}, deferred=["other", "missing"], conflicts={}),
                )
                with self.assertRaisesRegex(ValueError, "changed finalized"):
                    shadow.accept(
                        [sale("different", evidence={"stream": "live/s"})],
                        seal=("s", "live/s"),
                    )
                self.assertEqual(len(shadow.inputs()[0]), 1)
                self.assertEqual(
                    db.execute("select count(*) from input").fetchone()[0], 2
                )

    def test_review_keeps_capture_reason_and_escapes_raw_text(self):
        gap = e("x", "gap", 1, evidence={"reason": "unreadable </script><script>"})
        r = reconcile([gap], [])
        self.assertTrue(r["exceptions"][0]["reason"].startswith("unreadable"))
        self.assertNotIn("unreadable </script>", render(r))


if __name__ == "__main__":
    unittest.main()
