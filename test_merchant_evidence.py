"""Offline paired observation checks. All grids, database rows and callbacks are synthetic."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cv2 as cv
import numpy as np

from earnings import post
from merchant_capture import evidence, live
from merchant_capture.balances import Reader
from merchant_capture.events import derive
from merchant_capture.store import Archive
from test_merchant_capture import EX, DIV, SCOPE, balance, notice


def frame(t, source, bag, *, opening=1, stream="live/run"):
    row = balance(t, {EX: source}, {EX: bag})
    row.update(
        stream=stream, opening=opening, native=True, native_bag={EX: bag} if bag else {}
    )
    return row


def paid():
    return [frame(1, 7, 3), frame(1.2, 7, 3), frame(1.4, 0, 10), frame(1.6, 0, 10)]


def transfers(rows):
    return [e for e in post(derive(SCOPE, rows))["ledger"] if e["kind"] == "collection"]


class ReviewTests(unittest.TestCase):
    def test_clear_prior_proceeds_and_duplicates_never_create_income(self):
        rows = paid()
        seen = rows + list(reversed(rows))
        self.assertEqual(len(list(evidence.comparisons(seen))), 1)
        (payment,) = transfers(seen)
        self.assertEqual(payment["flows"], {EX: 7})
        self.assertEqual(payment["revenue"], {})
        self.assertFalse(payment["links"])
        self.assertEqual(len(transfers(rows[:2] + rows[2:] * 3)), 1)
        with self.assertRaises(ValueError):
            list(evidence.history(rows + [frame(1, 8, 3)]))

    def test_late_second_read_and_single_opener_survive_as_evidence_only(self):
        for rows in (paid()[:3] + [frame(2.025, 0, 10)], paid()[1:]):
            for f in rows:
                f.update(native_bag=None, problems=["incomplete native inventory"])
                f["items"].append(dict(side="bag", slot=16, reason="unclassified"))
            old, new, asset, decrease, why = next(evidence.comparisons(rows))
            self.assertEqual((asset, decrease, why), (EX, 7, "matching visible change"))
            self.assertEqual((old.frame["t"], new.frame["t"]), (1.2, 1.4))
            self.assertIsNone(old.bag)
            self.assertEqual(old.earnings, {EX: 7})
            self.assertEqual(new.earnings, {})
            self.assertFalse(transfers(rows))

    def test_missing_opening_weak_bag_and_no_change(self):
        rows = paid()[2:] + [frame(2, 0, 10)]
        for f in rows:
            f["items"][0]["reason"] = "digits"
            f["native_bag"] = None
            f["problems"].append("incomplete native inventory")
        for views in (rows, paid()[:2], [frame(1, 0, 0), frame(1.3, 0, 0)]):
            self.assertFalse(list(evidence.comparisons(views)))
            self.assertFalse(transfers(views))
        self.assertIsNone(next(evidence.history(rows))[0].bag)

    def test_affected_bag_and_conflicting_amounts(self):
        for problem, expected in [
            ("hidden", "bag unavailable"),
            ("digits", "bag cell unresolved"),
            ("native", "conflicting native change"),
            ("one-sided", "conflicting native total"),
            ("cell", "conflicting native cell"),
            ("other-slot", "bag cell unresolved"),
            ("lower-bound", "native evidence exceeds visible total"),
            ("delta", "different visible change"),
        ]:
            rows = paid()
            if problem == "one-sided":
                rows[1]["native_bag"] = {EX: 4}
            for f in rows[2:]:
                f["native_bag"] = None
                if problem == "native":
                    f["native_bag"] = {EX: 11}
                if problem == "digits":
                    f["items"][0]["reason"] = "digits"
                if problem == "hidden":
                    f["controls"]["bag"] = 0
                if problem == "cell":
                    f["bag_cells"] = [dict(row=1, column=1, item=DIV, quantity=10)]
                if problem == "other-slot":
                    f["bag_cells"] = [dict(row=1, column=2, item=EX, quantity=1)]
                if problem == "lower-bound":
                    f["positive_only"] = {EX: 11}
                if problem == "delta":
                    f["items"][0]["n"] = 9
            self.assertEqual(next(evidence.comparisons(rows))[-1], expected)
            self.assertFalse(transfers(rows))

    def test_other_earnings_digits_are_independent_but_weak_identity_is_not(self):
        for asset, issue, expected in (
            (DIV, "digits", 1),
            (EX, "digits", 0),
            (DIV, "icon", 0),
            (None, "dark or covered", 0),
        ):
            rows = paid()[:3]
            rows[-1]["items"].append(
                dict(side="merchant", slot=3, name=asset, reason=issue)
            )
            self.assertIsNone(next(evidence.history(rows))[-1].earnings)
            self.assertEqual(len(list(evidence.comparisons(rows))), expected)
            self.assertFalse(transfers(rows))

    def test_uncertain_page_does_not_erase_stacks_or_last_independent_reads(self):
        a, b = paid()[:2]
        b["items"].append(
            dict(side="merchant", slot=20, name=DIV, n=2, reason="digits")
        )
        c = frame(2, 0, 8, stream="live/resume")
        last = evidence.last_observed([a, b, c])
        self.assertEqual(last["live/run", "earnings"].frame["id"], a["id"])
        bag = last["live/run", "bag"]
        self.assertEqual(bag.frame["id"], b["id"])
        self.assertIsNone(bag.earnings)
        self.assertEqual(bag.frame["items"][0]["n"], 7)
        self.assertEqual(last["live/resume", "bag"].bag, {EX: 8})
        self.assertFalse(list(evidence.comparisons([a, b, c])))

    def test_tab_swap_gap_and_resume_do_not_bridge(self):
        for boundary in ("opening", "hidden", "stream", "gap"):
            rows = paid()
            if boundary in ("opening", "stream"):
                for f in rows[2:]:
                    f[boundary] = "other"
            else:
                rows.insert(
                    2,
                    dict(
                        id="break",
                        kind="gap" if boundary == "gap" else "balance",
                        t=1.3,
                        visible=False,
                        reason="away",
                    ),
                )
            self.assertEqual(len(list(evidence.history(rows))), 2)
            self.assertFalse(list(evidence.comparisons(rows)))
            self.assertFalse(transfers(rows))
        # A Shop change does not split independently visible notification rows.
        rows = paid()
        for f in rows[2:]:
            f["opening"] = 1.4
        result = derive(SCOPE, rows + [notice(1.1, 7), notice(1.5, 7)])
        self.assertEqual([e["kind"] for e in result], ["sale"])

    def test_bag_exception_does_not_destroy_page_or_reuse_stale_native_cells(self):
        reader = object.__new__(Reader)
        reader.read = lambda _: frame(2, 7, 3)
        reader.native_reader = Mock()
        reader.native_reader.cells = [dict(item=EX, quantity=3, row=1, column=1)]
        reader.native_reader.sightings = {EX: 3}
        reader.native_reader.read_bag.side_effect = [None, RuntimeError("private-path")]
        im = np.zeros((1462, 880, 3), np.uint8)
        first = reader.native(im)
        self.assertEqual(first["bag_cells"][0]["quantity"], 3)
        second = reader.native(im)
        self.assertEqual(second["positive_only"], {})
        self.assertFalse(second["bag_cells"])
        self.assertNotIn("private-path", str(second))
        self.assertEqual(second["bag_error"], "RuntimeError")
        self.assertEqual(next(evidence.history([second]))[0].earnings, {EX: 7})
        with TemporaryDirectory() as tmp, closing(
            Archive(Path(tmp) / "error.db")
        ) as db:
            with db.db:
                db.add("live/run", 1, "balance", im, native=True)
            with patch.object(reader, "native", return_value=second):
                self.assertEqual(db.recognize(reader, None), 1)
            self.assertEqual(db.recognition_errors, 1)
            self.assertEqual(
                next(evidence.history(db.observations("live/run")))[0].earnings, {EX: 7}
            )

    def test_restart_keeps_page_and_positive_cells_by_original_id(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.db"
            cells = [dict(item=EX, quantity=3, row=1, column=1)]
            reader = Mock()
            reader.native.return_value = dict(
                visible=True,
                bag_cells=cells,
                items=[dict(side="merchant", slot=1, name=EX, n=7, reason=None)],
                problems=["incomplete native inventory"],
                native_bag=None,
            )
            with closing(Archive(path)) as db, db.db:
                key = db.add(
                    "live/run",
                    1,
                    "balance",
                    np.zeros((6, 6, 3), np.uint8),
                    native=True,
                    opening=1,
                )
            with closing(Archive(path)) as db:
                self.assertFalse(list(evidence.history(db.observations("live/run"))))
                self.assertEqual(db.recognize(reader, None), 1)
            with closing(Archive(path)) as db:
                point = evidence.last_observed(db.observations("live/run"))[
                    "live/run", "earnings"
                ]
                self.assertEqual(point.frame["id"], key)
                self.assertEqual(point.frame["bag_cells"], cells)
                self.assertEqual(point.earnings, {EX: 7})
                self.assertIsNone(point.bag)


class OpeningTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(18)
        self.image = rng.integers(0, 256, (1152, 2550, 3), dtype=np.uint8)
        # Small guard and full panel round their native crop origin differently.
        self.image[:276, :880] = cv.GaussianBlur(self.image[:276, :880], (5, 5), 1)
        hdr = cv.resize(
            live.gray(self.image[:276, :880]), (660, 207), interpolation=cv.INTER_AREA
        )
        refs = dict(
            merchant=hdr[49:88, 260:400],
            earnings=hdr[85:130, 254:489],
            page=hdr[140:207, 280:385],
        )
        self.emitted = []
        self.probe = live.Probe(
            refs, lambda t, k, im, **kw: self.emitted.append((t, k, kw)) or True
        )
        self.calls = []
        self.page = True
        self.swap = False
        fake = patch.object(live, "buttons", return_value=[])
        fake.start()
        self.addCleanup(fake.stop)

    def grab(self, x, y, w, h):
        self.calls.append(w)
        roi = self.image[y : y + h, x : x + w]
        if not self.page or self.swap and w == live.RIGHT:
            roi = roi.copy()
            if w == live.RIGHT:
                roi[187:276, 373:513] = 0
            else:
                roi.fill(0)
        return roi

    def test_inventory_hint_between_notice_polls_and_tab_reopen(self):
        p = self.probe
        p.poll(1, True, None, self.grab)
        p.poll(1.05, True, "inventory", self.grab)
        p.poll(1.07, True, "inventory", self.grab)
        p.poll(1.23, True, "inventory", self.grab)
        self.assertEqual([k for _, k, _ in self.emitted], ["balance", "balance"])
        self.assertEqual(p.attempts, 1)
        self.assertEqual(p.next, 1.5)
        self.page = False
        p.poll(1.42, True, "inventory", self.grab)
        self.page = True
        p.poll(1.6, True, "inventory", self.grab)
        self.assertEqual(
            [x["opening"] for _, k, x in self.emitted if k == "balance"],
            [1.05, 1.05, 1.6],
        )
        self.assertEqual(self.calls.count(live.RIGHT), 3)

    def test_swap_between_header_and_pair_or_focus_loss(self):
        self.swap = True
        self.probe.poll(2, True, "merchant", self.grab)
        self.assertEqual([k for _, k, _ in self.emitted], ["gap"])
        self.assertIsNone(self.probe.opening)
        denied = Mock()
        self.probe.poll(2.2, False, "inventory", denied)
        denied.assert_not_called()
        self.swap = False
        self.probe.poll(2.25, True, "merchant", self.grab)
        self.assertEqual(self.probe.opening, 2.25)

    def test_no_pair_on_wrong_page_and_no_background_work(self):
        self.page = False
        for step in range(50):
            self.probe.poll(1 + step / 100, True, "inventory", self.grab)
        self.assertNotIn(live.RIGHT, self.calls)
        self.assertLessEqual(len(self.calls), 6)  # two strips and up to four guards
        self.calls.clear()
        for step in range(50):
            self.probe.poll(2 + step / 100, True, "exchange", self.grab)
        self.assertEqual(len(self.calls), 2)
