"""Synthetic research fixtures. No exchange, desktop, wallet or archive required."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

import market_reliability as risk
import market_validation as validation
from archive_wire import save
from market_evidence import ANCHORS
from market_signals import HUBS
from portfolio import levels


def order(give="X", take="Y", offered=10, requested=49):
    return dict(give=give, take=take, offered=offered, requested=requested)


def depth():
    return levels(
        {
            "Y": {
                "X": dict(
                    available_trades=[(1 / 6, 100)], competing_trades=[(1 / 5, 20), (1 / 5, 30), (1 / 4, 80)]
                )
            }
        }
    )


class QuoteTest(unittest.TestCase):
    def test_one_level_margin_is_directional_and_skips_ties(self):
        # A visible price level gives way to the next distinct price.
        books = {("D", "C"): [(127, 5, 600), (25, 1, 60)],
                 ("C", "X"): [(5, 8, 55), (100, 167, 6)],
                 ("X", "D"): [(1, 13, 3), (1, 13, 5), (1, 20, 24)]}
        row = risk.depth_sensitivity(["D", "C", "X"], books)
        self.assertEqual(row["sensitive_leg"], ("X", "D"))
        self.assertAlmostEqual(row["worst_margin"], -0.20625)
        self.assertTrue(row["loses_edge"])
        self.assertEqual(row, risk.depth_sensitivity(["X", "D", "C"], books))
        self.assertIn("unknown", risk.depth_sensitivity(["D", "X", "C"], books))
        books["X", "D"][-1] = (1, 14, 24)
        self.assertFalse(risk.depth_sensitivity(["D", "C", "X"], books)["loses_edge"])
        books["X", "D"].pop()
        unknown = risk.depth_sensitivity(["D", "C", "X"], books)
        self.assertGreater(unknown["top_margin"], 0)
        self.assertEqual(unknown["missing"], [("X", "D")])
        self.assertNotIn("loses_edge", unknown)

    def test_reverse_stock_and_price_ties(self):
        row = risk.inspect_order(order(), depth())
        self.assertEqual(row["qualifying_shown"], [50, 50])
        self.assertEqual(row["top_stock"], 50)
        self.assertEqual(row["assessment"], "visible_cover")
        self.assertEqual(row["sweep_without_best"], 40)
        self.assertEqual(row["shortfall_without_best"], 9)
        self.assertEqual(row["next_rate"], 4)
        reverse = risk.inspect_order(order("Y", "X", 60, 10), depth())
        self.assertEqual(reverse["qualifying_shown"], [0, 100])
        self.assertEqual(reverse["assessment"], "rounding_sensitive")
        self.assertEqual(reverse["sweep_without_best"], 0)

    def test_weighted_average_and_cheaper_supply(self):
        sweep = risk.inspect_order(order(offered=20, requested=90), depth())
        self.assertEqual(sweep["assessment"], "below_limit_needed")
        self.assertEqual(sweep["sweep"], 90)
        resting = risk.inspect_order(order(requested=70), depth())
        self.assertEqual(resting["assessment"], "sweep_short")
        self.assertEqual(resting["cheaper_shown"], 100)
        self.assertEqual(resting["qualifying_shown"], [0, 0])

    def test_stock_does_not_override_engine_rounding(self):
        book = depth()
        book["X", "Y"] = [(5, 1, 18), (5, 1, 32), (4, 1, 80)]
        row = risk.inspect_order(order(), book)
        self.assertEqual(row["qualifying_shown"], [50, 50])
        self.assertEqual(row["sweep"], 48)
        self.assertEqual(row["assessment"], "sweep_short")

    def test_age_repeat_unknown_and_ordering(self):
        book = depth()
        times = {edge: 11 for edge in book}
        rows = risk.review([order(), order(), order("Z")], book, times, 13)["legs"]
        self.assertEqual([r["unknown"] for r in rows], ["shared pool", "shared pool", "missing book or time"])
        alt = order("Y", "X", 60, 10)
        result = risk.review([alt, order()], book, times, 13)
        self.assertEqual(result["inspect_first"], [1, 0])
        self.assertEqual(result["legs"][1]["age_s"], 2)
        with self.assertRaises(ValueError):
            risk.review([alt], book, times, 10)
        with self.assertRaises(ValueError):
            risk.inspect_order(order(requested=0), book)
        with self.assertRaises(ValueError):
            risk.inspect_order(order(), {**book, ("Y", "X"): [(1, 4, 10)]})

    def test_unchanged_preview_requires_identity_and_own_clock(self):
        candidate = dict(legs=[["X", "Y"]])
        old = dict(mode="discovery", candidates=[candidate], previews=[[order()]])
        discovery = dict(plan=old, scan_id=3, session="desk-a", timestamp="2026-01-01T00:01:00Z")
        refresh = dict(plan=dict(mode="refresh", selected=candidate), scan_id=4, session="desk-a")
        self.assertEqual(validation.original_preview(discovery, refresh), [order()])
        for change in [dict(session="desk-b"), dict(scan_id=5), dict(plan=dict(selected={"other": 1}))]:
            self.assertIsNone(validation.original_preview(discovery, {**refresh, **change}))
        rows = pd.DataFrame([dict(currency_have="Y", currency_want="X", timestamp_utc="2026-01-01 00:00:48")])
        book = {"Y": {"X": dict(available_trades=[(1 / 6, 100)], competing_trades=[(1 / 5, 70)])}}
        self.assertEqual(validation.exposure(discovery, book, rows)[0]["legs"][0]["age_s"], 12)
        refresh.update(timestamp="2026-01-01T00:01:05Z", best_loop=dict(orders=[order(requested=45)]))
        refresh["plan"]["candidates"] = [candidate]
        self.assertEqual(validation.exposure(refresh, book, rows)[0]["legs"][0]["requested"], 45)
        previous = validation.original_preview(discovery, refresh)
        leg = validation.exposure(refresh, book, rows, original=previous)[0]["legs"][0]
        self.assertEqual((leg["requested"], leg["age_s"]), (49, 17))
        with self.assertRaises(ValueError):
            validation.exposure(discovery, book, pd.concat([rows, rows.assign(timestamp_utc="2026-01-01")]))
        candidate["legs"] = [["Y", "X"]]
        with self.assertRaises(ValueError):
            validation.exposure(discovery, book, rows)

    def test_audit_preserves_missing_decisions_and_unmatched_manual_scans(self):
        with TemporaryDirectory() as tmp:
            profile = Path(tmp)
            folder = profile / "live" / "plans"
            folder.mkdir(parents=True)
            save(folder.parent / "last_processed.json", dict(last_processed_id=2))
            for scan in (1, 2, 3):
                save(
                    folder / f"desk-a-{scan}.json",
                    dict(scan_id=scan, session="desk-a", request=dict(mode="discovery", pairs=[["X", "Y"]])),
                )
            save(
                folder / "desk-a-2.result.json",
                dict(timestamp="2026-01-01T00:00:00Z", plan=dict(mode="discovery")),
            )
            sample = dict(first=1, completed=14, candidates=[])
            with (
                patch.object(validation, "verify_league", return_value={}),
                patch.object(
                    validation.pd, "read_csv", return_value=pd.DataFrame(columns=["scan_id", "row_num"])
                ),
                patch.object(validation.trade_log, "history", return_value=[]),
                patch.object(validation, "exposure", return_value=[]),
                patch.object(validation, "evidence", return_value=(sample, None, None, {})),
            ):
                missing, manual, pending = validation.audit(profile, profile)
            self.assertIn("unobserved", missing)
            self.assertIn("unobserved", pending)
            self.assertNotIn("alert", missing)
            self.assertIsNone(manual["forecast"])
            self.assertFalse(manual["alert"])

    def test_rotation_keeps_control_and_research_only_names(self):
        d, e, _ = ANCHORS
        names = dict(x="X", y="Y", z="Z", u="Ambiguous", v="Ambiguous")
        board = dict(
            network=dict(names=names, prices={}),
            rows=[
                dict(a=HUBS[0], b=HUBS[1], name=name, item=code, priority=0, hours=24, flow=30)
                for code, name in names.items()
            ],
        )
        sample = dict(scan=5, signals=[dict(route=[e, "X", d], witness=None)])
        supported = {*ANCHORS, "X", "Y", "Control"}
        fresh, gap, tested = validation.rotations(board, [sample], supported, "Control")
        self.assertEqual(fresh["item"], "Y")
        self.assertNotIn("draft", gap)
        self.assertEqual(tested["observed_scans"], [5])
        self.assertEqual(tested["sized_scans"], [])
        self.assertEqual(len(fresh["draft"]["pairs"]), 8)
        self.assertTrue(validation.basket(["Control"]) <= set(fresh["draft"]["pairs"]))
        with self.assertRaises(ValueError):
            validation.rotations(board, [sample], supported, "Z")
