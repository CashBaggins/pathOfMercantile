"""Synthetic paired review examples. No live services, files or user input."""
import json
from copy import deepcopy
from unittest import TestCase

import execution_lifecycle as lifecycle
from test_execution_replay import t, find


def sample():
    plan = [
        dict(give="A", take="B", offered=5, requested=7, fee=70),
        dict(give="B", take="A", offered=7, requested=8, fee=80),
    ]
    alert = dict(
        timestamp=t(1),
        session="desk",
        scan_id=1,
        best_loop=dict(orders=plan),
        gold_read=dict(session="g", balance=500),
    )
    rows = []

    def add(sec, kind, source, **facts):
        rows.append(dict(id=f"{kind}/{sec}", at=t(sec), kind=kind, source=source, facts=facts))

    def panel(sec, leg=None):
        add(
            sec,
            "panel",
            "order_cards",
            session="g",
            visible_count=int(leg is not None),
            empty_counter=leg is None,
            cards=[] if leg is None else [None],
        )
        if leg is not None:
            fields = {k: v for k, v in plan[leg].items() if k != "fee"}
            fields["label"] = "completed"
            add(
                sec,
                "card",
                "order_cards",
                session="g",
                slot="x",
                **fields,
                field_visibility=dict.fromkeys(fields, "visible"),
            )

    add(
        1,
        "ledger",
        "wealth_log",
        baseline_join=True,
        sizing_matches=True,
        row=dict(Event="Scan", ScanID=1, A=5),
    )
    for sec, leg, balance in [(5, 0, 430), (10, 1, 350)]:
        panel(sec - 1)
        add(
            sec,
            "gold",
            "wallet",
            previous_utc=t(sec - 0.5),
            visibility="visible",
            context="hideout",
            area="Hideout",
            net=-plan[leg]["fee"],
            balance=balance,
            crossed_areas=[],
            segment="g",
        )
        panel(sec + 0.1, leg)
        panel(sec + 1)
    add(
        7,
        "context",
        "gold_states",
        session="g",
        panel="exchange",
        area="Hideout",
        focus="foreground",
        start=t(6.5),
        stop=t(7),
        bag=dict(counts={"B": 7}),
    )
    audit = dict(
        at=t(15),
        beforeAt=t(0),
        before=dict(A=5),
        bag=dict(A=8),
        stash=dict(A=0),
        coverage=dict(panel="currency"),
        warnings=[],
    )
    add(
        15,
        "inventory",
        "wealth_log",
        baseline_join=False,
        row=dict(Event="Inventory", ScanID=1, A=8, BalanceRead=json.dumps(audit)),
    )
    return dict(attempt_id="alpha", forecast=alert, evidence=rows, recorder_sessions=True)


def paired(case):
    find(case, 1, "ledger")["facts"]["row"]["B"] = 0
    closing = find(case, 15, "inventory")["facts"]["row"]
    closing["B"] = 0
    audit = json.loads(closing["BalanceRead"])
    audit["before"]["B"] = audit["stash"]["B"] = audit["bag"]["B"] = 0
    closing["BalanceRead"] = json.dumps(audit)


