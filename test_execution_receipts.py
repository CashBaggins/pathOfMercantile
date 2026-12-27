"""Synthetic serial routes. No game, persistent profile or external data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import execution_lifecycle as lifecycle
import execution_performance as performance
from execution_shadow import Shadow
from test_execution_replay import t, find
import trade_log


def delayed(wait=90):
    rows = []
    legs = [
        dict(give="A", take="B", offered=12, requested=15, fee=150),
        dict(give="B", take="A", offered=13, requested=16, fee=160),
    ]
    alert = dict(
        timestamp=t(1),
        session="scan",
        scan_id=1,
        best_loop=dict(orders=legs),
        gold_read=dict(session="g", balance=500),
    )

    def put(sec, kind, source, **facts):
        rows.append(dict(at=t(sec), kind=kind, source=source, id=f"{kind}/{sec}", facts=facts))

    def bag(sec, a, b, duration=0.3):
        put(
            sec + duration,
            "context",
            "gold_states",
            session="g",
            area="Hideout",
            panel="exchange",
            start=t(sec),
            stop=t(sec + duration),
            focus="foreground",
            bag=dict(counts=dict(A=a, B=b)),
        )

    def panel(sec, label=None, **fields):
        put(
            sec,
            "panel",
            "order_cards",
            session="g",
            visible_count=int(bool(label)),
            empty_counter=not label,
            cards=[None] if label else [],
        )
        if label:
            put(
                sec,
                "card",
                "order_cards",
                session="g",
                slot="s",
                label=label,
                **fields,
                field_visibility={
                    k: "visible" if v is not None else "unreadable"
                    for k, v in dict(fields, label=label).items()
                },
            )

    def check(sec, a, previous):
        audit = dict(
            at=t(sec),
            beforeAt=t(0),
            before=dict(A=previous, B=0),
            bag=dict(A=0, B=0),
            stash=dict(A=a, B=0),
            warnings=[],
        )
        put(
            sec,
            "inventory",
            "wealth_log",
            baseline_join=False,
            row=dict(Event="Inventory", ScanID=1, A=a, B=0, BalanceRead=json.dumps(audit)),
        )

    put(
        1,
        "ledger",
        "wealth_log",
        baseline_join=True,
        sizing_matches=True,
        row=dict(Event="Scan", A=12, B=0, ScanID=1),
    )
    for sec, net, balance in [(4, -150, 350), (5, 20, 370), (10, -170, 200)]:
        put(
            sec,
            "gold",
            "wallet",
            segment="g",
            visibility="visible",
            crossed_areas=[],
            context="hideout",
            area="Hideout",
            net=net,
            balance=balance,
            previous_utc=t(sec - 0.25),
        )
    panel(3)
    bag(3, 12, 0)
    first = dict(give="A", take="B", offered=12, requested=15)
    panel(4.1, "listed", **first, buy_badge=5, sell_badge=8)
    panel(
        4.4,
        "completed",
        **first,
        buy_badge=13,
        sell_badge=2,
        occluded=True,
        ambiguous=True,
        reasons=["incomplete_view", "terminal_counters"],
    )
    bag(4.5, 0, 0)
    bag(5, 2, 0)
    bag(5.5, 2, 6)
    bag(6, 2, 13)
    panel(6.5)
    panel(9)
    bag(9.5, 2, 13, 0.5)
    second = dict(
        give=None,
        take="A",
        offered=13,
        requested=17,
        sell_badge=None,
        ambiguous=True,
        reasons=["give", "sell_badge"],
    )
    panel(10.2, "listed", **second, buy_badge=None)
    bag(10.3, 2, 0)
    check(13, 2, 12)
    put(14, "gap", "exchange_spool", reason="away")
    panel(wait, "completed", **second, buy_badge=17)
    bag(wait, 0, 0)
    panel(wait + 0.5)
    bag(wait + 1, 17, 0)
    check(wait + 3, 19, 2)
    return dict(attempt_id="one", forecast=alert, evidence=rows, recorder_sessions=True)


class ReceiptRecovery(TestCase):
    def test_delayed_and_replayed_once_with_returns_and_changed_price(self):
        case = delayed(90000)
        original = json.dumps(case)
        identities = set()
        for sec, state in (
            (13, "listed"),
            (89999, "listed"),
            (90000, "awaiting_collection"),
            (90001, "awaiting_collection"),
            (90002, "awaiting_wallet"),
        ):
            early = lifecycle.interpret(case, t(sec))
            self.assertEqual(early["status"], state)
            identities.add(early["orders"][-1]["order_id"])
            self.assertFalse(early.get("totals") or early.get("exchange_only"))
        view = lifecycle.interpret(case, t(90003))
        self.assertEqual(identities, {view["orders"][-1]["order_id"]})
        self.assertEqual(view["status"], "route_observed", view)
        self.assertEqual(view["route"]["disposition"], "completed")
        self.assertEqual(view["bounds"]["interim_ids"], ["inventory/13"])
        self.assertEqual(
            view["exchange_only"], dict(net=dict(A=7, B=0), gross=320, credits=20, net_gold=300)
        )
        self.assertEqual(view["orders"][0]["spent"], 10)
        self.assertEqual(view["orders"][0]["partials"][0]["received"], 5)
        self.assertEqual(view["orders"][1]["requested"], 17)
        self.assertEqual(view["orders"][1]["terminal_bounds"], [t(10.2), t(90000)])
        self.assertTrue(view["orders"][1]["input_identity"])
        self.assertEqual(json.dumps(case), original)
        self.assertIsNone(view["totals"])
        with self.assertRaises(ValueError):
            performance.receipt(view)
        case["evidence"] *= 2
        self.assertEqual(view, lifecycle.interpret(case, t(90003)))

    def test_unsafe_paths_never_resolve(self):
        for name in (
            "map",
            "held",
            "other_fee",
            "extra_card",
            "contradiction",
            "missing_input",
            "different_session",
            "wrong_interim",
            "no_pickup",
            "no_credit",
            "cancelled",
            "swap_after_check",
            "new_scan",
            "duplicate_post",
            "reused_id",
            "wrong_fee",
        ):
            with self.subTest(name=name):
                case = delayed()
                rows = case["evidence"]

                def facts(sec, kind):
                    return find(case, sec, kind)["facts"]

                if name == "map":
                    facts(90.3, "context")["area"] = "Map"
                elif name == "held":
                    facts(90.3, "context")["bag"]["held"] = True
                elif name == "other_fee":
                    rows.append(dict(find(case, 10, "gold"), at=t(22), id="spend"))
                elif name == "extra_card":
                    facts(90, "panel")["visible_count"] = 2
                elif name == "contradiction":
                    facts(90, "card")["give"] = "X"
                elif name == "missing_input":
                    rows.remove(find(case, 10.6, "context"))
                elif name == "different_session":
                    facts(90, "card")["session"] = "new"
                elif name == "wrong_interim":
                    facts(13, "inventory")["row"]["A"] = 1
                elif name == "no_pickup":
                    rows.remove(find(case, 91.3, "context"))
                elif name == "no_credit":
                    rows.remove(find(case, 5, "gold"))
                elif name == "cancelled":
                    facts(90, "card")["label"] = "cancelled"
                elif name == "swap_after_check":
                    rows.append(dict(find(case, 9, "panel"), id="clear", at=t(79)))
                elif name == "new_scan":
                    rows.append(dict(find(case, 1, "ledger"), id="later", at=t(15)))
                elif name == "duplicate_post":
                    rows.append(dict(find(case, 10, "gold"), id="duplicate"))
                elif name == "reused_id":
                    rows.append(dict(find(case, 10, "gold"), at=t(12)))
                elif name == "wrong_fee":
                    facts(10, "gold").update(net=-160, balance=210)
                v = lifecycle.interpret(case, t(100))
                self.assertFalse(v.get("exchange_only") or v.get("totals"), name)

    def test_competing_attempts_revoke_both(self):
        case = delayed()
        views = {k: lifecycle.interpret(dict(case, attempt_id=k), t(93)) for k in ("one", "two")}
        self.assertEqual(set(lifecycle.conflicts(views)), set(views))
        for v in views.values():
            self.assertFalse(v.get("exchange_only"))
            self.assertEqual(v["confidence"], "conflict")

    def test_log_row_is_only_a_cross_reference(self):
        with TemporaryDirectory() as tmp, Shadow(Path(tmp), now=t(0)) as worker:
            case = delayed()
            alert = case["forecast"]
            aid = worker.j.start(worker.scope, alert)
            view = lifecycle.interpret(dict(case, attempt_id=aid), t(93))
            original = json.dumps(view)
            row = dict(
                ScanID="1",
                Session="scan",
                AlertUTC=t(1),
                Prediction=json.dumps(alert),
                Status="Matched",
                ActualNet=json.dumps(dict(A=7, B=0)),
                Charged="320",
                Refunded="20",
            )
            trade_log.store(worker.profile, row)
            path = trade_log.ledger(worker.profile)
            old = path.read_bytes()
            for _ in range(2):
                worker.render({aid: view})
            self.assertEqual(json.dumps(view), original)
            self.assertIn(
                "same attempt, count once", (worker.root / "Journal.md").read_text(encoding="utf8")
            )
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(len(trade_log.history(worker.profile)), 1)
            self.assertIsNone(view["totals"])
            saved = trade_log.history(worker.profile)[0]
            trade_log.store(
                worker.profile, dict(saved, Status="Verified", Charged="330"), previous=saved
            )
            self.assertIn("amounts disagree", worker._log_links({aid: view})[aid])
            self.assertNotIn("log_trade", view)
            other = worker.j.start(worker.scope, dict(alert, session="other"))
            self.assertFalse(worker._log_links({other: view}))

    def test_obscured_final_sample_cannot_undo_or_create_identity(self):
        from test_execution_continuation import interrupted

        case = interrupted()
        last = max((r for r in case["evidence"] if r["kind"] == "card"), key=lambda r: r["at"])
        card = last["facts"]
        card.update(
            occluded=True,
            reasons=["sell_badge", "incomplete_view"],
            field_visibility=dict.fromkeys(("give", "take", "offered", "requested", "label"), "visible"),
        )
        self.assertEqual(len(lifecycle.interpret(case, t(18))["orders"]), 3)
        card["slot"] = "other"
        self.assertLess(len(lifecycle.interpret(case, t(18))["orders"]), 3)
