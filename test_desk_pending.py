"""Synthetic desk receipts. No UI, live capture or journal writer."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import desk_feedback
import desk_journal
import desk_observer
import test_desk_feedback as feedback
import test_desk_live as live
from test_desk_integration import AT, T


class ReceiptFeedback(TestCase):
    setUp = feedback.TradeFeedback.setUp
    paint = feedback.TradeFeedback.paint

    def withhold(self):
        v = self.view
        v.update(status="review", confidence="pending", issues=["order receipt unconfirmed"],
                 order_receipts=dict(withheld=True, unconfirmed=[["g", feedback.t(13), ""]]))
        self.window.update(pending=True)

    def test_pending_does_not_dispute_orders_or_assign_proceeds(self):
        self.withhold()
        v, d = self.view, self.desk
        leg = v["route"]["legs"][0]
        order = dict(leg["terms"], order_id="linked", leg_id=leg["leg_id"], planned_post_id=leg["post_id"],
                     progress="collected", pickups=["proof"], withdrawn={"received": 2})
        v.update(orders=[order], collection=dict(complete=False, withdrawals=[{"session": "g"}]))
        v["route"].update(disposition="selected", selection="my-choice")
        d.attempt_key = "newer"
        before = deepcopy(v)
        for page in ("journal", "route"):
            text, actions = self.paint(page)
            self.assertIn("Order receipt pending", text)
            self.assertIn("Pickups recorded", text)
            self.assertIn("Settlement and profit unverified", text)
            self.assertNotIn("Conflicting", text)
            self.assertNotIn("Resume plan", text)
            self.assertNotIn(("choice", v["attempt_id"], "resume"), actions)
            self.assertNotIn("…", text)
        self.assertIn("Collected at last read", self.paint("route")[0])
        d.posting = "linked"
        self.assertIn("Collected 2 B", self.paint("posting")[0])
        self.assertEqual(v, before)
        v["collection"]["disputed"] = True
        self.assertIn("Conflicting", self.paint("route")[0])
        self.assertIn("Pickup Unverified", self.paint("posting")[0])

    def test_cards_survive_pending_without_publishing_a_wallet_match(self):
        self.withhold()
        self.window["route_check"] = dict(status="wallet_corroborated", settled=False,
                                          wallet_delta={"A": 10}, net_gold_spent=5, replacements=[])
        for page in ("route", "journal"):
            text, _ = self.paint(page)
            self.assertIn("Possible relist", text)
            self.assertIn("Order receipt pending", text)
            self.assertNotIn("Order links incomplete", text)
            self.assertNotIn("corroborated", text)
            self.assertNotIn("Pickups recorded", text)
        with patch.dict(self.desk.health, stopped=True):
            text, _ = self.paint("journal")
            self.assertIn("Order receipt unconfirmed", text)
            self.assertNotIn("Possible relist", text)
            self.assertNotIn("Waiting", text)

    def test_later_journal_hold_does_not_leave_a_stale_completion_on_the_saved_plan(self):
        d = self.desk
        old = deepcopy(self.view)
        old.pop("observed_sequence")
        old.update(status="reconciled", confidence="corroborated", totals=dict(net={"A": 123}, net_gold=32))
        old["route"].update(disposition="completed", open=False)
        d.plans.rows[d.attempt_key] = d.record, old
        self.withhold()
        text, _ = self.paint("route")
        self.assertIn("Order evidence pending", text)
        self.assertNotIn("Route complete", text)
        self.assertNotIn("Wallet matched", text)
        d.journal = [dict(self.view, attempt_id="other")]
        self.assertIn("Wallet matched", self.paint("route")[0])

    def test_saved_pending_displays_the_original_attempt_without_a_resume_prompt(self):
        d, v, r = self.desk, self.view, self.record
        d.saved = dict(Status="Pending", ScanID=str(r["scan_id"]), Session=r["session"],
                       AlertUTC=r["timestamp"])
        d.attempt_key = "other"
        v["route"].update(disposition="selected", selection="kept")
        self.assertNotIn("Resume plan", self.paint("route")[0])
        d.saved["Session"] = "unrelated"
        self.assertIn("Resume plan", self.paint("route")[0])

    def test_receipt_queue_alone_is_not_an_attempt_hold(self):
        v, d = self.view, self.desk
        v["order_receipts"] = dict(unconfirmed=[["g", feedback.t(15), ""]])
        d.health.update(unconfirmed_orders=[d.attempt_key], decode_session="other",
                        decode_pending_utc=feedback.t(14))
        self.assertIn("3 cards shown complete", self.paint("route")[0])
        v.update(confidence="pending", issues=["source catch-up pending"])
        self.assertIn("Journal evidence pending", self.paint("route")[0])
        v["confidence"] = "conflict"
        self.assertIn("Conflicting", self.paint("route")[0])


class RecorderScope(TestCase):
    setUp = live.OperationalDesk.setUp

    def test_new_session_preserves_pickups_without_confirming_a_wallet_or_reposting(self):
        d = self.d
        view = live.interpret(live.complete(), live.t(22))
        view.update(attempt_id=d.attempt_key, scan=d.record["scan_id"], alert_utc=AT)
        self.assertEqual(view["status"], "awaiting_wallet")
        d.journal = [view]
        d.health = dict(at=AT, capture="available", observer_reported=T,
                        observer=dict(status="observing", session="new"))
        note = desk_feedback.current(d, T)
        self.assertIn("Pickups recorded", note.summary)
        self.assertNotIn("Conflicting", note.reason)
        self.assertIn("snapshot", note.reason)
        self.assertEqual(desk_observer.activity(d, T)["status"], "review")

    def test_pending_on_live_quote_keeps_manual_marks_and_mismatch_warning(self):
        from PIL import ImageDraw
        import scan_desk

        d = self.d
        d.plans.profile = self.profile
        d.health = dict(at=AT, capture="available", observer_reported=T, observer=dict(status="observing"))
        d.journal = [dict(attempt_id=d.attempt_key, scan=d.record["scan_id"], sessions=["g"],
                          status="review", confidence="pending", orders=[{"progress": "listed"}],
                          issues=["order receipt unconfirmed"], order_receipts=dict(withheld=True))]
        labels = []
        original = ImageDraw.ImageDraw.text

        def draw(image, xy, value, *args, **kwargs):
            labels.append(value)
            return original(image, xy, value, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", draw):
            _, hits = scan_desk.render(d, T)
            self.assertIn("Order receipt pending", " ".join(labels))
            self.assertIn("Unmarked", " ".join(labels))
            self.assertNotIn("Next   1", labels)
            self.assertTrue(any(a[0] == "mark" for _, a in hits if isinstance(a, tuple)))
            labels.clear()
            mismatch = dict(changed=["fee"], actual=self.actual, step=2)
            with patch.object(desk_observer, "compare", return_value=mismatch):
                scan_desk.render(d, T)
            self.assertIn("STOP", " ".join(labels))
            self.assertNotIn("Wallet matched", " ".join(labels))
        self.assertFalse(d.marks.active or d.active or d.saved)

    def test_fresh_foreign_health_does_not_refresh_a_prior_match(self):
        d = self.d
        v = live.interpret(live.complete(), live.t(23))
        v.update(attempt_id=d.attempt_key, scan=d.record["scan_id"], alert_utc=AT)
        d.journal = [v]
        before = deepcopy(v)
        d.health = dict(at=AT, capture="available", observer_reported=T,
                        observer=dict(status="observing", session="g"))
        for change in (dict(observer=dict(status="observing", session="other")),
                       dict(recorder=dict(session="other")), dict(observer_recorder="other"),
                       dict(observer_reported=T-20), dict(observer_reported=T+1)):
            with self.subTest(change=change), patch.dict(d.health, change):
                self.assertEqual(desk_observer.activity(d, T), {"status": "review"})
                note = desk_feedback.current(d, T)
                self.assertTrue(note.withheld)
                self.assertIn("last read", note.summary)
                self.assertEqual(v, before)
        for producer in ("g", None):
            with patch.dict(d.health, observer=dict(status="observing", session=producer)):
                self.assertIs(desk_observer.activity(d, T), v)
                self.assertIsNone(desk_feedback.current(d, T))
        d.health["observer"]["session"] = "other"
        self.assertTrue(desk_journal.current(d.health, T, "other"))
        self.assertFalse(desk_journal.current(d.health, T, "g"))
