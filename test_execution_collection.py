"""Offline inventory point and terminal card controls. All writable profiles are disposable."""
from contextlib import closing
from copy import deepcopy
import gzip
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from execution_lifecycle import conflicts, interpret
from execution_shadow import Shadow, shifted
from execution_evidence import Journal
from execution_sources import import_telemetry
from test_execution_replay import t, find
from test_execution_routes import event
from test_execution_support import interrupted
import test_execution_shadow as fx
from test_execution_acceptance import feed, exercise


def _load(name):
    with gzip.open(os.environ[name], "rt", encoding="utf8") as source:
        return json.load(source)


def _db(db, section):
    for table, group in [("gold_states", "states"), ("wallet", "wallet")]:
        sample = section[group][0]
        names = [k for k in sample if k.isidentifier()]
        assert len(names) == len(sample)
        db.execute(f"CREATE TABLE {table}({','.join(names)})")
        db.executemany(
            f"INSERT INTO {table} VALUES({','.join('?' for _ in names)})",
            [[row[k] for k in names] for row in section[group]],
        )
    db.commit()


def _read(section, original):
    with TemporaryDirectory() as d:
        path = Path(d) / "source.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            _db(db, section)
        with Journal(Path(d) / "test.sqlite3") as journal:
            aid = journal.start("test", original["forecast"])
            for _ in range(2):
                import_telemetry(journal, aid, path, section["start"], section["end"])
            return list(journal._rows(aid)[0].values())


def case(name, corrected=False):
    fixture = _load(name)
    r = fixture["original"]
    if corrected:
        r["evidence"] = [e for e in r["evidence"] if e["source"] != "order_cards"] + fixture[
            "replacement_order_cards"
        ]
    section = _load("EXECUTION_PICKUP_CASE")[str(r["forecast"]["scan_id"])]
    raw = _read(section, r)
    points = [e for e in raw if e["kind"] == "inventory_point"]
    r["evidence"] += points
    return r, fixture["through"]


def sample(r, at, seq, amounts=(), *, held=None, source="inventory_v1"):
    mask = ["."] * 60
    items = []
    art = []
    for i, count in enumerate(amounts):
        if count is not None:
            mask[i] = "+"
            items.append([i, "B", count, 1])
    if held:
        mask[12] = "h"
        items.append([12, held, None, 0.99])
        art.append([12, "stable"])
    return event(
        r,
        at,
        "inventory_point",
        source,
        session="run",
        captured=t(at),
        received=t(at + 0.05),
        available=t(at + 0.05),
        host_area="HideoutA",
        host_seed="1",
        host_panel="exchange",
        focus="foreground",
        point=dict(
            id=f"reader/{seq}",
            opening="one",
            mask="".join(mask),
            items=items,
            art=art,
            panel="bag",
            held=bool(held),
            cursor=False,
        ),
    )["facts"]


def probe():
    r = interrupted()
    for e in r["evidence"]:
        if e["kind"] == "context":
            e["facts"].update(area="HideoutA", bag=None)
    return r


def moves(r):
    v = interpret(r, t(60))
    assert v["totals"] is None
    return v.get("collection", {}).get("withdrawals", [])


