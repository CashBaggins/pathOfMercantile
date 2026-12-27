"""Synthetic personal order, bag and history controls. No game or live profile."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

import execution_lifecycle as lifecycle
import trade_log
from test_execution_window import sample, with_listing, paired
from test_execution_replay import find, t


def point(case, when, serial, counts, *, source="inventory_v1", available=None):
    items = [[i, name, qty, 1] for i, (name, qty) in enumerate(counts)]
    mask = "".join("+" if q else "q" for _, q in counts).ljust(60, ".")
    facts = dict(
        session="g",
        captured=t(when),
        received=t(when + 0.01),
        available=t(available or when + 0.01),
        focus="foreground",
        host_area="Hideout",
        host_panel="exchange",
        host_seed="1",
        point=dict(id=f"probe/{serial}", opening="one", panel="bag", items=items, mask=mask),
    )
    row = dict(id=f"{source}/{serial}", at=t(when), kind="inventory_point", source=source, facts=facts)
    case["evidence"].append(row)
    return row


def badges(case, at, take, give):
    f = find(case, at, "card")["facts"]
    for name, value in (("buy_badge", take), ("sell_badge", give)):
        f[name] = value
        f["field_visibility"][name] = "visible" if value is not None else "unreadable"


def repeat(case, at, later, kind):
    event = deepcopy(find(case, at, kind))
    event.update(at=t(later), id=f"{kind}/{later}")
    case["evidence"].append(event)
    return event["facts"]


def split():
    case = sample()
    badges(case, 5.1, 7, 0)
    point(case, 5.2, 1, [])
    point(case, 5.4, 2, [("B", 4)])
    point(case, 5.8, 3, [("B", 4), ("B", 3)])
    return case


def read(case, now=16):
    v = lifecycle.interpret(case, t(now))
    assert v["totals"] is None and not v.get("exchange_only") and v["route"]["disposition"] != "completed"
    return v["review_window"]["progress"]["orders"][0]


def interrupted():
    case = sample()
    paired(case)

    def receipt(at, source=None):
        audit = dict(
            at=t(at),
            before=dict(A=5, B=0),
            bag=dict(A=5, B=0),
            stash=dict(A=0, B=0),
            coverage=dict(panel="currency"),
            warnings=[],
        )
        if source:
            audit.update(
                source=source,
                coverage=dict(panel=source, partial_at=t(at), confirmed=["A", "B"]),
                warnings=["Other item"],
                blocked=[],
            )
        case["evidence"].append(
            dict(
                id=f"read/{at}",
                at=t(at),
                kind="inventory",
                source="wealth_log",
                facts=dict(
                    baseline_join=False,
                    row=dict(Event="Inventory", ScanID=1, A=5, B=0, BalanceRead=json.dumps(audit)),
                ),
            )
        )

    receipt(0)
    receipt(7.5, "currency_partial")
    return case


def missed_card():
    case = interrupted()
    orders = case["forecast"]["best_loop"]["orders"]
    orders[0]["take"] = "C"
    find(case, 5.1, "card")["facts"]["take"] = "C"
    orders.insert(1, dict(give="C", take="B", offered=7, requested=7, fee=70))
    for event in case["evidence"]:
        if event["source"] == "wealth_log":
            row = event["facts"]["row"]
            row["C"] = row.pop("B")
            if "BalanceRead" in row:
                audit = json.loads(row["BalanceRead"])
                for k in ("before", "bag", "stash"):
                    audit[k]["C"] = audit[k].pop("B")
                if "confirmed" in audit["coverage"]:
                    audit["coverage"]["confirmed"] = ["A", "C"]
                row["BalanceRead"] = json.dumps(audit)
    find(case, 7, "context")["facts"]["bag"]["counts"] = {"C": 7}
    repeat(case, 5, 8.5, "gold").update(previous_utc=t(8.3), balance=360)
    find(case, 10, "gold")["facts"]["balance"] = 280
    find(case, 10.1, "card")["facts"].update(give=None, reasons=["give"])
    point(case, 8.6, 1, [("B", 7)])
    point(case, 8.8, 2, [("B", 7)])
    return case


class Progress(TestCase):
    def test_intermediate_is_its_own_snapshot_and_not_a_receipt(self):
        case = interrupted()
        view = lifecycle.interpret(case, t(16))
        self.assertIn("conflicting partial balances", view["issues"])
        self.assertNotIn("review_window", view)
        self.assertFalse(view["totals"])
        self.assertNotEqual(view["route"]["disposition"], "completed")
        import execution_shadow

        earlier = deepcopy(view)
        earlier.pop("review_fragments")
        self.assertNotEqual(execution_shadow.digest(view), execution_shadow.digest(earlier))
        snapshots = view["review_fragments"]["wallet"]
        self.assertTrue(snapshots["snapshots_only"])
        self.assertEqual(snapshots["partial_checks"][0]["confirmed"]["A"], 5)
        self.assertEqual(snapshots["delta"], dict(A=3, B=0))
        for mutate in ("session", "map", "overlap", "withdrawal", "missing", "edit"):
            copy = deepcopy(case)
            if mutate == "session":
                find(copy, 10, "gold")["facts"]["segment"] = "other"
            elif mutate == "map":
                repeat(copy, 7, 8, "context").update(start=t(7.8), stop=t(8), area="MapOther")
            elif mutate == "overlap":
                find(copy, 10.1, "panel")["facts"]["visible_count"] = 2
            elif mutate == "withdrawal":
                find(copy, 10, "gold")["facts"]["balance"] = 349
            elif mutate == "missing":
                copy["evidence"].remove(find(copy, 15, "inventory"))
            else:
                row = find(copy, 15, "inventory")["facts"]["row"]
                row["BalanceRead"] = json.dumps(dict(json.loads(row["BalanceRead"]), partial_edit=True))
            self.assertNotIn("review_fragments", lifecycle.interpret(copy, t(16)), mutate)

    def test_skipped_panel_keeps_unpaired_charge_separate_from_named_stack(self):
        case = missed_card()
        view = lifecycle.interpret(case, t(16))
        evidence = view["review_fragments"]
        self.assertEqual(evidence["unpaired"], ["gold/8.5"])
        self.assertEqual(evidence["transit"]["B"]["quantity"], 7)
        self.assertIsNone(evidence["cards"][-1]["give"])
        self.assertNotIn("B", evidence["wallet"]["delta"])
        self.assertEqual(len(view["orders"]), 1)
        self.assertFalse(view["totals"])
        self.assertIn(
            "without a personal card", " ".join(trade_log.review_packet(view, case["forecast"])["lines"])
        )
        case["evidence"] *= 2
        self.assertEqual(lifecycle.interpret(case, t(16))["review_fragments"], evidence)
        strong = dict(orders=[], first_debit_id="gold/8.5", totals={"untouched": True})
        self.assertEqual(set(lifecycle.conflicts(dict(review=view, other=strong))), {"review"})
        self.assertTrue(evidence["disputed"])
        self.assertIsNone(trade_log.review_packet(view, case["forecast"]))
        for change in ("different tier", "unknown", "late", "new session", "other post"):
            copy = missed_card()
            facts = find(copy, 8.8, "inventory_point")["facts"]
            if change == "different tier":
                facts["point"]["items"][0][1] = "similar"
            if change == "unknown":
                facts["point"]["items"][0][2] = None
            if change == "late":
                facts["available"] = t(20)
            if change == "new session":
                facts["session"] = "other"
            if change == "other post":
                find(copy, 10.1, "card")["facts"]["give"] = "elsewhere"
            trial = lifecycle.interpret(copy, t(16))
            self.assertNotIn("review_fragments", trial, change)
            self.assertFalse(trial["totals"])
            if change == "late":
                self.assertIn("review_fragments", lifecycle.interpret(copy, t(20)))

    def test_late_receipt_redelivery_and_split(self):
        case = split()
        third = find(case, 5.8, "inventory_point")
        third["facts"]["available"] = t(20)
        self.assertFalse(read(case)["agreement"])
        result = read(case, 20)
        self.assertEqual([m["increase"] for m in result["movements"]], [4, 3])
        self.assertEqual(result["agreement"]["take"]["quantity"], 7)
        self.assertEqual(result["movements"][-1]["available"], t(20))
        case["evidence"] *= 2
        case["evidence"].reverse()
        self.assertEqual(result, read(case, 20))
        case["evidence"].append(dict(third, id="redelivery"))
        self.assertEqual(result, read(case, 20))
        bad = deepcopy(third)
        bad["id"] = "altered"
        bad["facts"]["point"]["items"][1][2] = 8
        case["evidence"].append(bad)
        self.assertFalse(read(case, 20)["agreement"])

    def test_later_unreadable_probe_preserves_sighting_without_increment(self):
        case = sample()
        point(case, 5.4, 1, [("A", 1)])
        point(case, 5.5, 2, [("A", None)], source="inventory_probe_v1")
        view = lifecycle.interpret(case, t(16))
        step = view["review_window"]["progress"]["orders"][0]
        self.assertEqual([o["stacks"] for o in step["observations"]], [[[0, 1]], [[0, None]]])
        self.assertFalse(step["movements"])
        lines = trade_log.review_packet(view, case["forecast"])["lines"]
        self.assertIn("seen in bag 1 A (later count unclear)", " ".join(lines))
        self.assertFalse(view["totals"])

    def test_gap_between_valid_rises_breaks_sum_and_stale_badge(self):
        for split_cause in ("away", "drop", "new opening"):
            case = split()
            point(case, 5.5, 3, [("B", 3 if split_cause == "drop" else 4)])
            find(case, 5.8, "inventory_point")["id"] = "inventory_v1/4"
            last = find(case, 5.8, "inventory_point")["facts"]["point"]
            last["id"] = "probe/4"
            if split_cause == "drop":
                last["items"][0][2] = 3
            elif split_cause == "away":
                case["evidence"].append(
                    dict(
                        id="gap", at=t(5.45), source="exchange_spool", kind="gap", facts=dict(reason="away")
                    )
                )
            else:
                last["opening"] = find(case, 5.5, "inventory_point")["facts"]["point"]["opening"] = "next"
            leg = read(case)
            self.assertEqual([m["increase"] for m in leg["movements"]], [4, 3])
            self.assertFalse(leg["agreement"])
            self.assertEqual(leg["movements"][-1]["chain_start"], t(5.5))

    def test_primary_only_and_hidden_first_badge(self):
        case = split()
        point(case, 5.45, 7, [("B", 4)], source="inventory_probe_v1")
        badges(case, 5.1, None, 0)
        for kind in ("panel", "card"):
            repeat(case, 5.1, 5.5, kind)
        badges(case, 5.5, 3, 0)
        point(case, 5.6, 4, [("B", 4)])
        find(case, 5.8, "inventory_point")["facts"]["point"]["id"] = "probe/5"
        first = read(case)
        self.assertEqual([m["increase"] for m in first["movements"]], [4, 3])
        self.assertEqual(first["agreement"]["take"]["quantity"], 3)
        self.assertEqual(first["badges"]["buy_badge"][0]["at"], t(5.5))

    def test_late_fee_and_new_badge_cannot_erase_increase(self):
        case = split()
        find(case, 5, "gold")["at"] = t(5.15)
        for k in ("card", "panel"):
            repeat(case, 5.1, 5.3, k)
        badges(case, 5.3, 3, 0)
        badges(case, 5.1, None, 0)
        before = read(case)
        badges(case, 5.1, 7, 0)
        after = read(case)
        for leg in (before, after):
            self.assertEqual([m["increase"] for m in leg["movements"]], [4, 3])
        self.assertEqual(before["agreement"]["take"]["quantity"], 3)
        self.assertEqual(after["agreement"]["take"]["quantity"], 7)
        case["evidence"].append(
            dict(id="away", at=t(5.17), source="exchange_spool", kind="gap", facts=dict(reason="away"))
        )
        interrupted = read(case)
        self.assertEqual([m["increase"] for m in interrupted["movements"]], [4, 3])
        self.assertEqual(interrupted["agreement"]["take"]["quantity"], 3)

    def test_covered_and_zero_are_distinct(self):
        for q in (None, 0):
            case = split()
            badges(case, 5.1, q, 0)
            leg = read(case)
            self.assertEqual("buy_badge" in leg["badges"], q == 0)
            self.assertFalse(leg["agreement"])
        case = split()
        for k in ("card", "panel"):
            repeat(case, 5.1, 5.5, k)
        badges(case, 5.1, 4, 0)
        badges(case, 5.5, 7, 0)
        self.assertTrue(read(case)["counter_conflict"])
        self.assertFalse(read(case)["movements"])

    def test_bounded_change_needs_counter_transition(self):
        case = sample()
        badges(case, 5.1, 7, 0)
        find(case, 6, "panel")["at"] = t(8)
        point(case, 5.2, 1, [])
        point(case, 7.1, 2, [("B", 7)])
        self.assertFalse(read(case)["movements"])
        for k in ("card", "panel"):
            repeat(case, 5.1, 6.6, k)
        badges(case, 6.6, 3, 0)
        self.assertEqual(read(case)["movements"][0]["basis"], "counter transition")
        case["evidence"].append(
            dict(id="away", at=t(6), source="exchange_spool", kind="gap", facts=dict(reason="away"))
        )
        self.assertFalse(read(case)["movements"])

    def test_interrupted_and_unrelated_changes(self):
        for changes in (
            dict(session="x"),
            dict(focus="away"),
            dict(host_panel="stash"),
            dict(host_area="MapBeach"),
            dict(host_seed="2"),
        ):
            case = split()
            find(case, 5.4, "inventory_point")["facts"].update(changes)
            self.assertFalse(read(case)["movements"])
        for change in (dict(opening="next"), dict(cursor=True), dict(gap=True), dict(held=True)):
            case = split()
            find(case, 5.4, "inventory_point")["facts"]["point"].update(change)
            self.assertFalse(read(case)["movements"])
        case = sample()
        point(case, 5.2, 1, [])
        point(case, 5.4, 2, [("B", 7), ("loot", 1)])
        self.assertFalse(read(case)["movements"])
        case = sample()
        point(case, 6.2, 1, [])
        point(case, 6.3, 2, [("B", 7)])
        self.assertFalse(read(case)["movements"])

    def test_two_named_reads_only_for_missing_aggregate(self):
        case = split()
        case["evidence"].remove(find(case, 7, "context"))
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))
        point(case, 5.9, 4, [("B", 4), ("B", 3)])
        view = lifecycle.interpret(case, t(16))
        self.assertEqual(view["review_window"]["unobserved"], ["B"])
        self.assertNotIn("B", view["review_window"]["wallet"]["delta"])
        self.assertEqual(len(view["review_window"]["stack_proofs"]["B"]), 2)
        self.assertFalse(view["totals"])
        find(case, 5.9, "inventory_point")["facts"]["point"]["opening"] = "new"
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))

    def test_partial_and_returned_principal_relist(self):
        case, _ = with_listing(3, 3)
        paired(case)
        badges(case, 5.1, 6, 1)
        point(case, 5.2, 1, [])
        point(case, 5.4, 2, [("B", 6)])
        point(case, 5.6, 3, [("B", 6), ("A", 1)])
        repeat(case, 5, 6.2, "gold").update(previous_utc=t(6.1), balance=440, net=10)
        repeat(case, 5, 7, "gold").update(previous_utc=t(6.9), balance=430, net=-10)
        repeat(case, 5.1, 7.1, "card").update(offered=1, requested=1)
        badges(case, 7.1, 1, 0)
        repeat(case, 5.1, 7.1, "panel")
        repeat(case, 6, 8, "panel")
        view = lifecycle.interpret(case, t(16))
        w = view["review_window"]
        first, retry, _ = w["progress"]["orders"]
        self.assertEqual(first["partials"][0]["remaining"], 3)
        self.assertEqual(first["agreement"]["give"]["quantity"], 1)
        self.assertEqual(first["agreement"]["take"]["quantity"], 6)
        self.assertEqual(retry["possible_relist_of"], first["card_id"])
        self.assertEqual(retry["compatible_credit_id"], "gold/6.2")
        self.assertEqual([e["net"] for e in w["gold"]], [-70, 10, -10, -80])
        self.assertFalse(view["totals"])
        badges(case, 5.1, 6, None)
        self.assertNotIn("give", read(case)["agreement"])
        find(case, 7.1, "card")["facts"].update(offered=5, requested=7)
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))

    def test_claim_priority_and_conflicting_source(self):
        case = split()
        result = lifecycle.interpret(case, t(16))
        result.pop("collection", None)  # Review alone must yield to another confirmed claim.
        m = read(case)["movements"][-1]
        strong = dict(orders=[], collection=dict(claims=[m["claim"]]), totals={"good": True})
        self.assertEqual(set(lifecycle.conflicts(dict(first=result, second=strong))), {"first"})
        self.assertTrue(result["review_window"]["disputed"])
        self.assertIsNone(trade_log.review_packet(result, case["forecast"]))
        self.assertTrue(strong["totals"])
        duplicate = deepcopy(find(case, 5.1, "card"))
        duplicate["facts"]["offered"] = 2
        case["evidence"].append(duplicate)
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))

    def test_read_only_history_with_manual_and_shared_receipts(self):
        case = split()
        alert = case["forecast"]
        result = lifecycle.interpret(case, t(16))
        packet = trade_log.review_packet(result, alert)
        with tempfile.TemporaryDirectory() as tmp, patch("execution_shadow.folder", return_value=Path(tmp)):
            folder = Path(tmp)
            index = folder / "cohort.json"
            item = dict(scan=alert["scan_id"], trade_review=packet)
            index.write_text(json.dumps(dict(opportunities=[item])))
            self.assertIn("unbooked", " ".join(trade_log.display_lines(folder)))
            self.assertFalse(trade_log.ledger(folder).exists())
            row = dict(
                ScanID="1",
                AlertUTC=alert["timestamp"],
                Session=alert["session"],
                Status="Review",
                Prediction=json.dumps(alert),
                Evidence="{}",
            )
            self.assertEqual(len(trade_log._reviews(folder, [row])), 1)
            for other in [
                dict(row, Status="Verified"),
                dict(row, Prediction="{}"),
                dict(row, ScanID="2", Evidence=json.dumps(dict(at=t(15)))),
                dict(
                    row,
                    ScanID="2",
                    Evidence=json.dumps(
                        dict(gold=[dict(segment="g", observed_utc=t(5).replace("+00:00", "Z"), net=-70)])
                    ),
                ),
            ]:
                self.assertFalse(trade_log._reviews(folder, [other]))
            index.write_text(json.dumps(dict(opportunities=[item, dict(item, scan=3)])))
            self.assertFalse(trade_log._reviews(folder, []))
            index.write_text("{")
            self.assertFalse(trade_log._reviews(folder, []))
