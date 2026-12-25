"""Synthetic replay of the passive contract. No files from gameplay."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import area_evidence as ae
import area_items as ai
import area_recovery as ar
import monitor_data as md
import session_review as sr


NAME = "Orb of Alchemy"
OTHER = "Chaos Orb"
RATES = {NAME: 0.02, OTHER: 0.2}


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def state(start, stop, code="Home", **kwargs):
    s = dict(
        a=start,
        b=stop,
        code=code,
        scene=code,
        seed=code + "-1",
        kind="hideout" if code == "Home" else "map",
        wallet="hidden",
        focus="foreground",
        panel=None,
        entry=False,
        login=False,
    )
    return dict(s, **kwargs)


def point(s, t, units, *, item=NAME, index=1, tag="inventory_probe_v1", **changes):
    # The rest of the bag is unknown. The second named stack lacks digits.
    mask = ["?"] * 60
    mask[index] = "." if not units else "+"
    mask[50] = "q"
    parts = [[50, OTHER, None, 0.99]]
    if units:
        parts.append([index, item, units, 0.992])
    row = dict(
        utc=stamp(t),
        id=f"event/{t}",
        opening="one",
        receipt=t + 0.01,
        seed=s["seed"],
        area=s["code"],
        panel=None,
        visibility="visible",
        mask="".join(mask),
        items=parts,
        reasons=[[50, "digits"]],
    )
    if tag == "inventory_v1":
        row.update(guard="Bag unclear", panel="bag", cursor=False, held=False)
    row.update(changes)
    s.setdefault(tag, []).append(row)
    return row


def tile(t, before, after, **changes):
    meta = dict(
        reader="reader",
        paired=True,
        source="tab",
        origin=[5, 8],
        item=NAME,
        value=after,
        previous=[NAME, before, None],
        icon_score=0.97,
    )
    return t, dict(meta, **changes)


def gain(t, n, **changes):
    return dict(
        dict(
            item=NAME,
            delta=n,
            div=n * RATES[NAME],
            t=t,
            confirmed=t,
            area=None,
            scene=None,
            seen="Wallet check",
        ),
        **changes,
    )


def anchor(t, n, carried=0, scope=None):
    return (
        t,
        {NAME: n} if n is not None else None,
        {NAME: carried} if carried else {},
        scope,
    )


def journey():
    states = [
        state(0, 5),
        state(5, 80, "East"),
        state(80, 90),
        state(90, 100, panel="stash"),
    ]
    point(states[1], 6, 0)
    point(states[1], 40, 2)
    return states


def show(states, rows=(), anchors=None, samples=None, rates=RATES):
    return ai.project(
        states,
        list(rows),
        [anchor(1, 10)] if anchors is None else anchors,
        [tile(95, 10, 12)] if samples is None else samples,
        rates,
    )


class Trajectories(unittest.TestCase):
    def test_trigger_independent_change_and_no_duplicate_credit(self):
        for tag in ("inventory_v1", "inventory_probe_v1"):
            states = journey()
            point(states[1], 45, 2, tag=tag)
            point(states[1], 45, 2, tag=tag)
            _, estimates = show(states, samples=[tile(95, 10, 12)] * 2)
            self.assertEqual([(p["area"], p["delta"]) for p in estimates], [("East", 2)])
            self.assertTrue(estimates[0]["provisional"])
            self.assertEqual(estimates[0]["observed_at"], 40)
            # Recomputing must replace, never append to, a provisional view.
            movement = gain(99, 2)
            original = deepcopy(movement)
            rows, estimates = show(states, [movement], [anchor(1, 10), anchor(99, 12)])
            self.assertFalse(estimates)
            self.assertEqual(movement, original)
            self.assertEqual(rows[0]["area"], "East")
            for key in ("t", "confirmed", "delta", "div"):
                self.assertEqual(rows[0][key], original[key])

    def test_unknown_quantity_and_unrelated_blockers(self):
        states = journey()
        states[1]["inventory_probe_v1"][-1]["items"][0][1] = NAME
        self.assertFalse(show(states)[1])
        states = journey()
        scope = dict(panel="currency", held=[OTHER])
        self.assertTrue(show(states, anchors=[anchor(1, 10, scope=scope)])[1])
        scope.update(held=[NAME])
        self.assertFalse(show(states, anchors=[anchor(1, 10, scope=scope)])[1])

    def test_unchanged_reversal_and_separate_scope(self):
        states = journey()
        for check in (
            anchor(98, 10),
            anchor(98, None),
            anchor(98, 9),
            anchor(98, 10, 1),
        ):
            self.assertFalse(show(states, anchors=[anchor(1, 10), check])[1])
        self.assertTrue(
            show(
                states,
                anchors=[
                    anchor(1, 10),
                    anchor(98, None, scope=dict(panel="essence", confirmed=[OTHER])),
                ],
            )[1]
        )
        self.assertFalse(show(states, [gain(40, 2, confirmed=None)])[1])
        for kind in ("Edit", "Inventory"):
            rows, pending = show(states, [gain(99, 2, seen=kind)], [anchor(1, 10), anchor(99, 12)])
            self.assertFalse(pending or rows[0]["area"])

    def test_bad_or_missing_stack_evidence(self):
        for change in [
            dict(held=True),
            dict(seed="other"),
            dict(area="B"),
            dict(panel="merchant"),
            dict(receipt=88),
            dict(warning=True),
            dict(mask="?" * 60),
            dict(items=[]),
            dict(mask="!" * 60, items=[], candidates=[[1, NAME, 2]]),
        ]:
            states = journey()
            states[1]["inventory_probe_v1"][-1].update(change)
            self.assertFalse(show(states)[1], change)
        states = journey()
        states[1]["inventory_probe_v1"].pop(0)
        self.assertFalse(show(states)[1])
        self.assertFalse(show(journey(), samples=[])[1])

    def test_carried_competing_and_consumed(self):
        self.assertFalse(show(journey(), anchors=[anchor(1, 10, 2)])[1])
        states = journey()
        point(states[0], 3, 2)
        self.assertFalse(show(states)[1])
        for name in ai.TRADE:
            states = journey()
            states[2]["panel"] = name
            self.assertFalse(show(states)[1], name)
        for change in ({"focus": "unobserved"}, {"unreliable": True}, {"login": True}):
            states = journey()
            states[2].update(change)
            self.assertFalse(show(states)[1])
        for index, units in [(1, 1), (2, 2)]:
            states = journey()
            point(states[1], 65, units, index=index)
            self.assertFalse(show(states)[1])

    def test_hold_does_not_clear_named_balance_or_supply_zero(self):
        _, pending = show(journey(), rates={})
        self.assertIsNone(pending[0]["div"])
        self.assertIsNone(md.area_rows(journey(), [], pending, [], False)[0].div)
        for change in [
            dict(paired=False),
            dict(reason="digits"),
            dict(icon_score=None),
            dict(value=None),
            dict(previous=[OTHER, 10, None]),
        ]:
            self.assertFalse(show(journey(), samples=[tile(95, 10, 12, **change)])[1])
        self.assertFalse(show(journey(), samples=[tile(95, 10, 12), tile(95, 10, 13)])[1])
        self.assertFalse(show(journey(), samples=[tile(95, 10, 12), tile(96, 12, 10)])[1])
        self.assertFalse(show(journey(), samples=[tile(2, 10, 8), tile(95, 8, 10)])[1])
        self.assertFalse(
            show(journey(), samples=[tile(2, 10, 10, reader="older"), tile(95, 10, 12)])[1]
        )

    def test_source_clock_and_return_boundary(self):
        states = journey()
        states[1].update(b=41)
        extra = state(41, 80, "East")
        extra["inventory_probe_v1"] = [states[1]["inventory_probe_v1"].pop()]
        extra["inventory_probe_v1"][0]["receipt"] = 41.05
        states.insert(2, extra)
        self.assertEqual(show(states)[1][0]["observed_at"], 40)
        extra["seed"] = "next"
        self.assertFalse(show(states)[1])
        states = journey()
        states[1]["inventory_probe_v1"].pop()
        point(states[2], 82, 2)
        self.assertEqual(show(states)[1][0]["basis"], "First return and tab change")
        states[2]["panel"] = "vendor"
        self.assertFalse(show(states)[1])

    def test_short_background_and_multi_map_receipt(self):
        states = journey()
        states[2:3] = [state(80, 80.255, focus="background"), state(80.255, 90)]
        states.extend([state(100, 180, "West"), state(180, 200, panel="stash")])
        point(states[5], 102, 0)
        point(states[5], 140, 3)
        checks = [anchor(1, 10), anchor(199, 15)]
        rows, pending = show(states, [gain(199, 5)], checks, [tile(95, 10, 12), tile(193, 12, 15)])
        self.assertFalse(pending)
        self.assertEqual(
            [(p["area"], p["delta"]) for p in ae.area_parts(rows)],
            [("East", 2), ("West", 3)],
        )
        self.assertAlmostEqual(ae.summary(rows)["inferred_gross"], 0.10)
        rows, _ = show(states, [gain(199, 5)], checks, [tile(193, 10, 15)])
        self.assertEqual(len(rows[0]["allocation"]), 2)
        # A second map with no independent count cannot take the remainder.
        rows, _ = show(states, [gain(199, 5)], checks, [tile(95, 10, 12)])
        self.assertEqual(
            [(p["area"], p["delta"]) for p in ae.area_parts(rows)],
            [("East", 2), (None, 3)],
        )
        self.assertAlmostEqual(ae.summary(rows)["gross"], 0.06)
        self.assertAlmostEqual(ae.summary(rows)["inferred_gross"], 0.04)
        states[1]["inventory_probe_v1"].pop()
        point(states[3], 82, 2)
        self.assertFalse(show(states)[1])

    def test_split_tie_and_duplicate_id(self):
        states = journey()
        states.extend([state(100, 180, "West"), state(180, 200, panel="stash")])
        point(states[4], 102, 0)
        point(states[4], 140, 2)
        self.assertFalse(show(states, samples=[tile(190, 10, 12)])[1])
        states = journey()
        point(states[1], 41, 3, id="event/40")
        self.assertFalse(show(states)[1])

    def test_views_share_rates_but_never_wallet_rows(self):
        states = journey()
        with tempfile.TemporaryDirectory() as folder, patch.object(
            ar, "recent_tabs", return_value=[tile(95, 10, 12)]
        ):
            rows, pending = ae.display(
                Path(folder), "sample", 0, states, [], [anchor(1, 10)], RATES
            )
        self.assertEqual(rows, [])
        live = md.area_rows(states, [], rows + pending, [], True)[0]
        review = sr.area_projection(states, rows, settled=True, estimates=pending)
        self.assertTrue(live.div_provisional)
        self.assertEqual(live.div, 0.04)
        self.assertEqual(live.rates()[1], review["area_rates"][0]["focused_rate"])
        self.assertTrue(review["area_rates"][0]["provisional"])
        self.assertFalse(review["locations"] or review["area_reconstruction"])
        self.assertEqual(review["area_estimates"], pending)

    def test_partial_deposits_require_whole_evidence(self):
        self.assertFalse(show(journey(), samples=[tile(91, 10, 11)])[1])
        steps = [tile(91, 10, 11), tile(96, 11, 12)]
        _, pending = show(journey(), samples=steps)
        self.assertEqual([(x["delta"], x["tab_at"]) for x in pending], [(2, 96)])
        self.assertFalse(show(journey(), samples=[*steps, tile(98, 12, 10)])[1])
        # Apparent transfer of a carried currency with no wallet impact.
        self.assertFalse(
            show(journey(), anchors=[anchor(1, 12, 2), anchor(98, 12)], samples=steps)[1]
        )

    def test_vendor_later_and_unrelated_names(self):
        states = journey()
        states[2].update(panel="vendor")
        self.assertTrue(show(states)[1])  # independent earlier field evidence
        states = journey()
        states[1]["inventory_probe_v1"].pop()
        states[2].update(panel="vendor")
        point(states[2], 82, 2)
        self.assertFalse(show(states)[1])
        # Duplicate an unrelated refused observation. It cannot veto the
        # original item's positive evidence or provide a new amount.
        states = journey()
        extra = tile(95, 10, 12, item=OTHER, reason="digits", value=None)
        rows, pending = show(states, samples=[extra, extra, tile(95, 10, 12)])
        self.assertEqual([x["item"] for x in pending], [NAME])

    def test_signal_disagreement_or_explicit_later_empty(self):
        states = journey()
        point(states[1], 40, 1, tag="inventory_v1")
        self.assertFalse(show(states)[1])
        states = journey()
        states[2]["bag"] = '{"counts":{},"stash":false}'
        self.assertFalse(show(states)[1])
        states = journey()
        states[0]["b"] = 2
        states.insert(1, state(2, 5, bag='{"counts":{"Orb of Alchemy":2},"stash":false}'))
        self.assertFalse(show(states)[1])
        states = journey()
        states[0]["panel"] = "stash"
        point(states[0], 3, 2, tag="inventory_v1", panel="currency", guard="Reading")
        self.assertFalse(show(states)[1])

    def test_prior_session_gap_and_delayed_observation(self):
        states = journey()
        states[1]["inventory_probe_v1"][0]["utc"] = stamp(-1)
        self.assertFalse(show(states)[1])
        states = journey()
        states[0]["login"] = True
        states[1]["login"] = True
        self.assertFalse(show(states)[1])
        states = journey()
        states[0]["inventory_probe_v1"] = [{"gap": "worker busy"}]
        self.assertTrue(show(states)[1])
        self.assertFalse(show(states, samples=[tile(101, 10, 12)])[1])
        self.assertFalse(show(states, anchors=[anchor(1, 10), anchor(1, 11)])[1])

    def test_independent_cell_and_probe_match_is_one_stack(self):
        states = journey()
        states[1]["bag_cells"] = [
            dict(
                utc=stamp(5),
                cursor_filtered=False,
                items=[dict(row=1, column=2, item=NAME, quantity=2, icon_score=0.98)],
            )
        ]
        # Explicit vacancy is earlier than the bag cell in this variant.
        first = states[1]["inventory_probe_v1"].pop(0)
        first.update(area="Home", seed="Home-1", utc=stamp(3), receipt=3.1)
        states[0]["inventory_probe_v1"] = [first]
        self.assertEqual([x["delta"] for x in show(states)[1]], [2])
        states[1]["bag_cells"][0]["items"][0]["quantity"] = 3
        self.assertFalse(show(states)[1])

    def test_multi_instance_contamination_local_to_step(self):
        states = journey() + [
            state(100, 180, "West"),
            state(180, 190, panel="purchase"),
            state(190, 200, panel="stash"),
        ]
        point(states[4], 102, 0)
        point(states[4], 140, 3)
        rows, _ = show(
            states,
            [gain(199, 5)],
            [anchor(1, 10), anchor(199, 15)],
            [tile(95, 10, 12), tile(193, 12, 15)],
        )
        self.assertEqual(
            [(x["area"], x["delta"]) for x in ae.area_parts(rows)],
            [("East", 2), (None, 3)],
        )

    def test_release_and_replacement_without_crediting_ledger(self):
        states = journey()
        old = show(states)[1]
        newer = deepcopy(states)
        newer[1]["inventory_probe_v1"][-1]["items"][-1][2] = 3
        pending = show(newer, samples=[tile(95, 10, 13)])[1]
        self.assertEqual([x["delta"] for x in old], [2])
        self.assertEqual([x["delta"] for x in pending], [3])
        # A clean end check that disagrees with the proposal releases it.
        rows, pending = show(
            newer, [gain(98, 1)], [anchor(1, 10), anchor(98, 11)], [tile(95, 10, 13)]
        )
        self.assertFalse(pending or rows[0].get("allocation"))
        self.assertEqual(rows, [gain(98, 1)])

    def test_reentry_needs_fresh_cell_evidence(self):
        states = journey() + [state(100, 180, "West"), state(180, 200, panel="stash")]
        point(states[4], 140, 2)
        self.assertFalse(show(states, samples=[tile(190, 10, 14)])[1])

    def test_receipt_smaller_than_observed_path_is_a_conflict(self):
        rows, pending = show(
            journey(),
            [gain(99, 2)],
            [anchor(1, 10), anchor(99, 12)],
            [tile(95, 10, 12), tile(96, 12, 13)],
        )
        self.assertFalse(rows[0].get("allocation") or pending)

    def test_standalone_streams_and_cursor_never_supply_extra_units(self):
        for tag in ("inventory_v1", "inventory_probe_v1"):
            states = journey()
            states[1]["inventory_probe_v1"] = []
            point(states[1], 6, 0, tag=tag)
            point(states[1], 40, 2, tag=tag)
            states[1][tag].append({"gap": "hidden"})
            point(states[1], 55, 2, tag=tag, opening="return")
            self.assertEqual(sum(x["delta"] for x in show(states)[1]), 2)
        states = journey()
        states[1]["inventory_probe_v1"][-1].update(
            items=[], mask="?!" + ("?" * 58), candidates=[[1, NAME, 2, 0.97]]
        )
        self.assertFalse(show(states)[1])

    def test_rotated_or_bad_optional_ring_preserves_original_projection(self):
        state_rows = journey()
        with tempfile.TemporaryDirectory() as folder:
            args = (
                Path(folder),
                "sample",
                0,
                state_rows,
                [gain(99, 2)],
                [anchor(1, 10), anchor(99, 12)],
            )
            expected = ae.project(*args)
            self.assertEqual(ae.display(*args, RATES), (expected, []))
            with patch.object(ar, "recent_tabs", side_effect=OSError("missing")), self.assertLogs(
                level="WARNING"
            ):
                self.assertEqual(ae.display(*args, RATES), (expected, []))

    def test_provisional_does_not_modify_financial_summary(self):
        rows = [gain(99, 2, non_field="exchange interval")]
        actual, extras = show(journey(), rows, [anchor(1, 10), anchor(99, 12)])
        self.assertEqual(actual, rows)
        self.assertFalse(extras)
        self.assertEqual(ae.summary(actual)["hub_gross"], 0.04)

    def test_occluded_return_cannot_expand_a_field_amount(self):
        states = journey()
        states[2:3] = [state(80, 80.255, focus="background"), state(80.255, 90)]
        point(states[3], 82, 3)
        rows, _ = show(states, [gain(99, 3)], [anchor(1, 10), anchor(99, 13)], [tile(95, 10, 13)])
        self.assertEqual(
            [(x["area"], x["delta"]) for x in ae.area_parts(rows)],
            [("East", 2), (None, 1)],
        )

    def test_choose_one_source_per_item_and_period(self):
        ring = {95: ("reader", (5, 8), 12, [NAME, 10, None])}
        both = {95: ("recorder", (5, 8), 12, [NAME, 10, None])}
        self.assertEqual(ai._series(ring, both, 1, 99), both)
        both[95] = ("recorder", (5, 8), 14, [NAME, 10, None])
        self.assertFalse(ai._series(ring, both, 1, 99))
        self.assertEqual(ai._series(ring, {101: None}, 1, 99), ring)
        self.assertEqual(ai._series(ring, {}, 1, 99), ring)
        self.assertFalse(ai._series(ring, {96: ("recorder", (5, 8), 14, [NAME, 12, None])}, 1, 99))

    def test_optional_paired_contract_and_fallback(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock

        states = journey()
        for serial, n in enumerate([10, 12], 1):
            cells = [[i + 10, 8, None, "unknown", None, None, "obscured", None] for i in range(50)]
            cells.append([5, 8, NAME, "stack", NAME, n, None, 0.99])
            point(
                states[-1],
                93 + serial,
                0,
                tag="inventory_v1",
                panel="currency",
                guard="Reading",
                held=True,
                id=f"desk/{serial}",
                tab_v1=dict(layout=1, cells=cells),
            )

        with patch.dict(sys.modules, {"inventory_signals": None}):
            self.assertFalse(show(states, samples=[])[1])
            self.assertEqual(len(show(states)[1]), 1)

        # The producer owns the continuity check. Exercise its real adapter
        # when installed and the same accepted and refused outputs in isolation.
        try:
            import inventory_signals as adapter
        except ImportError:
            history = Mock()
            history.push.return_value = {"tab": []}

            def accepted(_):
                return [tile(94, 10, 10), tile(95, 10, 12)]

            adapter = SimpleNamespace(History=lambda: history, tab_samples=accepted)
        with patch.dict(sys.modules, {"inventory_signals": adapter}):
            original = deepcopy(states)
            for evidence in ([], [tile(95, 10, 12)]):
                rows, pending = show(states, samples=evidence)
                self.assertFalse(rows)
                self.assertEqual([(x["area"], x["delta"]) for x in pending], [("East", 2)])
                rows, pending = show(
                    states, [gain(99, 2)], [anchor(1, 10), anchor(99, 12)], evidence
                )
                self.assertEqual(rows[0]["area"], "East")
                self.assertFalse(pending)
            self.assertEqual(states, original)
            self.assertFalse(show(states, samples=[tile(95, 10, 13)])[1])
            for bad in (
                {"seed": "away"},
                {"receipt": 110},
                {"cursor": True},
                {"tab_gap": "lost"},
            ):
                changed = deepcopy(states)
                for r in changed[-1]["inventory_v1"]:
                    r.update(bad)
                self.assertFalse(show(changed, samples=[])[1])
            for r in states[-1]["inventory_v1"]:
                r["items"][0][1] = NAME
            self.assertFalse(show(states, samples=[])[1])

    def test_later_cell_change_breaks_only_that_stack(self):
        for units in (0, 4):
            states = journey()
            point(states[1], 49, units, item="Regal Orb", index=2)
            self.assertEqual([p["delta"] for p in show(states)[1]], [2])
            point(states[1], 50, units, item="Regal Orb", index=1)
            self.assertFalse(show(states)[1])
        # A post-deposit empty cell in the stash cannot veto prior evidence.
        states = journey()
        point(states[-1], 96, 0, tag="inventory_v1", panel="currency", guard="Reading")
        self.assertEqual([p["delta"] for p in show(states)[1]], [2])