class Controls(TestCase):
    def test_simultaneous_currency_return_and_payout_one_order(self):
        r = fx.complete()
        for x in r["evidence"]:
            if x["kind"] == "context":
                x["facts"].update(area="HideoutA", bag=None)
        sample(r, 8.15, 1)["session"] = "g"
        f = sample(r, 8.55, 2, [13, 4])
        f["session"] = "g"
        f["point"]["items"][1][1] = "A"
        c = interpret(r, t(8.8))["collection"]
        self.assertEqual(c["orders"][0]["quantities"], dict(received=13, returned=4))
        self.assertEqual(len(c["claims"]), 1)
        self.assertFalse(c["complete"])
        event(r, 8.35, "panel", "order_cards", session="g", visible_count=2, cards=[{}, {}])
        self.assertFalse(interpret(r, t(8.8))["collection"]["withdrawals"])

    def test_after_gap_must_have_fresh_baseline_and_personal_card(self):
        r = probe()
        sample(r, 6.35, 1)
        event(
            r,
            6.5,
            "inventory_point",
            "inventory_v1",
            session="run",
            available=t(6.6),
            point=dict(gap="lost samples"),
        )
        sample(r, 6.65, 2, [2])
        sample(r, 6.9, 3, [6])
        self.assertEqual([m["quantity"] for m in moves(r)], [4])
        sample(r, 14.2, 4, [])
        sample(r, 14.55, 5, [2])
        self.assertEqual([m["quantity"] for m in moves(r)], [4])

    def test_first_session_post_and_fresh_return_session_grid(self):
        r = fx.interrupted()
        for e in r["evidence"]:
            if e["kind"] == "context":
                e["facts"].update(area="HideoutA", bag=None)
        for sec, i, amt in [(8.3, 1, []), (8.8, 2, [13]), (9, 3, [13, 4])]:
            f = sample(r, sec, i, amt)
            f["session"] = "returned"
        f["point"]["items"][1][1] = "A"
        v = interpret(r, t(9.2))
        self.assertEqual(v["collection"]["orders"][0]["quantities"], dict(received=13, returned=4))
        self.assertIsNone(v["totals"])
        self.assertFalse(v["collection"]["complete"])
        self.assertFalse(v["observed_credits"])
        find(r, 9, "gold")["facts"]["net"] += 1
        v = interpret(r, t(9.2))
        self.assertEqual(v["collection"]["orders"][0]["quantities"], dict(received=13))

    def test_reject_mismatched_recorder_and_expired_coverage(self):
        r = fx.complete()
        r["recorder_sessions"] = True
        find(r, 7, "card")["facts"]["session"] = "unrelated"
        find(r, 6, "card")["facts"]["session"] = "unrelated"
        self.assertFalse(moves(r))
        r = fx.complete()
        event(r, 9, "gap", "exchange_spool", reason="expired")
        self.assertFalse(moves(r))

    def test_states_recovery_improvement_and_cancelled_principal(self):
        r = fx.complete()
        self.assertEqual(interpret(r, t(7))["collection"]["orders"][0]["progress"], "partial fill")
        self.assertEqual(interpret(r, t(8))["collection"]["orders"][0]["progress"], "collectible")
        c = interpret(r, t(31))["collection"]
        self.assertTrue(c["complete"])
        self.assertEqual(
            [o["quantities"] for o in c["orders"]],
            [
                dict(received=13, returned=4),
                dict(received=7, returned=1),
                dict(returned=17),
                dict(received=11),
            ],
        )
        self.assertEqual(c["orders"][2]["card"], "cancelled")
        self.assertEqual(len(c["claims"]), len(c["withdrawals"]))
        v = interpret(fx.interrupted(), t(31))
        self.assertIsNone(v["totals"])
        self.assertEqual(v["collection"]["orders"][0]["quantities"], c["orders"][0]["quantities"])
        self.assertTrue(
            all(
                m["session"] == "returned" and m["bounds"][0] >= t(8)
                for m in v["collection"]["withdrawals"]
            )
        )

    def test_partial_split_stack_held_item_and_dual_observer(self):
        r = probe()
        for source in ("inventory_v1", "inventory_probe_v1"):
            sample(r, 6.35, 1, [10], held="C", source=source)
            sample(r, 6.6, 2, [13, 1], held="C", source=source)
        v = interpret(r, t(31))["collection"]
        self.assertEqual(v["orders"][0]["progress"], "partial withdrawal")
        self.assertEqual(v["withdrawals"][0]["cells"], [0, 1])
        sample(r, 6.9, 3, [13, 3], held="C")
        self.assertEqual([m["quantity"] for m in moves(r)], [4, 2])
        sample(r, 7.1, 4, [13, 4], held="C")
        self.assertEqual(moves(r), [])
        self.assertTrue(interpret(r, t(31))["collection"]["issues"])

    def test_delayed_delivery_duplicate_and_cross_attempt(self):
        r = probe()
        sample(r, 6.35, 1)
        sample(r, 6.65, 2, [6])["available"] = t(40)
        self.assertFalse(interpret(r, t(31))["collection"]["withdrawals"])
        one = moves(r)
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0]["bounds"], [t(6.35), t(6.65)])
        self.assertEqual(one[0]["available"], t(40))
        repeat = deepcopy(r["evidence"][-1])
        repeat["id"] = "new-delivery"
        repeat["facts"].update(available=t(41), received=t(7))
        repeat["facts"]["point"]["receipt"] = 7
        r["evidence"].append(repeat)
        self.assertEqual(moves(r), one)
        v = interpret(r, t(60))
        copy = deepcopy(v)
        copy.update(support={}, orders=[], bounds=None, first_debit_id=None)
        self.assertTrue(conflicts({"a": v, "b": copy}))
        for view in (v, copy):
            self.assertTrue(view["collection"]["disputed"])
            self.assertFalse(view["collection"]["withdrawals"])
        r["evidence"][-1] = deepcopy(r["evidence"][-1])
        r["evidence"][-1]["facts"]["point"]["items"][0][2] = 4
        self.assertFalse(moves(r))

    def test_unknowns_moves_spend_and_discontinuity(self):
        for mode in (
            "map",
            "town",
            "restart",
            "other reader",
            "late",
            "new opening",
            "out of focus",
            "cursor",
            "gap",
            "incomplete",
            "seed",
            "same item",
            "moved",
            "art",
            "second card",
            "purchase",
            "sale",
            "loot",
            "expired",
            "malformed",
            "spend",
            "away",
            "logoff",
        ):
            with self.subTest(mode=mode):
                r = probe()
                hold = "B" if mode == "same item" else "D"
                a = sample(r, 6.35, 1, [None, 6] if mode == "moved" else [], held=hold)
                b = sample(r, 6.65, 2, [6], held=hold)
                p = b["point"]
                if mode == "map":
                    a["host_area"] = b["host_area"] = "MapCemetery"
                if mode == "town":
                    b["host_area"] = "G1_town"
                if mode == "restart":
                    b["session"] = "other"
                if mode == "other reader":
                    p["id"] = "new/2"
                if mode == "late":
                    b["received"] = t(9)
                if mode == "new opening":
                    p["opening"] = "two"
                if mode == "out of focus":
                    b["focus"] = "background"
                if mode == "cursor":
                    p["cursor"] = True
                if mode == "gap":
                    p["context_gap"] = "lost"
                if mode == "incomplete":
                    a["point"]["mask"] = "?" + a["point"]["mask"][1:]
                if mode == "seed":
                    p["seed"] = 33
                if mode == "moved":
                    self.assertEqual(a["point"]["mask"][1], "+")
                if mode == "art":
                    p["art"][0][1] = "different"
                if mode == "second card":
                    event(r, 6.55, "panel", "order_cards", session="run", visible_count=2, cards=[])
                if mode in ("purchase", "sale", "loot", "away", "logoff"):
                    event(
                        r,
                        6.5,
                        "context",
                        "gold_states",
                        start=t(6.48),
                        stop=t(6.55),
                        area="MapBeach" if mode == "loot" else "HideoutA",
                        session="run",
                        panel=mode,
                        focus="foreground",
                    )
                if mode == "expired":
                    event(r, 6.5, "gap", "exchange_spool", reason="expired")
                if mode == "malformed":
                    p["items"][0][2] = -1
                if mode == "spend":
                    event(r, 6.5, "gold", "wallet", net=-5, segment="run", context="hideout")
                self.assertFalse(moves(r))

    def test_no_pickup_from_disappearance_or_hidden_quantity_without_repeat(self):
        r = probe()
        self.assertEqual(moves(r), [])
        sample(r, 6.35, 1)
        sample(r, 6.6, 2, [6])
        find(r, 6.3, "card")["facts"].update(buy_badge=None, reasons=["terminal_counters"])
        self.assertFalse(moves(r))
        sample(r, 6.95, 3, [6])
        self.assertEqual([m["quantity"] for m in moves(r)], [6])
        self.assertFalse(interpret(r, t(60))["collection"]["complete"])

    def test_old_aggregate_map_gap_cannot_settle(self):
        for mode in ("map", "blur", "partial", "unknown panel"):
            r = fx.complete()
            f = next(
                e["facts"]
                for e in r["evidence"]
                if e["kind"] == "context" and e["facts"]["start"] == t(10)
            )
            if mode == "map":
                f["area"] = "MapBeach"
            if mode == "blur":
                f["focus"] = "away"
            if mode == "partial":
                f["bag"]["complete"] = False
            if mode == "unknown panel":
                f["panel"] = None
            self.assertFalse(any(m["bounds"][1] == t(10) for m in moves(r)))


