"""Offline producer/consumer fixtures. All observation clocks here are synthetic."""
import copy
from datetime import datetime, timezone
import json
import unittest

import area_evidence as ae
import area_probe
import inventory_value as iv
import monitor_data as md
import session_review as sr
import test_area_attribution as examples
from test_area_attribution import home, frame, project, OPEN, CLOSE
from test_area_flow import pair, project as shared, returns
from test_gui_evidence import ITEM, bag, move


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def event(t, sequence, n=1, opening="open", **changes):
    return dict(
        dict(
            id=f"{opening}/{sequence}",
            opening=opening,
            utc=utc(t),
            receipt=t + 0.34,
            area="A",
            seed=99,
            panel=None,
            visibility="visible",
            mask="-" * 12 + "+" + "?" * 47,
            items=[[12, ITEM, n, 0.97]],
            candidates=[],
            reasons=[],
        ),
        **changes,
    )


def trip(*events):
    states = examples.Acquisition.trip()
    for k in (4, 5, 7):
        states[k].pop("bag_cells")
    iv.add_context(states[4], json.dumps(dict(seed=99, inventory_probe_v1=list(events))))
    return states


def shown(at=3.27):
    return [event(at, 1), event(at + 0.35, 2)]


class ProbeEvidence(unittest.TestCase):
    def test_deferred_before_gap_delivered_after_close(self):
        a, b = shown()
        states = trip(dict(gap="hidden", utc=utc(3.86)), b, a)
        states[4]["wallet"] = "hidden"
        original = copy.deepcopy(states)
        raw = move(t=8.5, confirmed=8.5)
        result = project(states, movement=raw)
        self.assertEqual((result["area"], result["observed_at"]), ("A", 3.27))
        self.assertIn("probe", result["basis"])
        self.assertEqual(states, original)
        self.assertEqual(
            [raw[k] for k in ("delta", "div", "t", "confirmed")],
            [result[k] for k in ("delta", "div", "t", "confirmed")],
        )
        self.assertIsNone(project(states, anchors=[OPEN])["area"])
        self.assertEqual(ae.classify(states, [], [OPEN, CLOSE]), [])
        self.assertFalse(list(iv.replay(states, OPEN[1], [CLOSE], live=True)))

    def test_never_pool_runs_or_votes_across_feeds(self):
        a, b = shown()
        for events in (
            [a, a],
            [a, dict(a, id="new")],
            [a, dict(b, id=a["id"])],
            [a, dict(b, opening="again")],
            [b, dict(gap="hidden", utc=utc(3.4)), a],
            [a, b, dict(a, items=[[12, ITEM, 2, 0.98]])],
        ):
            with self.subTest(events=events):
                self.assertIsNone(project(trip(*events))["area"])
        states = trip(a)
        states[4]["inventory_v1"] = [examples.GuardedPoints.event(3.31, 1)]
        self.assertIsNone(project(states)["area"])
        states[4].pop("inventory_v1")
        states[4]["bag_cells"] = [frame(3.30, 1)]
        self.assertIsNone(project(states)["area"])
        states[4]["inventory_probe_v1"].append(b)
        self.assertEqual(project(states)["area"], "A")
        states[4]["bag_cells"] = [frame(3.27, 2)]
        self.assertIsNone(project(states)["area"])

    def test_visibility_mask_candidate_and_context_guards(self):
        a, b = shown()
        near = dict(mask="-" * 12 + "!" + "?" * 47, items=[], candidates=b["items"])
        for changes in (
            near,
            dict(candidates=b["items"]),
            dict(panel="stash"),
            dict(panel="vendor"),
            dict(panel="purchase"),
            dict(panel="exchange"),
            dict(panel="merchant"),
            dict(held=True),
            dict(seed=23),
            dict(area=None, seed=None),
            dict(visibility="hidden"),
            dict(receipt=5.3),
            dict(receipt=1),
            dict(utc="invalid"),
            dict(mask="-" * 12 + "c" + "?" * 47),
            dict(mask="." * 60),
            dict(mask="+" * 59),
            dict(items=[[12, ITEM, None, 0.96]], mask="-" * 12 + "q" + "?" * 47),
            dict(
                items=[[12, ITEM, 1, 0.98], [13, ITEM, 1, 0.94]],
                mask="-" * 12 + "++" + "?" * 46,
            ),
            dict(items=[[12, ITEM, True, 0.98]]),
            dict(items=None),
        ):
            with self.subTest(changes=changes):
                states = trip(a, dict(b, **changes))
                states[3]["label_probe_v1"] = [a, b]
                self.assertIsNone(project(states)["area"])
        for changes in (
            dict(seed=1),
            dict(login=True),
            dict(entry=True),
            dict(focus="background"),
            dict(focus="unobserved"),
            dict(unreliable=True),
        ):
            states = trip(a, b)
            states[4].update(changes)
            self.assertIsNone(project(states)["area"])
        states = trip(dict(a, visibility="unreadable"), b)
        self.assertEqual(project(states)["area"], "A")

    def test_suppressed_sequence_and_unrelated_uncertainty(self):
        a, b = shown()
        b.update(
            id="open/42",
            mask="-" * 12 + "hq+" + "?" * 45,
            items=[
                [12, "Other", None, 0.99],
                [13, "Extra", None, 0.97],
                [14, ITEM, 1, 0.97],
            ],
        )
        self.assertEqual(project(trip(a, b))["area"], "A")
        self.assertIsNone(project(trip(a, dict(gap="result overflow", lost=2, receipt=3.5), b))["area"])

    def test_primary_overlap_and_preexisting_stack(self):
        states = trip(*shown())
        states[4]["inventory_v1"] = [
            examples.GuardedPoints.event(3.27, 1),
            examples.GuardedPoints.event(3.62, 2),
        ]
        states[4]["bag_cells"] = [frame(3.27, 1)]
        result = project(states)
        self.assertEqual((result["delta"], result["area"]), (1, "A"))
        self.assertEqual(ae.summary([result])["inferred_gross"], result["div"])
        self.assertIsNone(project(states, anchors=[(0.5, {ITEM: 2}, {ITEM: 1}, None), CLOSE])["area"])
        self.assertIsNone(project(states, anchors=[OPEN, (8.5, {ITEM: 2}, {}, None)])["area"])
        states[1].pop("bag")
        states[1]["inventory_probe_v1"] = [event(1.1, 4, area="Home", opening="prior")]
        self.assertIsNone(project(states)["area"])

    def test_pending_and_intervening_wallet_updates(self):
        states = trip(*shown())
        unrelated = (
            5.9,
            {ITEM: 2, "Other": 4},
            {},
            dict(panel="essence", confirmed=["Other"]),
        )
        self.assertEqual(project(states, anchors=[OPEN, unrelated, CLOSE])["area"], "A")
        # A price mark must never become a bag reset even if its copied quantities look new.
        self.assertIsNone(iv.receipt({"Event": "Refresh"}, OPEN[1], lambda _: {ITEM: 100}))
        for check in (
            (5.9, None, {}, None),
            (5.9, {ITEM: 2}, {ITEM: 1}, None),
            (5.9, None, {}, dict(panel="currency", held=[ITEM])),
            (5.9, None, {}, dict(panel="currency", overlap=[ITEM])),
            (5.9, None, {}, dict(panel="currency", deferred=[ITEM])),
        ):
            self.assertIsNone(project(states, anchors=[OPEN, check, CLOSE])["area"])

    def test_actual_time_precedes_vendor_despite_late_delivery(self):
        states = returns()
        states[6].pop("bag_cells")
        states[7].pop("bag_cells")
        states[6]["inventory_probe_v1"] = [
            event(5.25, 1, 3, area="Home", receipt=6.1),
            event(5.6, 2, 3, area="Home", receipt=6.2),
        ]
        (r,) = shared(states)
        self.assertEqual((r["area"], r["observed_at"]), ("A", 5.25))
        self.assertTrue(r["allocation"][0]["estimate"])
        for panel in ("vendor", "exchange", "merchant", "stash", "craft"):
            altered = copy.deepcopy(states)
            altered[5]["panel"] = panel
            self.assertFalse(shared(altered)[0].get("allocation"))
        states[6]["inventory_probe_v1"][1]["opening"] = "another"
        self.assertFalse(shared(states)[0].get("allocation"))

    def test_partial_deposit_and_rearrangement(self):
        states = pair()[:9]
        states[1]["bag"] = bag(2)
        for k in [3, 4, 6]:
            states[k].pop("bag_cells")
        states[3]["inventory_probe_v1"] = [event(2.8, 1, 4)]
        states[4]["inventory_probe_v1"] = [
            event(3.8, 2, 4, mask="+" + "?" * 59, items=[[0, ITEM, 4, 0.99]])
        ]
        states[6]["inventory_probe_v1"] = [event(5.7, 3, 4, area="Home", opening="return")]
        states[7]["bag"] = states[8]["bag"] = bag(1)
        (row,) = shared(states, total=2, opening=2, closing=1)
        self.assertEqual((row["area"], row["delta"]), ("A", 2))
        self.assertFalse(shared(states, total=1, opening=2, closing=1)[0].get("allocation"))

    def test_peak_lost_and_replaced_before_transfer_is_ambiguous(self):
        states = pair()[:9]
        for k in (3, 4, 6):
            states[k].pop("bag_cells")
        states[3]["inventory_probe_v1"] = [event(2.7, 1, 3)]
        states[4]["inventory_probe_v1"] = [event(3.2, 2, 1), event(3.8, 3, 3)]
        states[6]["inventory_probe_v1"] = [event(5.7, 4, 3, area="Home", opening="return")]
        self.assertIsNone(shared(states)[0]["area"])

    def test_losing_a_repeat_vote_cannot_erase_a_reversal(self):
        states = pair()[:9]
        states[3].pop("bag_cells")
        states[3]["inventory_probe_v1"] = [event(2.7, 1, 3)]
        states[4]["inventory_probe_v1"] = [event(3.2, 2, 1)]
        states[4]["bag_cells"] = [frame(3.6, 3)]
        states[6]["bag_cells"] = [frame(5.6, 3)]
        self.assertIsNone(shared(states)[0]["area"])
        # Two later frames can outvote a singleton for support but the
        # first peak must still veto the attribution before any transfer.
        states[4].pop("bag_cells")
        states[4]["inventory_probe_v1"].extend(
            [event(3.4, 3, 3, opening="next"), event(3.7, 4, 3, opening="next")]
        )
        self.assertIsNone(shared(states)[0]["area"])

    def test_multiple_visits_one_wallet_and_no_pooled_repeats(self):
        states = pair()
        for k in [10, 11, 13]:
            states[k].pop("bag_cells")
        states[10]["inventory_probe_v1"] = [event(9.8, 1, 2, area="B", seed=42)]
        states[11]["inventory_probe_v1"] = [event(10.8, 2, 2, area="B", seed=42)]
        states[13]["inventory_probe_v1"] = [event(12.75, 3, 2, area="Home", opening="return")]
        (row,) = shared(states)
        self.assertEqual([(p["area"], p["units"]) for p in row["allocation"]], [("A", 1), ("B", 2)])
        self.assertEqual([x["div"] for x in ae.area_parts([row])], [0.25, 0.50])
        states[7] = home(7)
        states[8] = home(8)
        self.assertFalse(shared(states)[0].get("allocation"))

    def test_reopened_inventory_after_possible_salvage(self):
        states = returns()
        states[6].pop("bag_cells")
        states[7].pop("bag_cells")
        states[6]["inventory_probe_v1"] = [
            event(5.61, 1, 3, area="Home", receipt=6.1),
            event(5.82, 2, 3, area="Home", receipt=6.2),
        ]
        self.assertEqual(shared(states)[0]["area"], "A")
        # One interaction was seen before the first positive. Another
        # opening with the right quantity is not proof of a map drop.
        states[5].update(b=5.5, wallet="hidden")
        states.insert(6, dict(home(5.5), b=6))
        self.assertFalse(shared(states)[0].get("allocation"))
        self.assertTrue(ae.reopened_at_home(states, 5.61))

    def test_pre_wallet_frame_delivered_late_and_post_wallet_frame(self):
        states = returns()[:6]
        states[5]["b"] = 5.65
        states.extend(
            [
                dict(home(5.65, panel="vendor"), b=5.8),
                dict(home(5.8, panel="stash"), b=6),
                home(6, panel="stash"),
            ]
        )
        anchors = [OPEN, (5.91, {ITEM: 5}, {}, None)]
        raw = move(t=5.91, confirmed=5.91, delta=3)
        self.assertIsNone(project(states, anchors=anchors, movement=raw)["area"])
        first = event(5.27, 1, 3, area="Home", receipt=6.05)
        second = event(5.40, 2, 3, area="Home", receipt=6.11)
        states[8]["inventory_probe_v1"] = [second, first]
        late = project(states, anchors=anchors, movement=raw)
        self.assertEqual((late["area"], late["observed_at"], late["confirmed"]), ("A", 5.27, 5.91))
        # A post-check grab cannot supply a second vote.
        states[8]["inventory_probe_v1"] = [first, dict(second, utc=utc(5.94))]
        self.assertIsNone(project(states, anchors=anchors, movement=raw)["area"])
        # Include the case where both captures share the same recorder span.
        one = trip(event(3.2, 1), event(3.7, 2))
        runs = area_probe.index(one)
        from area_flow import _observations

        self.assertEqual(len(_observations(one, ITEM, {}, {}, runs, {}, 3.45)), 1)

    def test_multiple_overflowed_frames_cannot_vote_together(self):
        a, b = shown()
        states = trip(dict(gap="result overflow", receipt=4.05, lost=1), a, b)
        self.assertIsNone(project(states)["area"])

    def test_final_heartbeat_has_no_elapsed_time(self):
        a, b = shown()
        raw = [
            dict(
                start=3.0,
                stop=4.0,
                area="MapTest",
                focus="foreground",
                wallet_state="visible",
                scene="Test",
                trace=json.dumps(dict(seed=99)),
            ),
            dict(
                start=4.0,
                stop=4.0,
                area="MapTest",
                focus="foreground",
                wallet_state="hidden",
                scene="Test",
                trace=json.dumps(
                    dict(
                        seed=99,
                        inventory_probe_v1=[
                            dict(a, area="MapTest"),
                            dict(b, area="MapTest"),
                        ],
                    )
                ),
            ),
        ]
        states = sr.observed_states(raw, 3.0, 4.0)
        self.assertEqual(sum(s["b"] - s["a"] for s in states), 1)
        self.assertEqual(len(area_probe.index(states)[3.0, ITEM]), 2)
        raw[1]["area"] = "Elsewhere"
        self.assertFalse(area_probe.index(sr.observed_states(raw, 3.0, 4.0)))

    def test_shared_live_and_historical_projection(self):
        states = trip(*shown())
        states[5]["b"] += 90
        for s in states[6:]:
            s.update(a=s["a"] + 90, b=s["b"] + 90)
        raw = move(t=98.5, confirmed=98.5)
        rows = ae.classify(states, [raw], [OPEN, (98.5, *CLOSE[1:])])
        (live,) = md.area_rows(states, [], rows, [], True)
        (historical,) = sr.area_performance(states, rows, settled=True)
        self.assertEqual(historical["div"], raw["div"])
        self.assertEqual(historical["focused_rate"], live.rates()[1])
        self.assertGreater(historical["focused_rate"], 0)
        self.assertEqual(
            md.interval_rows(states, [], rows, 0, 99, 10),
            md.interval_rows(states, [], [raw], 0, 99, 10),
        )
