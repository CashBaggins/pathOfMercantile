"""Local editor, order evidence and presentation tests. No game or live writes."""
import copy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import zipfile

import cv2
import numpy as np

import desk_observer as observer
import desk_orders as orders
import desk_quotes
import market_search
from order_cards import editor, editor_feed
import scan_desk
from theme_review import expanded_theme, check_origin
from test_desk_integration import replay, AT, T
from test_execution_shadow import complete, interpret, t
from test_order_editor import view
from test_scan_planner import BASE, D, E, V, C


class OperationalDesk(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        d = self.d = scan_desk.Desk()
        d.record, snapshot, inputs, self.prior = replay()
        d.evidence = desk_quotes.analyze(d.record, snapshot, inputs, self.prior)
        d.record["gold_read"]["session"] = "g"
        d.attempt_key = observer.attempt(self.profile, d.record)
        d.baseline, d.previous, d.choice, d.block = BASE, 2, 0, ""
        d.ideas = d.record["plan"]["candidates"]
        d.prepare()
        self.orders = d.record["best_loop"]["orders"]
        self.actual = dict(self.orders[-1], offered=294, requested=4, fee=3200)
        d.editor_feed = observer.EditorPoll(self.profile)
        self.req = (observer.editor_key(d), T - 1)
        d.editor_feed.request = self.req
        self.path = editor_feed.path_for(self.profile)
        self.path.parent.mkdir(parents=True)
        db = sqlite3.connect(self.profile / "observations.sqlite3")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE gold_sessions(id, start, seen, ended)")
        db.execute("INSERT INTO gold_sessions VALUES('g',?,?,NULL)", (T - 20, T))
        db.commit()
        self.db = db

    def sample(self, order=None, **updates):
        row = view(order or self.actual, "1:294")
        row.update(schema=editor.SCHEMA, session="g", at=AT, gap=None, state="stable", ready=True)
        row.update(updates)
        self.path.write_text(json.dumps(row))
        return self.check_at(T)

    def check_at(self, stamp):
        with patch.object(
            editor_feed, "now", return_value=datetime.fromtimestamp(stamp, timezone.utc)
        ), patch("time.time", return_value=stamp):
            sample = observer.read_editor(self.profile, "g")
            self.d.editor_feed.response = (self.req, sample)
            return observer.compare(self.d, stamp)

    def test_wrong_order_warns_without_user_click_then_expires(self):
        d = self.d
        plan = copy.deepcopy(d.request)
        self.assertIsNone(observer.compare(d, T))
        check = self.sample()
        self.assertEqual(check["step"], 2)
        self.assertEqual(set(check["changed"]), {"offered", "requested", "fee"})
        self.assertTrue(check["above_display"])
        caption, expected, _ = orders.editor_lines(check, self.orders)
        self.assertIn("294 Ex → 4 Div", caption)
        self.assertIn("3,200", caption)
        self.assertIn("300 Ex → 1 Div", expected)
        image, targets = scan_desk.render(d, T)
        self.assertIn(("check_entry", 2), [v for _, v in targets])
        def row_pixel(i):
            x, top, _, bottom = next(box for box, action in targets if action == ("leg", i))
            return x + 1, (top + bottom) // 2

        flagged = image.getpixel(row_pixel(2))
        self.assertNotEqual(flagged, image.getpixel(row_pixel(0)))
        self.assertNotEqual(flagged, scan_desk.render(d, T + 1)[0].getpixel(row_pixel(2)))
        self.assertIsNone(observer.compare(d, T + 0.851))
        self.assertIsNone(observer.compare(d, T - 0.01))
        self.assertEqual((d.leg, d.request, d.active, d.saved), (0, plan, None, None))
        d.action(("leg", 1))
        self.assertIsNone(observer.compare(d, T))
        d.action(("leg", 0))
        d.editor_feed.request = (observer.editor_key(d), T + 0.1)
        self.assertIsNone(observer.compare(d, T + 0.2))

    def test_fail_closed_after_match_or_loss_of_recorder(self):
        for update in (
            dict(session="wrong"),
            dict(state="changing"),
            dict(gap="away"),
            dict(visible=False),
            dict(highlighted=False),
            dict(ready=False),
            dict(fields={}),
            dict(at="2025-12-31T23:57:00Z"),
        ):
            self.assertEqual(self.sample(self.orders[0])["changed"], [])
            self.assertIsNone(self.sample(**update))
        self.db.execute("UPDATE gold_sessions SET ended=?", (T,))
        self.db.commit()
        self.assertIsNone(self.sample())

    def test_duplicate_direction_and_different_quote_cannot_confirm(self):
        self.orders.append(dict(self.actual))
        self.assertEqual(self.sample(), {"ambiguous": True})
        self.d.record["timestamp"] = "2026-01-01T00:02:00Z"
        self.assertIsNone(observer.compare(self.d, T))
        self.d.view = "depth"
        self.assertIsNone(observer.editor_key(self.d))
        self.d.view = "main"
        self.d.progress = "Scanning"
        self.assertIsNone(observer.editor_key(self.d))

    def test_quote_delta_and_extra_liquidity_are_not_realized_results(self):
        ctx = self.d.evidence
        winner = self.d.record["best_loop"]
        alt = orders.alternative(ctx, winner)
        self.assertIn("6 Ex lower quote", alt)
        self.assertIn("1,625 more Ex", alt)
        self.assertNotIn("profit", alt)
        self.assertIn("Need 346 Ex, 357 shown", orders.risk_line(ctx, 0, T)[0])
        rows = list(orders.cells(winner["orders"], ctx["change"]["prior"]))
        self.assertEqual(rows[1][1].split(), "346 Ex (was 362)".split())
        ctx["models"][0]["depth"][0]["margin"] = -1
        self.assertIsNone(orders.alternative(ctx, winner))
        self.assertIsNone(orders.alternative({}, winner))

    def test_draw_retires_old_checks_between_polls(self):
        check = self.sample()
        scan_desk.render(self.d, T)
        self.assertEqual(self.d.rendered_check, check)
        scan_desk.render(self.d, T + 0.8)
        self.assertIsNone(self.d.rendered_check)
        self.assertIsNone(self.sample(gap="away"))
        scan_desk.render(self.d, T)
        self.assertIsNone(self.d.rendered_check)

    def test_cached_editor_result_loses_to_a_change_or_gap_before_the_next_file_read(self):
        from test_order_cards import sample

        feed = editor_feed.Feed(self.profile, "g")
        self.addCleanup(feed.invalidate, "stopped")
        feed.reader = Mock()
        frame = sample()

        def emit(offset, terms):
            when = datetime.fromtimestamp(T + offset, timezone.utc)
            with patch.object(editor_feed, "now", return_value=when):
                feed.reader.decode.return_value = view(terms, "1:68")
                feed.consume(dict(frame, at=when.isoformat()))

        order = self.orders[0]
        emit(-0.5, order)
        emit(0, order)
        original = self.check_at(T)
        self.assertEqual(original["changed"], [])
        emit(0.2, order)
        # A valid successor does not renew the cached comparison's clock.
        self.assertEqual(observer.compare(self.d, T + 0.21), original)
        self.assertIsNone(observer.compare(self.d, T + 0.8))
        emit(0.3, dict(order, offered=order["offered"] + 1))
        with (patch.object(Path, "read_bytes", side_effect=AssertionError),
              patch.object(sqlite3, "connect", side_effect=AssertionError)):
            self.assertIsNone(observer.compare(self.d, T + 0.31))
        # A return to the same terms needs its own observation.
        emit(0.32, order)
        emit(0.73, order)
        self.assertIsNone(observer.compare(self.d, T + 0.74))
        self.assertEqual(self.check_at(T + 0.74), original)
        scan_desk.render(self.d, T + 0.74)
        self.assertEqual(self.d.rendered_check, original)
        feed.invalidate("away")
        self.assertIsNone(observer.compare(self.d, T + 0.75))
        scan_desk.render(self.d, T + 0.75)
        self.assertIsNone(self.d.rendered_check)

    def test_revoke_while_worker_checks_recorder(self):
        valid = Mock(return_value=True)
        args = dict(observed=self.actual, displayed_rate=None)
        read = sqlite3.connect

        def superseded(*args, **kw):
            valid.return_value = False
            return read(*args, **kw)

        with (patch.object(editor_feed, "read_comparison", return_value=({"at": AT}, args, valid)),
              patch.object(sqlite3, "connect", superseded), patch("time.time", return_value=T)):
            self.assertIsNone(observer.read_editor(self.profile, "g"))
        valid.assert_called_once()

    def test_journal_identity_and_observed_transitions(self):
        d = self.d
        report = complete()
        d.health = dict(at=AT, capture="available", observer_reported=T, observer=dict(status="observing"))
        for seconds, phrase in [
            (6, "listed"),
            (7, "partially"),
            (8, "Collect"),
            (10, "returned"),
            (17, "cancelled"),
            (22, "settlement"),
            (23, "Wallet matched"),
        ]:
            v = interpret(report, t(seconds))
            v.update(attempt_id=d.attempt_key, scan=d.record["scan_id"])
            d.journal = [v]
            status = observer.activity(d, T)
            self.assertIn(phrase, orders.observed(status, self.orders)[0])
            scan_desk.render(d, T)
        self.assertEqual(observer.activity(d, T + 16)["status"], "review")
        v.update(status="route_observed", confidence="interrupted")
        self.assertIn("gap", orders.observed(observer.activity(d, T), self.orders)[0])
        d.journal.insert(0, dict(v, attempt_id="elsewhere"))
        d.action(("page", "journal"))
        self.assertEqual(d.journal_index(), 1)
        d.journal.pop(0)
        v["sessions"] = ["different"]
        self.assertEqual(observer.activity(d, T)["status"], "review")
        v["attempt_id"] = "different"
        self.assertIsNone(observer.activity(d, T))
        self.assertIsNone(d.saved)
        self.assertIsNone(d.active)

    def test_offline_themes_are_editable_and_cannot_overwrite_preferences(self):
        base = market_search.document("Saved", [(C, E)], [(C, E)], excluded=[V])
        unchanged = copy.deepcopy(base)
        new = "Future test material"
        draft = market_search.document("Theme", [(C, E), (E, new)], [(C, E)], excluded=[V])
        expanded = expanded_theme("Test", base, draft)
        self.assertEqual(base, unchanged)
        d = self.d
        with patch("scan_planner.coverage", return_value=({D, E, C, new}, {D, E, C})):
            d.refresh_coverage()
            self.assertNotIn(new, d.supported)
        with patch("scan_planner.coverage", return_value=({D, E, C, new}, {D, E, C, new})):
            d.refresh_coverage()
            self.assertIn(new, d.supported)
            d.use_search(expanded)
            self.assertIn([D, new], d.request["pairs"])
            self.assertEqual(d.request["mode"], "discovery")
            self.assertIsNone(d.active)
        draft["pinned"] = []
        with self.assertRaises(ValueError):
            expanded_theme("Test", base, draft)

    def test_superseded_research(self):
        (self.profile / "league.json").write_text('{"league":"L"}')
        report = dict(league="L", previous=-1)
        check_origin(self.profile, report)
        with self.assertRaises(ValueError):
            check_origin(self.profile, dict(report, league="different"))
        (self.profile / "live").mkdir(exist_ok=True)
        (self.profile / "live" / "last_processed.json").write_text('{"last_processed_id":42}')
        with self.assertRaises(ValueError):
            check_origin(self.profile, report)

    @skipUnless(os.getenv("ORDER_EDITOR_REPLAY_DIR"), "Optional private editor crops")
    def test_observed_headers_through_feed_with_simulated_half_second_spacing(self):
        source = Path(os.environ["ORDER_EDITOR_REPLAY_DIR"])
        group = json.loads((source / "group-review.json").read_text())
        keys = [
            k for k, v in group.items() if all(str(val) == v[field] for field, val in self.actual.items())
        ]
        self.assertGreaterEqual(len(keys), 2)
        feed = editor_feed.Feed(self.profile, "g")
        feed.reader = editor.Reader(source / "editor.npz")
        with zipfile.ZipFile(source / "headers.zip") as archive:
            for i, key in enumerate(keys[:2]):
                header = cv2.imdecode(np.frombuffer(archive.read(key + ".png"), np.uint8), 1)
                pixels = np.zeros((764, 758, 3), np.uint8)
                pixels[: len(header)] = header
                when = datetime.fromtimestamp(T + i * 0.5, timezone.utc)
                with patch.object(editor_feed, "now", return_value=when):
                    feed.consume(
                        dict(
                            at=when.isoformat(),
                            pixels=pixels,
                            layout="inventory",
                            digest=sha256(pixels).hexdigest(),
                            xywh=[244, 156, 758, 764],
                            gap=None,
                        )
                    )
                check = self.check_at(when.timestamp())
                if not i:
                    self.assertIsNone(check)
        self.assertEqual(check["actual"], self.actual)
        self.assertIn("STOP", orders.editor_lines(check, self.orders)[0])
