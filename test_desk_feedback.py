"""Offline desk projections. Display evidence never becomes a fill or a ledger entry."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from PIL import ImageDraw

import desk_feedback
import desk_route_panel
import scan_desk
from desk_quotes import stamp
from test_execution_displays import changed, projection, relisted
from test_execution_replay import t


NOW = stamp(t(17))


class TradeFeedback(TestCase):
    def setUp(self):
        case = relisted()
        self.view = v = projection(case)
        self.record = a = case["forecast"]
        a["best_loop"].update(gold_cost=140, surplus={"A": 3})
        a.update(plan=dict(candidates=[dict(profit=0.11)]), oldest_utc=t(0))
        self.desk = d = scan_desk.Desk()
        d.record = a
        d.attempt_key = d.plans.key = v["attempt_id"]
        d.journal = [v]
        d.plans.rows[d.attempt_key] = a, v
        d.health = dict(at=t(17), capture="available", observer_reported=NOW,
                        observer=dict(status="observing", session="g"), state="active")
        self.window = v["observed_sequence"]

    def paint(self, page, now=NOW):
        self.desk.view = page
        labels = []
        text = ImageDraw.ImageDraw.text

        def draw(image, xy, value, *args, **kwargs):
            labels.append(value)
            return text(image, xy, value, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", draw):
            image, hits = scan_desk.render(self.desk, now)
        self.assertEqual(image.size, (800, 440 if page == "route" else 366))
        return " ".join(labels), [action for _, action in hits]

    def test_more_displays_than_steps_keeps_the_quote_and_never_adds_a_pickup(self):
        before = deepcopy(self.view)
        for page in ("route", "journal"):
            text, actions = self.paint(page)
            self.assertIn("3 cards shown complete", text)
            self.assertIn("Possible relist", text)
            self.assertIn("Collection unverified", text)
            self.assertIn("Settlement and profit unverified", text)
            self.assertIn("Wallet check saved", text)
            self.assertIn("opening balance was stale", text)
            self.assertNotIn("…", text)
            self.assertNotIn("Waiting", text)
            self.assertNotIn("Collected", text)
            self.assertFalse(any(a[0] == "posting" for a in actions if isinstance(a, tuple)))
        self.assertIn("6 B", self.paint("route")[0])
        self.assertIn("7 B", self.paint("journal")[0])
        self.assertEqual(self.view, before)
        self.assertFalse(self.desk.saved or self.desk.active or self.view["orders"] or self.view["totals"])

    def test_partial_and_linked_orders_coexist_without_filling_missing_fields(self):
        v = self.view
        v["review_fragments"] = v.pop("observed_sequence")
        self.window["wallet"].pop("display_only")
        self.window["cards"][2]["give"] = None
        v["issues"] = ["conflicting partial balances"]
        leg = v["route"]["legs"][0]
        o = dict(leg["terms"], order_id="linked", leg_id=leg["leg_id"], planned_post_id=leg["post_id"],
                 progress="awaiting_collection", uncollected=dict(received=6), received=6)
        v["orders"] = [o]
        text, _ = self.paint("route")
        self.assertIn("Pickup unverified", text)
        self.assertIn("Shown   — → 8", text)
        self.assertNotIn("shown complete", text)
        self.assertNotIn("due", text)
        text, actions = self.paint("journal")
        self.assertIn("Partial balances conflict", text)
        self.assertIn("Wallet check saved", text)
        self.assertIn(("posting", "linked"), actions)
        self.desk.posting = "linked"
        self.assertIn("Pickup Unverified", self.paint("posting")[0])
        o.update(withdrawn={"received": 2})
        self.assertIn("Collected 2 B", self.paint("posting")[0])
        v["confidence"] = "conflict"
        self.assertIn("Pickup Unverified", self.paint("posting")[0])

    def test_disputed_stale_delayed_and_cross_session_never_show_counts(self):
        d = self.desk
        for health in (dict(backlog=True), dict(state="draining"), dict(stopped=True), dict(recorder=dict(session="other")),
                       dict(retry_attempts=[d.attempt_key]), dict(decode_pending_utc=t(14)),
                       dict(at=t(1)), dict(observer_reported=NOW+1),
                       dict(observer=dict(status="observing", session="other"))):
            with self.subTest(health=health), patch.dict(d.health, health):
                for page in ("journal", "route"):
                    text, _ = self.paint(page)
                    self.assertNotIn("cards", text)
                    self.assertNotIn("Possible relist", text)
        with patch.dict(d.health, recorder={"state": "ended"}):
            text, _ = self.paint("route")
            self.assertIn("Session ended", text)
            self.assertNotIn("Waiting", text)
            self.assertNotIn("cards", text)
        with patch.dict(d.health, decode_pending_utc=t(16)):
            self.assertIn("3 cards shown complete", self.paint("route")[0])
        self.window["disputed"] = True
        self.view["issues"].append("source catch-up pending")
        text, _ = self.paint("route")
        self.assertIn("earlier reading was incomplete", text)
        self.assertNotIn("Waiting", text)
        self.assertNotIn("cards", text)

    def test_invalid_or_incomplete_sequence_does_not_survive_a_revision(self):
        w = self.window
        for target, fault in (
            (w["wallet"], dict(display_only=False)), (w["wallet"], dict(closing_id=None)),
            (w["wallet"], dict(end=t(18))), (w["progress"], dict(session="foreign")),
            (w["progress"], dict(orders=w["progress"]["orders"][:-1])),
            (w["cards"][0], dict(first_id=w["cards"][1]["first_id"])),
            (w["cards"][0], dict(leg=2)), (w["cards"][0], dict(requested=None)),
            (w["cards"][0], dict(terminal_id=None)), (w["cards"][0], dict(take="A")),
            (self.view, dict(scan=3)), (self.view, dict(alert_utc=t(3))),
        ):
            with self.subTest(keys=list(fault)), patch.dict(target, fault):
                self.assertTrue(desk_feedback.current(self.desk, NOW).withheld)
        self.desk.journal = [self.view, self.view]
        self.assertNotIn("cards", self.paint("route")[0])
        self.desk.journal = [projection(changed(), 14)]
        self.assertNotIn("cards", self.paint("route")[0])
        self.assertNotIn("shown complete", self.paint("journal")[0])

    def test_saved_check_and_ledger_identity(self):
        d, v, a = self.desk, self.view, self.record
        d.saved = dict(ScanID=str(a["scan_id"]), Session=a["session"], AlertUTC=a["timestamp"],
                       UpdatedUTC=t(16), Status="Pending")
        text, _ = self.paint("main")
        self.assertIn("Settlement pending", text)
        self.assertNotIn("Waiting", text)
        self.assertIn("3 cards shown complete", text)
        d.saved["Session"] = "other"
        self.assertNotIn("3 cards", self.paint("main")[0])
        d.saved.update(Session=a["session"], Status="Verified")
        self.assertIn("Settlement saved", self.paint("route")[0])
        d.saved = None
        v.pop("observed_sequence")
        v.pop("unassigned_cards")
        v.update(orders=[dict(last_pickup=t(9))], status="awaiting_wallet", issues=[])
        d.paired = stamp(t(8))
        self.assertIsNone(desk_feedback.current(d, NOW))
        d.paired = stamp(t(10))
        self.assertIn("Wallet check saved", desk_feedback.current(d, NOW).summary)

    def test_review_on_another_leg_does_not_discard_recorded_progress(self):
        v = self.view
        leg = v["route"]["legs"][0]
        o = dict(leg["terms"], leg_id=leg["leg_id"], planned_post_id=leg["post_id"], order_id="linked")
        v["orders"] = [o]
        o.update(progress="partial")
        self.assertIn("Partial", desk_route_panel.progress(v, 0)[0])
        o.update(progress="collected", pickups=["receipt"], withdrawn={"received": 3})
        self.assertIn("Collected", desk_route_panel.progress(v, 0)[0])
        o["leg_id"] = "foreign"
        self.assertNotIn("Collected", desk_route_panel.progress(v, 0)[0])