class ReviewWindows(TestCase):
    def test_intermediate_in_bag_is_not_a_paired_measurement(self):
        case = sample()
        case["evidence"] *= 2
        early = lifecycle.interpret(case, t(14))
        self.assertNotIn("review_window", early)
        view = lifecycle.interpret(case, t(15))
        window = view["review_window"]
        self.assertEqual(window["wallet"]["delta"], {"A": 3})
        self.assertEqual(window["unobserved"], ["B"])
        self.assertEqual(window["bag"], {"B": "context/7"})
        self.assertEqual([r["leg"] for r in window["cards"]], [1, 2])
        self.assertFalse(view.get("exchange_only") or view["totals"])
        self.assertNotEqual(view["route"]["disposition"], "completed")
        self.assertEqual(view, lifecycle.interpret(case, t(20000)))

    def test_counter_missing_does_not_turn_inferred_request_into_fill(self):
        case = sample()
        find(case, 5.1, "card")["facts"]["requested"] = None
        find(case, 5.1, "card")["facts"]["buy_badge"] = 2
        # Use covered balances here. A sparse bridge needs a named stack and
        # independently legible quantities on both sides.
        paired(case)
        card = lifecycle.interpret(case, t(17))["review_window"]["cards"][0]
        self.assertEqual(card["fee_units"], 7)
        self.assertIsNone(card["requested"])
        self.assertNotIn("received", card)

    def test_conflict_is_local_to_the_review(self):
        case = sample()
        a = lifecycle.interpret(case, t(16))
        b = deepcopy(a)
        b["attempt_id"] = "beta"
        lifecycle.conflicts({"a": a, "b": b})
        for item in (a, b):
            self.assertTrue(item["review_window"]["disputed"])
        a = lifecycle.interpret(case, t(16))
        b = dict(orders=[], totals={"test": 1}, bounds={"end": t(15)})
        self.assertEqual(set(lifecycle.conflicts({"a": a, "b": b})), {"a"})
        self.assertTrue(a["review_window"]["disputed"])
        self.assertEqual(b["totals"], {"test": 1})

    def test_changed_start_requires_independent_editor(self):
        case = sample()
        paired(case)
        leg = case["forecast"]["best_loop"]["orders"][0]
        actual = dict(leg)
        leg.update(requested=6, fee=60)
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))
        case["evidence"].append(
            dict(
                at=t(4),
                id="edited",
                source="editor_feed",
                kind="editor",
                facts=dict(session="g", ready=True, observed=actual),
            )
        )
        got = lifecycle.interpret(case, t(16))
        self.assertEqual(got["review_window"]["cards"][0]["editor_id"], "edited")
        self.assertIsNone(got["totals"])
        actual["offered"] += 1
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))

    def test_gapped_net_and_repost_remain_separate_from_charges(self):
        case = sample()
        first = find(case, 5.1, "card")["facts"]
        first["sell_badge"] = 1
        first["field_visibility"]["sell_badge"] = "visible"
        find(case, 5, "gold")["facts"].update(visibility="gap", previous_utc=t(3), net=-60, balance=440)
        case["evidence"].remove(find(case, 7, "context"))
        for sec, kind in ((5.1, "card"), (5.1, "panel"), (5, "gold"), (6, "panel")):
            extra = deepcopy(find(case, sec, kind))
            extra.update(at=t(sec + 2), id="second/" + extra["id"])
            case["evidence"].append(extra)
            if kind == "card":
                extra["facts"].update(offered=1, requested=1, sell_badge=0)
            if kind == "gold":
                extra["facts"].update(previous_utc=t(6.8), net=-10, balance=430, visibility="visible")
        # This fixture covers the intermediate explicitly. The closing zero
        # cannot identify which gross movements fell inside a visibility gap.
        paired(case)
        find(case, 5, "gold")["at"] = t(5.25)
        result = lifecycle.interpret(case, t(16))
        w = result["review_window"]
        self.assertEqual([r["leg"] for r in w["cards"]], [1, 1, 2])
        self.assertFalse(w["gold"][0]["direct"])
        self.assertNotIn("fee_units", w["cards"][0])
        self.assertFalse(result.get("exchange_only") or result["totals"])
        first["sell_badge"] = 0
        self.assertNotIn("review_window", lifecycle.interpret(case, t(16)))

    def test_no_link(self):
        for sec, kind, changes in [
            (5.1, "card", dict(take="X")),
            (5.1, "card", dict(offered=6)),
            (5.1, "card", dict(label="cancelled")),
            (10.1, "card", dict(label="listed")),
            (10.1, "card", dict(session="other")),
            (10.1, "card", dict(ambiguous=True)),
            (10.1, "panel", dict(visible_count=2)),
            (5, "gold", dict(balance=427)),
            (7, "context", dict(area="Map")),
            (7, "context", dict(bag={"counts": {"B": 6}})),
            (10, "gold", dict(visibility="gap")),
            (10, "gold", dict(segment="other")),
            (1, "ledger", dict(sizing_matches=False)),
            (5, "gold", dict(visibility="gap")),
        ]:
            with self.subTest(sec=sec, kind=kind, changes=changes):
                case = sample()
                find(case, sec, kind)["facts"].update(changes)
                view = lifecycle.interpret(case, t(16))
                self.assertNotIn("review_window", view)
                self.assertFalse(view.get("exchange_only") or view["totals"])
