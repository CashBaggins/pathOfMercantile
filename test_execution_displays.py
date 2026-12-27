"""Synthetic shadow reviews of personal orders that differ from an alert."""
from copy import deepcopy
import json
from unittest import TestCase

import execution_lifecycle as lifecycle
import trade_log
from test_execution_progress import badges, point, repeat
from test_execution_window import paired, sample
from test_execution_replay import t, find


def changed():
    case = sample()
    paired(case)
    case["forecast"]["best_loop"]["orders"][0].update(requested=6, fee=60)
    closing = find(case, 15, "inventory")["facts"]["row"]
    audit = json.loads(closing["BalanceRead"])
    audit["beforeAt"] = t(-1200)
    closing["BalanceRead"] = json.dumps(audit)
    badges(case, 5.1, 7, 0)
    badges(case, 10.1, 8, 0)
    point(case, 5.05, 1, [])
    point(case, 5.4, 2, [("B", 4)])
    point(case, 5.8, 3, [("B", 4), ("B", 3)])
    point(case, 10.15, 4, [])
    point(case, 10.3, 5, [("A", 8)])
    return case


def projection(case, end=16):
    return lifecycle.interpret(case, t(end))


def sequence(case):
    return projection(case)["observed_sequence"]


def relisted():
    case = changed()
    badges(case, 5.1, 6, 1)
    second = find(case, 5.8, "inventory_point")["facts"]["point"]
    second.update(items=[[0, "B", 4, 1], [1, "B", 2, 1], [2, "A", 1, 1]], mask="+++".ljust(60, "."))
    repeat(case, 5, 6.2, "gold").update(net=10, balance=440, previous_utc=t(6))
    repeat(case, 5, 7, "gold").update(net=-10, balance=430, previous_utc=t(6.8))
    repeat(case, 5.1, 7.1, "card").update(offered=1, requested=1, sell_badge=0, buy_badge=1)
    repeat(case, 5.1, 7.1, "panel")
    repeat(case, 6, 8, "panel")
    return case


