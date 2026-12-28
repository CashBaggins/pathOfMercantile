"""Offline Atlas declarations, using the actual capture boundary and saved trace shape."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

import campaign_gold
import monitor_receipts as ui
from atlas_setup import AtlasHistory, replay
from map_device import device_copy
from monitor_data import read_board
from test_map_device import STONE, TABLET

FIRST = TABLET.replace("4 uses", "2 uses").replace("Sample", "Breach")
SECOND = FIRST.replace("Breach", "Expedition")


def copy(text, t, sid="s", player="P", scene="Atlas", batch=False):
    ctx = SimpleNamespace(pid=7, watch=player, scene=scene)
    at = datetime.fromtimestamp(t, timezone.utc).isoformat()
    event = device_copy(
        ctx, id=str(t), at=at, session=sid, player=player, foreground_pid=7, text=text, batch=batch
    )
    if event:
        event.update(source_tick=t, utc=at)
    return event


def state(t, *copies, events=(), sid="s", start=100, player="P"):
    trace = dict(watch=player, log=True, device_v1=list(copies), events=events)
    return sid, start, t, json.dumps(trace)


def entry(t, area="MapField", seed="1", instance="a", **kw):
    return state(t, events=[dict(kind="entry", area=area, seed=seed, client_instance_id=instance)], **kw)


def counts(setup):
    return {t.copy.name: t.left for t in setup.tablets}


class DeclaredSetup(unittest.TestCase):
    def setUp(self):
        self.start = [state(105, copy(FIRST, 101), copy(SECOND, 102), copy(STONE, 103))]

    def test_two_uses_two_maps_and_release_on_zero(self):
        states = self.start.copy()
        a = replay(states, "P", 200)
        self.assertEqual([t.left for t in a.tablets], [2, 2])
        self.assertEqual(a.stone.tier, 8)
        states.extend(
            [
                entry(110),
                entry(111, "HideoutTest"),
                entry(112),
                state(113, events=[dict(kind="death")]),
                entry(114, instance="b"),
                entry(115, "Delirium_Boss"),
                entry(116, "MapUniqueExample"),
            ]
        )
        b = replay(states, "P", 200)
        self.assertIsNone(b.stone)
        self.assertEqual([t.left for t in b.tablets], [1, 1])
        self.assertEqual(ui.count_source(b.tablets[0], set()), "Estimated · 1 map")
        # New run, no new copy. Returning to the first layout is still not a third use.
        states.extend([entry(120, "MapHill", "2", "c"), entry(121), state(122, copy(STONE, 122))])
        c = replay(states, "P", 200)
        self.assertEqual([t.left for t in c.tablets], [1, 1])
        self.assertEqual(ui.count_source(c.tablets[0], set()), "Check uses")
        self.assertIsNotNone(c.stone)
        self.assertEqual(replay(states, "P", 200), c)
        self.assertFalse(replay(states + [entry(130, "MapHill", "3", "d")], "P", 200).tablets)

    def test_recopies_correct_uses_without_duplication_or_name_only_merges(self):
        fix = copy(FIRST.replace("2 uses", "7 uses"), 116)
        states = self.start + [entry(110), state(116, fix), state(117, fix)]
        result = replay(states, "P", 200)
        self.assertEqual(counts(result), {"Breach Tablet": 7, "Expedition Tablet": 1})
        self.assertEqual(ui.count_source(result.tablets[0], {("s", "P", "116")}), "Just read")
        states.append(state(118, copy(FIRST.replace("Some modifier", "Other modifier"), 118)))
        self.assertEqual(len(replay(states, "P", 200).tablets), 2)
        states.append(entry(125, seed="2", instance="c"))
        self.assertIsNotNone(replay(states, "P", 200).pending)
        self.assertEqual([x.left for x in replay(states, "P", 200).tablets], [7, 1])

    def test_copy_order_beats_delivery_order_and_same_tick_log_precedes_copy(self):
        other = copy(STONE.replace("Road", "Trail"), 119)
        states = [
            entry(110),
            state(115, copy(FIRST, 102), copy(STONE, 104)),
            state(120, other),
            state(121, copy(STONE, 118)),
        ]
        result = replay(states, "P", 200)
        self.assertEqual(result.stone.name, "Example Trail")
        self.assertEqual(result.tablets[0].left, 1)
        same = state(123, copy(STONE, 123), events=[dict(kind="entry", area="MapHill", seed="3")])
        self.assertEqual(replay(states + [same], "P", 200).stone.key[-1], "123")

    def test_everything_outside_atlas_and_collect_maps_ignored(self):
        for scene, batch in (("Atlas", True), ("Hideout", False), ("", False)):
            self.assertIsNone(copy(STONE, 106, scene=scene, batch=batch))
            self.assertIsNone(copy(FIRST, 106, scene=scene, batch=batch))
        bad = state(108, copy(FIRST, 106, player="Q"), copy(SECOND, 107, sid="x"), dict(kind="gap"))
        result = replay(self.start + [bad, entry(109, player="Q")], "P", 200)
        self.assertEqual(result, replay(self.start, "P", 200))
        self.assertFalse(replay(self.start, "Q", 200).tablets)

    def test_login_and_malformed_input_do_not_manufacture_a_use(self):
        states = self.start + [
            entry(110),
            ("s", 100, 111, "{"),
            state(112, None, events=[dict(kind="login"), dict(kind="entry", area="MapField", seed=[])]),
            entry(113, instance="b"),
            entry(114, seed=None, instance=None),
        ]
        result = replay(states, "P", 200)
        self.assertEqual([t.left for t in result.tablets], [1, 1])
        self.assertIsNone(result.stone)

    def test_missing_uses_not_zero_and_expired_rows_retire(self):
        no_count = FIRST.replace("2 uses remaining\n", "")
        result = replay([state(102, copy(no_count, 102)), entry(105)], "P", 200)
        self.assertIsNone(result.tablets[0].left)
        states = self.start + [
            entry(110),
            state(114, copy(STONE, 114)), entry(115, "MapOther", "2", "b"),
            state(116, copy(FIRST.replace("2 uses", "10 uses"), 116)),
        ]
        self.assertEqual(counts(replay(states, "P", 200)), {"Breach Tablet": 10})

    def test_session_change_keeps_tablets_not_the_pending_stone_or_process_local_ids(self):
        previous = self.start + [entry(110), state(115, copy(STONE, 115))]
        current = [entry(151, instance="b", sid="next", start=150)]
        before = replay(previous + current, "P", 200)
        self.assertIsNone(before.stone)
        self.assertEqual([t.left for t in before.tablets], [1, 1])
        current.append(state(158,copy(STONE,158,sid="next"),sid="next",start=150))
        current.append(entry(160, "MapHill", "4", "a", sid="next", start=150))
        self.assertEqual([t.left for t in replay(previous + current, "P", 200).tablets], [])

    def test_fresh_setup_and_cross_session_carry_in_real_board_snapshot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "live").mkdir()
        path = root / "observations.sqlite3"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        campaign_gold.initialize(db)
        db.execute("INSERT INTO gold_sessions VALUES ('s',100,130,130,NULL)")
        db.execute("INSERT INTO gold_sessions VALUES ('next',150,160,NULL,NULL)")

        def save(s, stop):
            sid, _, t, trace = s
            db.execute(
                """INSERT INTO gold_states(session,start,stop,focus,wallet_state,trace,area)
                        VALUES(?,?,?,'foreground','hidden',?,'')""",
                (sid, t, stop, trace),
            )

        save(state(100), 105)
        save(self.start[0], 110)
        save(entry(110), 130)
        save(state(150, sid="next", start=150), 158)
        rolled = STONE.replace("--------", "--------\nPack Size: +12%\n--------", 1)
        save(state(158, copy(rolled, 157, sid="next"), sid="next", start=150), 160)
        db.commit()
        now = datetime.fromtimestamp(160, timezone.utc)

        def refresh(cache):
            with patch("monitor_data.wealth.report", side_effect=ValueError), self.assertLogs(
                level="WARNING"
            ):
                return read_board(path, now, {}, [], atlas=cache).receipts

        history = AtlasHistory()
        scope, copies, setup = refresh(history)
        self.assertEqual(scope, ("next", "P"))
        self.assertEqual(len(copies), 1)
        self.assertEqual([t.left for t in setup.tablets], [1, 1])
        self.assertTrue(all(t.carried for t in setup.tablets))
        self.assertEqual(refresh(history), refresh(AtlasHistory()))
        with patch.object(ui, "Layer") as layer, patch.object(ui, "time") as clock:
            clock.time.return_value = 155
            clock.monotonic.return_value = 1
            popup = ui.Receipts(Mock(), (-1024, 0, 0, 560))
            clock.time.return_value = 160
            popup.accept(scope, copies, setup)
            self.assertEqual([r.kind for r in popup.rows], ["waystone", "tablet", "tablet"])
            self.assertEqual(layer.call_args.args[0].size, (824, 358))
            popup.accept(*refresh(history))
            ui.Receipts(Mock(), (-1024, 0, 0, 560)).accept(*refresh(AtlasHistory()))
            layer.assert_called_once()
            popup.close()
