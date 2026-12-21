"""Offline invariants. No production folders, processes, pixels or wallet required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import numpy as np

from merchant_capture.events import derive
from merchant_capture.live import Probe
from merchant_capture.store import Archive
from merchant_capture.vision import parse, rows_from_lines
from merchant_capture.worker import plan

SCOPE = dict(account="test", league="league", session="s")
EX, DIV = "Exalted Orb", "Divine Orb"


def notice(t, *prices, side=1881):
    rows = [
        dict(
            side=side,
            y=600 + i * 30,
            read=parse(f"Your Knife has sold for {p}x Exalted Orb.")
            if p is not None
            else None,
        )
        for i, p in enumerate(prices)
    ]
    return dict(kind="notice", t=t, id=str(t), rows=rows)


def balance(t, merchant, bag, weak=False):
    items = []
    for side, counts in (("merchant", merchant), ("bag", bag)):
        for i, (name, n) in enumerate(counts.items()):
            if n:
                items.append(
                    dict(
                        side=side,
                        slot=i,
                        name=name,
                        n=n,
                        reason="digits" if weak else None,
                    )
                )
    return dict(
        t=t,
        id=str(t),
        kind="balance",
        visible=True,
        controls={"bag": 0.95},
        items=items,
        problems=[],
    )


def stable(t, *values, **kwargs):
    return [balance(t + dt, *values, **kwargs) for dt in (0, 0.2)]


class NoticeTests(unittest.TestCase):
    def test_price_and_quantity_are_not_multiplied(self):
        p = parse("Your 25x Orb of Chance have sold for 1,160x # Exalted Orb.")
        self.assertEqual((p["quantity"], p["price"], p["currency"]), (25, 1160, EX))
        self.assertFalse(parse("Your Item has sold for 0x Divine Orb."))
        self.assertFalse(parse("Your Item has sold for 5x Unknown Orb."))
        self.assertFalse(parse("Your Waystone (Tier ?) has sold for 6x Exalted Orb."))

    def test_wrap_respects_row_boundary(self):
        pixels = np.zeros((110, 562), np.uint8)
        lines = [
            (22, "Your Long Named Gloves has sold for 5x Exalted"),
            (44, "Orb."),
            (84, "Your Knife has sold for 1x Divine Orb."),
        ]
        rows = rows_from_lines(pixels, 1881, [500, 528], lines, top=444)
        self.assertEqual([r["read"]["currency"] for r in rows], [EX, DIV])
        self.assertFalse(
            rows_from_lines(pixels, 1881, [500, 528], lines[::2], top=444)[0]["read"]
        )

    def test_disappearance_and_identical_sales(self):
        seq = [
            notice(1, 3),
            notice(1.3, 3, 3),
            notice(1.6, 3, 3, side=1220),
            notice(2),
            notice(2.6),
            notice(3, 3),
            notice(3.5, 3),
        ]
        out = derive(SCOPE, seq)
        self.assertEqual(len(out), 3)
        self.assertEqual(len({row["id"] for row in out}), 3)
        self.assertTrue(all(x["status"] == "clear" for x in out))
        self.assertEqual(out, derive(SCOPE, list(reversed(seq)) + seq))

    def test_scroll_and_occlusion(self):
        seq = [
            notice(1, 1, 2),
            notice(1.3, 1, 2),
            notice(1.6, 2, 3),
            notice(1.9, None, 3),
            notice(2.2, 2, 3),
        ]
        self.assertEqual([r["amount"] for r in derive(SCOPE, seq)], [1, 2, 3])

    def test_transient_loss_does_not_create_sale(self):
        seq = [notice(1, 1, 1), notice(1.2, 1), notice(1.4, 1, 1), notice(1.6, 1, 1)]
        result = derive(SCOPE, seq)
        self.assertEqual(len(result), 2)
        self.assertEqual({x["status"] for x in result}, {"review"})

    def test_unreadable_missing_and_gaps(self):
        self.assertEqual(derive(SCOPE, [notice(1, None)])[0]["kind"], "gap")
        self.assertEqual(derive(SCOPE, [notice(1, 7)] * 10)[0]["status"], "review")
        self.assertFalse(derive(SCOPE, [notice(1), notice(2)]))
        self.assertTrue(
            all(
                r["status"] == "review"
                for r in derive(
                    SCOPE, [notice(1, 5), notice(1.25, 5), notice(6, 5), notice(6.5, 5)]
                )
            )
        )
        with self.assertRaises(ValueError):
            derive(SCOPE, [notice(1, 3), notice(1, 4)])

    def test_idle_probe_never_requests_full_image(self):
        refs = {"close": np.arange(22 * 23, dtype=np.uint8).reshape(22, 23)}
        out = []

        def grab(x, y, w, h):
            self.assertLess(w, 60)
            return np.zeros((h, w, 4), np.uint8)

        p = Probe(refs, lambda *a, **k: out.append((a, k)) or True)
        for t in range(100):
            p.poll(t * 0.25, True, None, grab)
        p.poll(26, False, None, None)
        p.flush(27)
        self.assertEqual([args[1] for args, _ in out], ["notice", "notice", "gap"])

    def test_no_input_when_away_and_overflow(self):
        out = []

        def sink(*a, **k):
            out.append((a, k))
            return len(out) > 1

        p = Probe({}, sink)
        grab = Mock()
        p.poll(1, False, None, grab)
        p.flush(2)
        p.emit(3, "notice")
        grab.assert_not_called()
        self.assertEqual(out[1][1]["reason"], "queue full")


class CollectionTests(unittest.TestCase):
    def test_two_partial_mixed_withdrawals_and_opening_inventory(self):
        before = stable(1, {EX: 20, DIV: 3}, {EX: 5})
        middle = stable(2, {EX: 9, DIV: 2}, {EX: 16, DIV: 1})
        end = stable(3, {DIV: 2}, {EX: 25, DIV: 1})
        result = derive(SCOPE, before + middle + end)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["bag_before"], {EX: 5, DIV: 0})
        self.assertEqual(result[1]["merchant_after"], {EX: 0})
        self.assertEqual(result[1]["bag_after"], {EX: 25})
        self.assertTrue(all(x["status"] == "clear" for x in result))
        self.assertTrue(set(result[0]["proof"]).isdisjoint(result[1]["proof"]))
        self.assertNotIn("allocations", result[0])

    def test_inconsistent_change_is_held(self):
        before = stable(1, {EX: 15}, {EX: 3})
        for after in [
            stable(2, {}, {EX: 17}),
            stable(2, {}, {EX: 18}, weak=True),
            stable(2, {}, {EX: 18, DIV: 1}),
            [balance(2, {}, {EX: 18})],
        ]:
            result = derive(SCOPE, before + after)
            self.assertTrue(result)
            self.assertTrue(all(x["status"] == "review" for x in result))
        self.assertFalse(derive(SCOPE, before))

    def test_inventory_missing_cannot_mean_zero(self):
        before = stable(1, {EX: 2}, {})
        for frame in before:
            frame["controls"]["bag"] = 0.1
        self.assertFalse(
            any(
                x["status"] == "clear"
                for x in derive(SCOPE, before + stable(2, {}, {EX: 2}))
            )
        )

    def test_partial_cannot_confirm_a_collection(self):
        rows = stable(1, {EX: 2}, {}) + stable(2, {}, {EX: 2})
        for f in rows:
            f.update(native=True, native_bag=None, positive_only={EX: 2})
        self.assertEqual(derive(SCOPE, rows)[0]["status"], "review")
        for f in rows:
            f["native_bag"] = {EX: 2} if f["t"] >= 2 else {}
        self.assertEqual(derive(SCOPE, rows)[0]["status"], "clear")
        rows[-1]["native_bag"][DIV] = 1
        self.assertEqual(derive(SCOPE, rows)[0]["status"], "review")

    def test_unchanged_stack_layout_with_cover(self):
        before = stable(1, {EX: 2}, {})
        for frame in before:
            frame["items"].append(dict(side="merchant", slot=9, reason="unclassified"))
            frame["problems"] = ["merchant 9: unclassified"]
        self.assertEqual(
            derive(SCOPE, before + stable(2, {}, {EX: 2}))[0]["status"], "review"
        )


class RecoveryTests(unittest.TestCase):
    def test_lossless_delta_after_restart(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            s = Archive(path)
            im = np.random.default_rng(1).integers(
                256, size=(100, 100, 3), dtype=np.uint8
            )
            other = im.copy()
            other[:2] = 0
            with s.db:
                s.add("stream", 1, "balance", im, native=True)
                key = s.add("stream", 2, "balance", other, native=True)
            s.close()
            s = Archive(path)
            row, blob = s.db.execute(
                "SELECT meta,image FROM input WHERE id=?", (key,)
            ).fetchone()
            self.assertIn("xor_against", row)
            np.testing.assert_array_equal(s.pixels(json.loads(row), blob), other)
            self.assertEqual(key, s.add("stream", 2, "balance", other, native=True))
            with self.assertRaises(ValueError):
                s.add("stream", 2, "balance", im, native=True)
            s.close()

    def test_missing_ocr_engine_preserves_original(self):
        with TemporaryDirectory() as tmp:
            s = Archive(Path(tmp) / "db")
            with s.db:
                s.add(
                    "a", 1, "notice", np.zeros((75, 562), np.uint8), side=1881, ys=[740]
                )
            with patch("merchant_capture.store.read_notice", side_effect=OSError):
                self.assertEqual(s.recognize(None, "missing"), 1)
            self.assertEqual(list(s.events("a", SCOPE))[0]["kind"], "gap")
            self.assertGreater(
                s.db.execute("SELECT length(image) FROM input").fetchone()[0], 0
            )
            s.close()

    def test_duplicate_windows_are_one_job(self):
        jobs = plan(
            dict(start=100, duration=60),
            [dict(start=101, stop=103, panel="merchant")],
            [(2, True, True), (3, True, True)],
        )
        self.assertEqual(
            jobs, [("balance", 0), ("balance", 1), ("notice", 0), ("notice", 1)]
        )

    def test_pending_recovery_and_idempotent_inputs(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "private.sqlite3"
            s = Archive(path)
            with s.db:
                s.add("a", 1, "notice")
                s.add("a", 1, "notice")
                s.add("b", 1, "notice")
            self.assertEqual(list(s.events("a", SCOPE))[0]["kind"], "gap")
            s.close()
            s = Archive(path)
            self.assertEqual(s.recognize(None, None, 5), 2)
            self.assertEqual(s.recognize(None, None), 0)
            self.assertEqual(list(s.events("a", SCOPE)), [])
            dest = Path(tmp) / "observations.jsonl"
            s.export("a", SCOPE, dest)
            with self.assertRaises(FileExistsError):
                s.export("a", SCOPE, dest)
            s.close()

    def test_budget_failure_is_evidence(self):
        with TemporaryDirectory() as tmp:
            s = Archive(Path(tmp) / "db", budget=1)
            with s.db:
                s.add("a", 1, "balance", np.zeros((100, 100), np.uint8))
            s.recognize(None, None)
            self.assertEqual(
                list(s.events("a", SCOPE))[0]["evidence"]["reason"],
                "pixel budget reached",
            )
            s.close()


class PartialBagTests(unittest.TestCase):
    def test_unrelated_failed_stack_and_reset(self):
        from currency_status import CurrencyFeed
        from currency_tab import Reader
        from types import SimpleNamespace

        r = Reader()
        feed = CurrencyFeed("fixture", buffer=bytearray(CurrencyFeed.SIZE))
        with patch.object(
            r,
            "_scan",
            return_value=SimpleNamespace(
                warnings=("unrelated slot",), bag={EX: 5, DIV: 0}
            ),
        ):
            for i in range(3):
                self.assertIsNone(r.read_bag(None))
                feed.publish(None, "Bag unclear", None, sightings=r.sightings)
                self.assertIsNone(feed.fresh_bag(0))
                self.assertIsNone(feed.read()["total"])
                self.assertEqual(feed.fresh_items(0), {EX: 5} if i == 2 else {})
        with patch.object(r, "_scan", return_value=None):
            self.assertIsNone(r.read_bag(None))
            self.assertEqual(r.sightings, {})
        feed.publish(None, "Away", None, sightings=r.sightings)
        self.assertFalse(feed.fresh_items(0))

    def test_new_opening_and_disagreement(self):
        from currency_status import CurrencyFeed

        feed = CurrencyFeed("fixture", buffer=bytearray(CurrencyFeed.SIZE))
        for t, n in ((1, 1), (1.2, 2), (1.4, 2), (1.6, 2)):
            with patch("currency_status.time.monotonic", return_value=t):
                feed.publish(None, "Bag unclear", None, sightings={EX: n})
                self.assertEqual(feed.fresh_items(0), {EX: 2} if t == 1.6 else {})
                self.assertFalse(feed.fresh_items(1.3))
        with patch("currency_status.time.monotonic", return_value=5):
            self.assertFalse(feed.fresh_items(0))