class ObservedSequence(TestCase):
    def test_terminal_displays_are_not_an_account_delta(self):
        for wanted in (6, 9):
            case = changed()
            case["forecast"]["best_loop"]["orders"][0].update(requested=wanted, fee=wanted * 10)
            closing = find(case, 15, "inventory")["facts"]["row"]
            closing["Other"] = 15
            view = projection(case)
            self.assertEqual(view["status"], "review")
            self.assertFalse(view["orders"] or view["totals"] or view.get("exchange_only"))
            self.assertNotEqual(view["route"]["disposition"], "completed")
            window = view["observed_sequence"]
            self.assertNotIn("delta", window["wallet"])
            self.assertEqual(window["cards"][0]["requested"], 7)
            first = window["progress"]["orders"][0]
            self.assertEqual(first["comparison"]["increases"], {"B": 7})
            self.assertEqual(len(first["comparison"]["samples"]), 2)
            packet = trade_log.review_packet(view, case["forecast"])
            lines = " ".join(packet["lines"])
            self.assertIn("profit unverified", lines)
            self.assertIn("Opening wallet stale", lines)
            self.assertIn("150 net spent", lines)
            self.assertNotIn("Observed wallet", lines)
            self.assertNotIn("Other", lines)
            self.assertEqual(len(packet["receipts"]), 3)

    def test_repeated_observations_and_late_delivery(self):
        case = changed()
        for kind in ("panel", "card"):
            repeat(case, 5.1, 5.3, kind)
        case["evidence"] *= 2
        self.assertNotIn("observed_sequence", projection(case, 14))
        find(case, 5.8, "inventory_point")["facts"]["available"] = t(18)
        early = projection(case)["observed_sequence"]
        self.assertEqual(len(early["cards"]), 2)
        self.assertIsNone(early["progress"]["orders"][0]["comparison"])
        case["evidence"].reverse()
        late = projection(case, 20)["observed_sequence"]
        self.assertEqual(len(late["gold"]), 2)
        self.assertEqual(late["progress"]["orders"][0]["comparison"]["increases"], {"B": 7})
        self.assertEqual(len(late["progress"]["orders"][0]["card_ids"]), 2)

    def test_unreadable_art_cannot_supply_a_quantity(self):
        case = changed()
        for when in (5.05, 5.4, 5.8):
            p = find(case, when, "inventory_point")["facts"]["point"]
            p.update(mask=p["mask"][:-1] + "?", art=[[59, str(when)]])
        diff = sequence(case)["progress"]["orders"][0]["comparison"]
        self.assertEqual(diff["opaque_slots"], [59])
        self.assertEqual(diff["increases"], {"B": 7})
        find(case, 5.8, "inventory_point")["facts"]["point"]["mask"] = "++".ljust(60, ".")
        self.assertIsNone(sequence(case)["progress"]["orders"][0]["comparison"])

    def test_unrelated_changes_and_breaks_never_become_pickups(self):
        for reason in (
            "stack",
            "focus",
            "reopened",
            "another run",
            "held",
            "withdrawal",
            "panel_closed",
            "away",
        ):
            with self.subTest(reason=reason):
                case = changed()
                facts = find(case, 5.8, "inventory_point")["facts"]
                p = facts["point"]
                if reason == "stack":
                    p["items"][1][1] = "Other"
                elif reason == "focus":
                    facts["focus"] = "background"
                elif reason == "reopened":
                    p["opening"] = "two"
                elif reason == "another run":
                    p["id"] = "second/3"
                elif reason == "held":
                    p["cursor"] = True
                elif reason == "withdrawal":
                    p["items"][0][2] = 3
                else:
                    case["evidence"].append(
                        dict(
                            at=t(5.5),
                            kind="gap",
                            id="break",
                            source="exchange_spool",
                            facts=dict(reason=reason),
                        )
                    )
                steps = sequence(case)["progress"]["orders"]
                self.assertIsNone(steps[0].get("comparison"))
                self.assertEqual(steps[1]["comparison"]["increases"], {"A": 8})

    def test_relist_preserves_gross_fees_and_credit_once(self):
        case = relisted()
        w = sequence(case)
        self.assertEqual([e["net"] for e in w["gold"]], [-70, 10, -10, -80])
        self.assertEqual([c["leg"] for c in w["cards"]], [1, 1, 2])
        x, y, _ = w["progress"]["orders"]
        self.assertEqual(x["comparison"]["increases"], dict(A=1, B=6))
        self.assertEqual(y["possible_relist_of"], x["card_id"])
        self.assertEqual(y["compatible_credit_id"], find(case, 6.2, "gold")["id"])
        badges(case, 5.1, 6, 0)
        self.assertNotIn("observed_sequence", projection(case))

    def test_delayed_pickup_requires_renewed_sighting(self):
        case = changed()
        # Delay the second leg and the close. A coincident later posting
        # alone must not refresh the inferred association.
        for sec, kind in [
            (9, "panel"),
            (10, "gold"),
            (10.1, "panel"),
            (10.1, "card"),
            (11, "panel"),
            (15, "inventory"),
        ]:
            row = find(case, sec, kind)
            row["at"] = t(1800 + sec)
            if kind == "gold":
                row["facts"]["previous_utc"] = t(1809.5)
            if kind == "inventory":
                raw = row["facts"]["row"]
                raw["BalanceRead"] = json.dumps(dict(json.loads(raw["BalanceRead"]), at=t(1815)))
        self.assertNotIn("observed_sequence", projection(case, 1816))
        # The same order reappears complete, then the panel clears. Keep
        # original completion bounds and don't invent a pickup across the gap.
        find(case, 6, "panel")["at"] = t(1806)
        for kind in ("card", "panel"):
            repeat(case, 5.1, 1805, kind)
        case["evidence"] = [r for r in case["evidence"] if r["kind"] != "inventory_point"]
        w = projection(case, 1816)["observed_sequence"]
        self.assertEqual(w["cards"][0]["terminal"][1], t(5.1))
        self.assertEqual(w["cards"][0]["last_display"], t(1805))
        self.assertIsNone(w["progress"]["orders"][0]["comparison"])

    def test_no_association_across_conflicts(self):
        for kind, at, change in (
            ("card", 5.1, dict(offered=3)),
            ("card", 10.1, dict(give="Other")),
            ("card", 10.1, dict(offered=10)),
            ("card", 5.1, dict(label="cancelled")),
            ("card", 5.1, dict(buy_badge=8)),
            ("card", 5.1, dict(session="other")),
            ("gold", 10, dict(net=-70, balance=360)),
            ("gold", 10, dict(visibility="gap")),
            ("gold", 10, dict(segment="other")),
            ("panel", 5.1, dict(visible_count=2)),
            ("panel", 11, dict(empty_counter=False)),
            ("ledger", 1, dict(sizing_matches=False)),
        ):
            with self.subTest(kind=kind, change=change):
                case = changed()
                find(case, at, kind)["facts"].update(change)
                self.assertNotIn("observed_sequence", projection(case))

    def test_intervening_sources_and_bad_identifiers(self):
        for row in (
            dict(
                kind="ledger", source="wealth_log", facts=dict(baseline_join=False, row=dict(Event="Scan"))
            ),
            dict(kind="decision", source="desk", facts=dict(decision="pass")),
            dict(
                kind="editor",
                source="editor_feed",
                facts=dict(session="g", ready=True, observed={"requested": 9}),
            ),
            dict(kind="gap", source="exchange_spool", facts=dict(reason="expired")),
        ):
            case = changed()
            case["evidence"].append(dict(row, at=t(4.2), id="other"))
            self.assertNotIn("observed_sequence", projection(case))
        case = changed()
        bad = deepcopy(find(case, 5.1, "card"))
        bad["facts"]["offered"] = 4
        case["evidence"].append(bad)
        self.assertNotIn("observed_sequence", projection(case))

    def test_overlap_and_pending_producer_suppress_publication(self):
        case = changed()
        a = projection(case)
        other = deepcopy(a)
        lifecycle.conflicts({"a": a, "b": other})
        for view in (a, other):
            self.assertTrue(view["observed_sequence"]["disputed"])
            self.assertIsNone(trade_log.review_packet(view, case["forecast"]))
        a = projection(case)
        sample = a["observed_sequence"]["progress"]["orders"][0]["comparison"]["samples"][0]
        b = dict(orders=[], collection=dict(claims=[sample["claim"]]), totals={"intact": True})
        self.assertEqual(set(lifecycle.conflicts({"a": a, "b": b})), {"a"})
        self.assertEqual(b["totals"], {"intact": True})
        self.assertIsNone(trade_log.review_packet(a, case["forecast"]))
        a = projection(case)
        lifecycle.dispute(a, "source catch-up pending")
        self.assertIsNone(trade_log.review_packet(a, case["forecast"]))

    def test_receipt_gap_or_uncertain_art_never_creates_an_order(self):
        case = changed()
        case["evidence"] = [r for r in case["evidence"] if r["kind"] != "inventory_point"]
        w = sequence(case)
        self.assertTrue(all(o["comparison"] is None for o in w["progress"]["orders"]))
        self.assertNotIn("delta", w["wallet"])
        lines = trade_log.review_packet(projection(case), case["forecast"])["lines"]
        self.assertIn("pickup unresolved", " ".join(lines))
        case["evidence"].remove(find(case, 10.1, "card"))
        self.assertNotIn("observed_sequence", projection(case))

    def test_credit_does_not_override_a_conflicting_residual(self):
        for count in (0, 2):
            case = relisted()
            badges(case, 5.1, 6, count)
            self.assertNotIn("observed_sequence", projection(case))
        case = relisted()
        badges(case, 5.1, 5, 1)
        self.assertNotIn("observed_sequence", projection(case))
        case = relisted()
        badges(case, 5.1, 6, None)
        self.assertEqual(len(sequence(case)["cards"]), 3)
        badges(case, 5.1, None, None)
        self.assertNotIn("observed_sequence", projection(case))

    def test_price_improvement_and_new_stake_are_visible(self):
        case = changed()
        find(case, 5.4, "inventory_point")["facts"]["point"].update(
            items=[[0, "B", 4, 1], [1, "A", 1, 1]], mask="++".ljust(60, ".")
        )
        find(case, 5.8, "inventory_point")["facts"]["point"].update(
            items=[[0, "B", 4, 1], [1, "A", 1, 1], [2, "B", 3, 1]], mask="+++".ljust(60, ".")
        )
        badges(case, 5.1, 7, 1)
        case["forecast"]["best_loop"]["orders"][1]["offered"] = 6
        w = sequence(case)
        self.assertEqual(w["progress"]["orders"][0]["comparison"]["increases"], dict(A=1, B=7))
        self.assertEqual(w["cards"][1]["offered"], 7)
        self.assertFalse(projection(case)["totals"])

    def test_pending_or_conflicting_delivery_does_not_augment_known_progress(self):
        case = changed()
        first = find(case, 5.8, "inventory_point")
        replay = deepcopy(first)
        replay["id"] = "new envelope"
        replay["facts"]["point"]["items"][0][2] = 1
        case["evidence"].append(replay)
        steps = sequence(case)["progress"]["orders"]
        self.assertIsNone(steps[0].get("comparison"))
        self.assertEqual(steps[1]["comparison"]["increases"], {"A": 8})
