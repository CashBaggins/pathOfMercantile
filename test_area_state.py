"""Item-level return reconciliation. Fixtures have synthetic IDs and clocks."""
from copy import deepcopy
import unittest

import area_evidence as ae
import session_review as sr
from test_area_items import NAME, anchor, gain, journey, point, show, state, tile


def returning(n=2):
    states = journey()
    states[1].pop("inventory_probe_v1")
    point(states[2], 82, n)
    point(states[2], 83, n)
    return states


def closed(states, samples=(), *, delta=2, carried=0, remaining=0):
    end = states[-1]["b"] - 1
    return show(
        states,
        [gain(end, delta)],
        [anchor(1, 10, carried), anchor(end, 10 + delta, remaining)],
        samples,
    )


class InventoryContinuity(unittest.TestCase):
    def test_no_field_reading_and_brief_background_in_field(self):
        s = returning()
        s[1:2] = [
            state(5, 30, "East"),
            state(30, 30.2, "East", focus="background"),
            state(30.2, 80, "East"),
        ]
        for remaining in [0, 1, 2]:
            rows, extra = closed(s, remaining=remaining)
            self.assertFalse(extra)
            self.assertEqual(rows[0]["area"], "East")
            self.assertEqual(rows[0]["allocation"][0]["observed_at"], 82)
        self.assertFalse(show(s, samples=[])[1])

    def test_home_focus_change_needs_independent_return_and_wallet(self):
        s = returning()
        s[2]["a"] = 80.255
        s.insert(2, state(80, 80.255, focus="background"))
        samples = [tile(95, 10, 12)]
        self.assertFalse(show(s, samples=samples)[1])
        self.assertEqual(closed(s, samples)[0][0]["area"], "East")
        s[2]["focus"] = "unobserved"
        self.assertFalse(closed(s, samples)[0][0]["area"])
        s[2]["focus"] = "background"
        s[3]["inventory_probe_v1"].pop()
        self.assertFalse(closed(s, samples)[0][0]["area"])

    def test_first_stash_view_and_covered_change(self):
        s = returning()
        s[2].pop("inventory_probe_v1")
        point(
            s[3],
            92,
            2,
            tag="inventory_v1",
            guard="Reading",
            panel="currency",
            area=None,
            seed=None,
            held=True,
            panel_at_receipt="stash",
        )
        self.assertFalse(show(s, samples=[])[1])
        rows, _ = closed(s)
        self.assertEqual(rows[0]["area"], "East")
        self.assertIn("stash", rows[0]["allocation"][0]["basis"])
        self.assertFalse(closed(s, delta=0)[0][0]["area"])
        self.assertFalse(closed(s, [tile(91, 10, 8), tile(95, 8, 12)])[0][0]["area"])
        s[2]["panel"] = "purchase"
        self.assertFalse(closed(s)[0][0]["area"])

    def test_growth_only_above_carried_and_no_double_count(self):
        s = returning(5)
        rows, extra = closed(s, carried=3, remaining=5)
        self.assertEqual([p["units"] for p in rows[0]["allocation"]], [2])
        self.assertFalse(extra)
        self.assertFalse(closed(s, carried=5)[0][0]["area"])
        self.assertFalse(closed(s, carried=3, delta=0)[0][0]["area"])

    def test_competing_sources_and_explicit_carry_clear(self):
        s = returning()
        s[1:1] = [state(2, 3, "West"), state(3, 5)]
        s[0]["b"] = 2
        for samples in [[], [tile(95, 10, 12)]]:
            self.assertFalse(closed(s, samples)[0][0]["area"])
        s[2]["bag"] = '{"stash":false,"counts":{}}'
        self.assertEqual(closed(s, [tile(95, 10, 12)])[0][0]["area"], "East")

    def test_held_item_cannot_be_forgotten_by_opening_merchant(self):
        s = journey()
        point(s[0], 1.2, 2)
        s[0]["b"] = 3
        s.insert(1, state(3, 5, panel="merchant"))
        self.assertFalse(closed(s, [tile(95, 10, 12)])[0][0]["area"])
        for panel in ["purchase", "exchange", "merchant", "trade", "crafting", "salvage", "vendor"]:
            s = returning()
            s[2]["panel"] = panel
            self.assertFalse(closed(s)[0][0]["area"])

    def test_interrupted_first_return_can_settle_alongside_later_map(self):
        s = journey()
        s[1]["inventory_probe_v1"].pop()
        s[2:3] = [state(80, 82.324, focus="background"), state(82.324, 90)]
        point(s[3], 84, 2)
        s.extend([state(100, 180, "West"), state(180, 200, panel="stash")])
        point(s[5], 105, 0)
        point(s[5], 115, 3)
        steps = [tile(95, 10, 12), tile(193, 12, 15)]
        # Single interrupted sighting must not consume the other map.
        rows, _ = closed(s, steps, delta=5)
        self.assertEqual(
            [(x["area"], x["delta"]) for x in ae.area_parts(rows)], [("West", 3), (None, 2)]
        )
        point(s[3], 85, 2)
        self.assertEqual(
            [(x["area"], x["delta"]) for x in show(s, samples=steps)[1]], [("West", 3)]
        )
        rows, _ = closed(s, steps, delta=5)
        self.assertEqual(
            [(x["area"], x["delta"]) for x in ae.area_parts(rows)], [("East", 2), ("West", 3)]
        )
        self.assertEqual(rows[0]["t"], 199)
        self.assertEqual(rows[0]["delta"], 5)

    def test_partial_unplaced_deposit_does_not_clear_remaining_principal(self):
        s = [state(0, 3), state(3, 5, panel="stash"), *journey()[1:]]
        point(s[0], 2, 5)
        rows, extra = closed(s, [tile(4, 10, 13), tile(95, 13, 15)], delta=5)
        self.assertFalse(rows[0].get("allocation") or extra)

    def test_ambiguous_return_is_not_a_deposit(self):
        for samples in [
            [tile(95, 10, 13)],
            [tile(95, 10, 8), tile(97, 8, 12)],
            [tile(95, 10, 12), tile(95, 10, 11)],
            [tile(95, 10, 11), tile(96, 11, 12, origin=[4, 2])],
        ]:
            self.assertFalse(closed(returning(), samples)[0][0]["area"])
        s = returning()
        s[2]["a"] = 81
        self.assertFalse(closed(s)[0][0]["area"])

    def test_repeat_item_identity_can_borrow_only_a_single_confirmed_unit(self):
        s = journey()
        s[1]["inventory_probe_v1"].pop()
        for at in [82, 83]:
            row = point(s[2], at, 1)
            row["mask"] = row["mask"].replace("+", "q")
            row["items"][1][2] = None
        samples = [tile(95, 10, 11)]
        self.assertFalse(show(s, samples=samples)[1])
        self.assertFalse(closed(s, [tile(95, 10, 12)])[0][0]["area"])
        self.assertFalse(closed(s, [tile(95, 10, 11, previous=None)], delta=1)[0][0]["area"])
        self.assertEqual(closed(s, samples, delta=1)[0][0]["area"], "East")
        s[2]["inventory_probe_v1"].pop()
        self.assertFalse(closed(s, samples, delta=1)[0][0]["area"])

    def test_resume_after_nested_instance_requires_prior_or_new_cell(self):
        s = journey()
        s[1]["b"] = 45
        s[2:2] = [state(45, 58, "Side", kind="encounter"), state(58, 80, "East")]
        point(s[3], 63, 2)
        point(s[3], 65, 4)
        self.assertEqual(closed(s, [tile(95, 10, 14)], delta=4)[0][0]["area"], "East")
        s[1]["inventory_probe_v1"].pop()
        self.assertFalse(closed(s, [tile(95, 10, 14)], delta=4)[0][0]["area"])
        point(s[3], 60, 0)
        self.assertEqual(closed(s, [tile(95, 10, 14)], delta=4)[0][0]["area"], "East")

    def test_missing_location_keeps_reader_identity_without_claiming_continuity(self):
        import area_items

        s = journey()
        for i, units in enumerate([10, 12], 1):
            cells = [[n + 10, 8, None, "unknown", None, None, "obscured", None] for n in range(50)]
            cells.append([5, 8, NAME, "stack", NAME, units, None, 0.99])
            point(
                s[-1],
                93 + i,
                0,
                tag="inventory_v1",
                panel="currency",
                guard="Reading",
                held=True,
                id=f"desktop/{i}",
                tab_v1=dict(layout=1, cells=cells),
            )
        first, second = s[-1]["inventory_v1"]
        first.update(area=None, seed=None)
        stamps = [x for _, x in area_items._paired(s, [r["a"] for r in s]) if x["item"] == NAME]
        self.assertEqual([x["reader"] for x in stamps], ["inventory_v1/desktop"] * 2)
        self.assertEqual([x["previous"] for x in stamps], [None, None])
        self.assertEqual(closed(s)[0][0]["area"], "East")
        second.update(id="other/2")
        self.assertFalse(closed(s)[0][0]["area"])

    def test_reopened_reader_does_not_supply_a_missing_step(self):
        samples = [tile(93, 10, 12), tile(97, 12, 12, reader="next", previous=None)]
        self.assertEqual(closed(journey(), samples)[0][0]["area"], "East")
        self.assertFalse(
            closed(journey(), [tile(93, 10, 10), tile(97, 10, 12, reader="next", previous=None)])[
                0
            ][0]["area"]
        )

    def test_deposit_and_later_outflow_preserve_single_wallet_entry(self):
        for out in (1, 4):
            s = journey()
            samples = [tile(92, 10, 12), tile(97, 12, 12 - out)]
            delta = 2 - out
            rows, extra = closed(s, samples, delta=delta)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows, [dict(gain(99, delta), area_offset=out)])
            self.assertEqual(len(extra), 1)
            self.assertEqual(extra[0]["delta"], 2)
            self.assertFalse(extra[0]["provisional"])
            self.assertTrue(extra[0]["before_outflow"])
            self.assertNotIn("outflow", extra[0])
            self.assertEqual(extra[0]["confirmed"], 99)
            self.assertEqual(ae.summary(rows, extra)["increases"], 0)
            self.assertEqual(ae.summary(rows, extra)["inferred"], 1)
            self.assertAlmostEqual(ae.summary(rows, extra)["inferred_gross"], 0.04)
            review = sr.area_projection(s, rows, settled=True, estimates=extra)
            self.assertEqual(review["area_offsets"], {"0": out})
            self.assertAlmostEqual(review["area_rates"][0]["div"], 0.04)
            self.assertFalse(show(s, samples=samples)[1])
            self.assertFalse(closed(s, samples, delta=0)[1])
            self.assertFalse(closed(s, samples, delta=delta - 1)[1])
            samples[-1][1]["previous"] = None
            self.assertFalse(closed(s, samples, delta=delta)[1])

    def test_exchange_is_hub_context_only_and_requires_distinct_captures(self):
        s = state(1, 20, panel="exchange")
        a = point(s, 5, 2, panel="exchange")
        s["inventory_probe_v1"].append(deepcopy(a))
        self.assertFalse(ae.exchange_interval([s], NAME, 2))
        point(s, 8, 2, panel="exchange")
        self.assertTrue(ae.exchange_interval([s], NAME, 2))
        self.assertFalse(ae.exchange_interval([s], NAME, 1))
        self.assertFalse(ae.exchange_interval([s, state(20, 30, "West")], NAME, 2))
        s["inventory_probe_v1"].append(dict(a, seed="other"))
        self.assertFalse(ae.exchange_interval([s], NAME, 2))
