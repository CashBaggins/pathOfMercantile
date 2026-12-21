"""Offline fixtures. No screen access, live captures, or updates to the project profile."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import sqlite3
import tempfile
import unittest

import area_evidence as evidence
from currency_status import CurrencyFeed
import gold_monitor as ui
import inventory_value as iv
import market_search as search
import monitor_data as md
import scan_protocol as protocol

ITEM = "Orb of Annulment"


def span(a, code="A", **values):
    return dict(
        dict(
            a=a,
            b=a + 1,
            code=code,
            scene=code,
            kind="map",
            seed=99,
            panel=None,
            focus="foreground",
            wallet="visible",
        ),
        **values,
    )


def bag(n=0):
    return json.dumps(dict(stash=False, counts={ITEM: n} if n else {}))


def move(**values):
    return dict(
        dict(item=ITEM, t=4, delta=1, div=0.31, area=None, scene=None, seen="Wallet check", confirmed=4),
        **values,
    )


class Locations(unittest.TestCase):
    def setUp(self):
        self.opening = [(0, {}, {}, None)]
        self.spans = [
            span(0, "Home", kind="hideout"),
            span(1, entry=True),
            span(2),
            span(3, "Home", kind="hideout"),
            span(4, "Home", kind="hideout", panel="stash"),
        ]

    def test_item_boundary_projection_never_changes_totals(self):
        initial = move()
        rows = evidence.classify(self.spans, [initial], self.opening)
        self.assertEqual(rows[0]["area"], "A")
        self.assertTrue(rows[0]["inferred"])
        self.assertIsNone(initial["area"])
        self.assertEqual(evidence.summary(rows)["gross"], 0)
        self.assertEqual(md.area_rows(self.spans, [], rows, [], True)[0].div, 0.31)
        self.spans[3]["panel"] = "vendor"
        self.assertIsNone(evidence.classify(self.spans, [initial], self.opening)[0]["area"])
        iv.add_context(self.spans[2], json.dumps({"bag_items": {ITEM: 1}, "seed": 99}))
        projected = evidence.classify(self.spans, [initial], self.opening)
        self.assertEqual(projected[0]["area"], "A")
        self.assertEqual((projected[0]["t"], projected[0]["div"]), (4, 0.31))
        self.assertNotIn("bag", self.spans[2])
        for update in (
            {"login": True},
            {"focus": "background"},
            {"seed": 100},
            {"entry": True},
            {"unreliable": True},
            {"panel": "exchange"},
            {"code": "B"},
            {"a": 2.5},
        ):
            spans = self.spans.copy()
            spans[2] = dict(spans[2], **update)
            self.assertIsNone(evidence.classify(spans, [initial], self.opening)[0]["area"], update)

    def test_ambiguity_and_unpriced_gross(self):
        for moves in (
            [move(confirmed=None)],
            [move(delta=-1)],
            [move(seen="Edit")],
            [move(), move(delta=-1)],
            [move(), move()],
        ):
            self.assertEqual(evidence.classify(self.spans, moves, self.opening), moves)
        anchors = [(0, {}, {}, {"panel": "currency", "held": [ITEM]})]
        self.assertIsNone(evidence.classify(self.spans, [move()], anchors)[0]["area"])
        summary = evidence.summary([move(), move(delta=-1, div=-0.2), move(div=None)])
        self.assertEqual((summary["gross"], summary["decreases"], summary["unpriced"]), (0.31, 1, 1))

    def test_measured_flat_requires_separate_valid_opens(self):
        spans = [span(0, bag=bag()), span(1, wallet="hidden"), span(2, bag=bag())]

        def total(**kwargs):
            return md.area_rows(spans, [], [], [], True, **kwargs)[0].div

        self.assertEqual(total(), 0)
        self.assertIsNone(total(settled=False))
        spans[1]["focus"] = "background"
        self.assertIsNone(total())
        spans[1] = span(1, bag=bag())
        self.assertIsNone(total())

    def test_passive_item_evidence_cannot_be_used_as_a_full_balance(self):
        feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
        with patch("currency_status.time.time", return_value=200):
            feed.publish(None, "Bag checked", None, bag=json.loads(bag()))
        for _ in range(2):
            feed.publish(None, "Check slot", None, sightings={ITEM: 1, "Other": 0})
        self.assertFalse(feed.fresh_items(0))
        feed.publish(None, "Check slot", None, sightings={ITEM: 1, "Other": 0})
        self.assertEqual(feed.fresh_items(0), {ITEM: 1})
        self.assertFalse(feed.fresh_items(feed.read()["heartbeat"] + 1))
        self.assertIsNone(feed.fresh_bag(0))
        self.assertEqual(feed.read()["bag_at"], 200)
        feed.publish(None, "Away", None)
        self.assertFalse(feed.fresh_items(0))


class Clocks(unittest.TestCase):
    def test_failed_price_check_keeps_last_complete_mark_with_its_own_session(self):
        board = md.Board(live=dict(id="A"), wallet=dict(session="A", total=3, missing=[], feed_at=21))
        _, prior = ui.currency_reading({}, board, None)
        board.wallet.update(total=2, missing=[ITEM], feed_at=50)
        reading, prior = ui.currency_reading({}, board, prior)
        self.assertTrue(reading["retained"])
        self.assertEqual((reading["total"], reading["feed_at"], reading["missing"]), (3, 50, [ITEM]))
        board.live = dict(id="B")
        reading, prior = ui.currency_reading({}, board, prior)
        self.assertNotIn("retained", reading)
        self.assertIsNone(prior)

    def test_progress_after_return_is_historical_until_resampled(self):
        def read(events, sample=5, end=10, levels=()):
            board = md.Board(live={"ended": None, "focus": "foreground"})
            points = md.bar_points(
                [dict(start=sample + 0.1, trace=json.dumps({"xp_bar": [sample, 42]}))], board, []
            )
            md.current_progress(board, points, levels, events, 0, end, end)
            return board

        events = [span(5), span(6, focus="background"), span(7)]
        old = read(events)
        self.assertIsNone(old.progress)
        self.assertEqual(old.last_progress, (5, 42))
        self.assertEqual(read(events, 7).progress, 42)
        self.assertIsNone(read(events, 7, 40).progress)
        self.assertIsNone(read(events, levels=[(6, 38)]).last_progress)
        self.assertIsNone(read([span(7, login=True)]).last_progress)
        p = Mock()
        ui.draw_xp(p, old, None, now=10)
        self.assertIn("LAST 5s", [call.args[2] for call in p.text.call_args_list])

    def test_independent_stash_bag_and_quote_timestamps(self):
        def iso(n):
            return datetime.fromtimestamp(n, timezone.utc).isoformat()

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("create table currency_checks(confirmed_utc,coverage)")
        for t, tab in [(12, "currency"), (40, "essence"), (45, "currency")]:
            db.execute("insert into currency_checks values (?,?)", (iso(t), json.dumps(dict(panel=tab))))
        tabs = md.last_tabs(db, 60)
        self.assertEqual(tabs, {"currency": 45, "essence": 40})
        reading = dict(recorded_tab=tabs, recorded_bag=45, bag_at=50, tabs={"currency": iso(10)})
        self.assertEqual(ui.currency_clocks(reading), (50, tabs))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "live" / "plans" / "desk-test-7.prices.json"
            path.parent.mkdir(parents=True)
            protocol.write(path, dict(scan_id=7, oldest_utc=iso(19)))
            view = SimpleNamespace(
                market=SimpleNamespace(source="Scan", scan_id=7, stamp=iso(60)),
                reference_stamp=iso(11),
                mark=dict(missing=[ITEM], ScanPriced=1),
            )
            data = md.price_clocks(root, view)
            self.assertEqual((data["scan_at"], data["feed_at"], data["missing"]), (19, 11, [ITEM]))
            path.unlink()
            self.assertIsNone(md.price_clocks(root, view)["scan_at"])
            view.market.source = "Replay"
            self.assertTrue(md.price_clocks(root, view)["replay"])

    def test_render_evidence_with_seven_or_fewer_areas(self):
        for n in (0, 3, 6, 7):
            panel = Mock(w=761, h=211)
            board = md.Board(
                currency_evidence=evidence.summary([move()]), areas=[md.Row("Lofty") for _ in range(n)]
            )
            ui.draw_detail(panel, board, False, False)
            ui.draw_evidence(panel, board, dict(missing=[ITEM]))
            self.assertTrue(all(0 <= c.args[1] < 211 for c in panel.text.call_args_list))


class SearchLibrary(unittest.TestCase):
    def test_swap_clone_rename_conflict_and_manual_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = search.Library(root)
            original = store.save(search.document("Start", [("A", "B"), ("A", "C")], [("A", "B")]))
            edited = search.swap(original, "A", "D")
            self.assertEqual(edited["pinned"], [["B", "D"]])
            self.assertEqual(edited["pairs"], [["B", "D"], ["C", "D"]])
            copy = store.save(dict(edited, title="Copy"))
            with self.assertRaises(ValueError):
                store.save(original)
            store.save(dict(copy, title="New"), copy)
            with self.assertRaises(ValueError):
                store.save(copy, copy)
            self.assertEqual(set(store.load()), {"New", "Start"})
            (root / "market_data.csv").write_text("scan_id,currency_have,currency_want\n2,A,B\n2,B,A\n")
            self.assertEqual(search.history(root, root)[0]["pairs"], [["A", "B"]])
            self.assertEqual(
                list(search.issues([("A", "B")], {"A"}, set())),
                ["A needs fee", "B needs selector and fee"],
            )