@skipUnless(
    all(
        os.getenv(k)
        for k in ("EXECUTION_PICKUP_CASE", "EXECUTION_ROUTE_CASE", "EXECUTION_RECOVERY_CASE")
    ),
    "optional frozen inventory windows",
)
class Archived(TestCase):
    def test_native_no_backfill_and_reprocessed_labels(self):
        r, now = case("EXECUTION_ROUTE_CASE")
        original = interpret(r, now)
        self.assertFalse(original.get("collection"))
        self.assertIsNone(original["totals"])
        r, now = case("EXECUTION_ROUTE_CASE", True)
        corrected = interpret(r, now)
        c = corrected["collection"]
        self.assertEqual(len(c["sightings"]), 10)
        final = r["forecast"]["best_loop"]["orders"][-1]["requested"]
        self.assertEqual([(m["leg"], m["quantity"]) for m in c["withdrawals"]], [(3, final)])
        self.assertEqual(c["withdrawals"][0]["basis"], "aggregate bag change")
        self.assertFalse(c["complete"])
        self.assertIsNone(corrected["totals"])
        for e in r["evidence"]:
            if e["kind"] == "context":
                e["facts"]["bag"] = None
        self.assertFalse(interpret(r, now)["collection"]["withdrawals"])

    def test_native_split_and_interference(self):
        r, now = case("EXECUTION_RECOVERY_CASE")
        v = interpret(r, now)
        c = v["collection"]
        self.assertFalse(v["totals"])
        self.assertIsNone(v["support"]["verified_net_gold"])
        self.assertEqual([m["leg"] for m in c["withdrawals"]], [1, 2, 2, 3, 4])
        terms = r["forecast"]["best_loop"]["orders"]
        self.assertEqual(
            [o["quantities"]["received"] for o in c["orders"]], [t["requested"] for t in terms]
        )
        (counter,) = c["counter_changes"]
        self.assertEqual(counter["before"], terms[1]["requested"])
        self.assertEqual(counter["after"], c["withdrawals"][2]["quantity"])
        self.assertEqual(counter["before"] - counter["after"], c["withdrawals"][1]["quantity"])
        self.assertEqual(len(c["claims"]), 5)
        self.assertFalse(c["complete"])
        points = [e for e in r["evidence"] if e["kind"] == "inventory_point"]
        self.assertEqual(interpret(dict(r, evidence=r["evidence"] + points), now)["collection"], c)
        base = [e for e in r["evidence"] if e["kind"] != "inventory_point"]
        self.assertFalse(interpret(dict(r, evidence=base), now)["collection"]["withdrawals"])
        controls = _load("EXECUTION_PICKUP_CASE")
        for name in ("opening", "market", "gear", "jewel", "map", "closing"):
            with self.subTest(name=name):
                section = controls[name]
                outside = _read(section, r)
                through = max(now, section["end"])
                self.assertTrue(outside)
                v = interpret(dict(r, evidence=base + outside), through)
                self.assertIsNone(v["totals"])
                self.assertFalse(v.get("collection", {}).get("withdrawals"))
                self.assertEqual(
                    interpret(dict(r, evidence=r["evidence"] + outside), through)["collection"], c
                )

    @skipUnless(
        all(
            os.getenv(k)
            for k in ("EXECUTION_NATIVE_PANELS", "ORDER_CARD_CONTROLS", "PRIVATE_GOLD_CASES")
        ),
        "optional native archive",
    )
    def test_blocked_recorder_flush_and_reopen_with_repeated_gold(self):
        f = _load("EXECUTION_RECOVERY_CASE")
        root = Path(self.enterContext(TemporaryDirectory()))
        stream = feed(root, Path(os.environ["EXECUTION_NATIVE_PANELS"]), f["events"][0]["session"])
        forecast = f["original"]["forecast"]
        points = _load("EXECUTION_PICKUP_CASE")[str(forecast["scan_id"])]
        views, _ = exercise(root, f, stream, True, contention=True, points=points["states"])
        initial, after, final = views
        self.assertFalse(initial["collection"]["withdrawals"])
        self.assertEqual(after["collection"], final["collection"])
        self.assertEqual(len(final["collection"]["claims"]), 5)
        self.assertEqual(
            final["support"]["verified_net_gold"], sum(o["fee"] for o in forecast["best_loop"]["orders"])
        )
        self.assertIsNone(final["totals"])
        with Shadow(root, now=shifted(f["through"], 45), stream=stream) as worker:
            (v,) = worker.tick(shifted(f["through"], 48), final=True).values()
            self.assertFalse(worker.errors)
            self.assertEqual(v["collection"], final["collection"])
            self.assertIsNone(v["performance"]["actual"])
        self.assertFalse((root / "live" / "executed_trades.csv").exists())


@skipUnless(os.getenv("EXECUTION_REPLAY_CASE"), "optional delayed recovery")
class LongDelay(TestCase):
    def test_no_media_cards_no_claims(self):
        folder = Path(os.environ["EXECUTION_REPLAY_CASE"]).parent
        r = json.loads((folder / "raw-report.json").read_bytes())
        now = max(e["at"] for e in r["evidence"])
        native = [e for e in r["evidence"] if e["source"] != "order_cards"]
        self.assertFalse(interpret(dict(r, evidence=native), now).get("collection"))
        v = interpret(r, now)
        c = v["collection"]
        self.assertTrue(c["complete"])
        self.assertEqual(len(c["withdrawals"]), 17)
        self.assertEqual(len(c["claims"]), 17)
        returns = [o["quantities"].get("returned") for o in c["orders"]]
        self.assertEqual(returns[1:3], [o["offered"] for o in v["orders"][2:4]])
        self.assertEqual(returns[3], 1)
        self.assertEqual(returns[4], v["orders"][4]["offered"])
        self.assertEqual(c["orders"][4]["card"], "cancelled")
        self.assertGreater(v["orders"][1]["collection_delay_s"][0], 1200)
