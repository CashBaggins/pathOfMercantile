"""All fixtures simulated. No live recorder, game, clipboard, DB or desktop access."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import closing
from atlas_setup import Setup, AtlasHistory, replay
from tablet_choices import Choices, choices_file
import monitor_receipts as ui
from test_atlas_setup import state, copy, entry, STONE, TABLET


def tab(name, n):
    return TABLET.replace("Sample", name).replace("4 uses", str(n) + " uses")


a, b, c = tab("Delirium", 3), tab("Expedition", 5), tab("Breach", 4)


def start(*texts):
    return [state(108, *(copy(s, 101 + i) for i, s in enumerate(texts)))]


def play(states, **kw):
    return replay(states, "P", 300, Setup(**kw))


def counts(s):
    return [(t.slot, t.copy.name.split()[0], t.left) for t in s.tablets]


def run(t, n, stone=STONE):
    return [state(t, copy(stone, t)), entry(t + 1, seed=str(n), instance=str(n))]


def simulate():
    return play(start(a, b, c))


def history_fixture():
    return start(a, b, c) + run(112, 1) + [entry(124, instance="return")]


class Slots(unittest.TestCase):
    def test_expiry_and_reuse(self):
        states = start(tab("Delirium", 1), b) + run(110, 1)
        self.assertEqual(counts(play(states)), [(2, "Expedition", 4)])
        states += [state(114, copy(c, 114))]
        self.assertEqual(counts(play(states)), [(1, "Breach", 4), (2, "Expedition", 4)])
        for i in range(4):
            states += run(120 + i * 2, 2 + i)
        self.assertEqual(counts(play(states)), [])

    def test_recopy_and_zero(self):
        event = copy(tab("Delirium", 9), 112)
        states = start(a, b) + [state(114, event), state(115, event)]
        self.assertEqual(
            counts(play(states)), [(1, "Delirium", 9), (2, "Expedition", 5)]
        )
        self.assertEqual(
            counts(play(states + [state(119, copy(tab("Delirium", 0), 119))])),
            [(2, "Expedition", 5)],
        )

    def test_missing_uses_and_lookalikes(self):
        blank = a.replace("3 uses remaining\n", "")
        self.assertEqual(counts(play(start(blank)))[0][-1], None)
        self.assertEqual(counts(play(start(a, blank)))[0][-1], 3)
        self.assertEqual(
            len(play(start(a, a.replace("Some modifier", "Another modifier"))).tablets),
            2,
        )

    def test_ordered_refresh(self):
        states = start(a, b) + [
            state(120, copy(tab("Delirium", 1), 110)),
            state(115, copy(tab("Delirium", 4), 113)),
        ]
        self.assertEqual(
            counts(play(states)), [(1, "Delirium", 4), (2, "Expedition", 5)]
        )

    def test_capacity(self):
        for n in range(1, 7):
            stone = STONE.split("{")[0] + "{ Prefix Modifier }\nA\n" * n
            got = play(start(a, b, c) + run(115, 1, stone), limit=3)
            self.assertEqual(
                [t.left for t in got.tablets],
                [2, 4 if n >= 3 else 5, 3 if n == 6 else 4],
            )
        self.assertTrue(play(start(a, b), limit=1).pending)
        self.assertRaises(ValueError, Setup, limit=4)

    def test_unknown_capacity_separate(self):
        setup = play(start(a, b) + [entry(110), entry(111)])
        self.assertEqual([t.gaps for t in setup.tablets], [1, 1])
        self.assertEqual([t.left for t in setup.tablets], [3, 5])
        self.assertEqual(ui.count_source(setup.tablets[0], ()), "Check uses")

    def test_return_and_special(self):
        s = (
            start(a, b)
            + run(110, 1)
            + [
                entry(113, "HideoutTest"),
                entry(114, instance="new"),
                entry(115, "MapMothersoul_Female_Quest", "3", "special"),
                entry(116, "MapUniqueExample", "4", "unique"),
            ]
        )
        self.assertEqual(counts(play(s)), [(1, "Delirium", 2), (2, "Expedition", 4)])

    def test_first_answer_creates_private_profile_store_only_on_save(self):
        with tempfile.TemporaryDirectory() as d:
            profile = Path(d) / "league"
            path = choices_file(profile)
            self.assertEqual(path, profile / "live" / "character" / "slot-answers.sqlite3")
            store = Choices(path)
            self.assertEqual(store.read(profile.name, "P"), {})
            self.assertFalse(profile.exists())
            pending = play(history_fixture(), league=profile.name).pending
            action, slot = next(iter(pending.options))
            store.save(profile.name, pending, action, slot)
            self.assertEqual(Choices(path).read(profile.name, "P"),
                             {pending.ticket: (action, slot)})
            self.assertFalse(choices_file(Path(d) / "other").exists())

    def test_conflict_button_replay(self):
        s = history_fixture()
        blocked = play(s)
        self.assertIsNotNone(blocked.pending)
        self.assertEqual(blocked.stone, None)
        self.assertEqual(counts(blocked), counts(play(start(a, b))))
        image, buttons = ui.conflict_card(blocked)
        self.assertEqual(len(buttons), 5)
        self.assertEqual(set(buttons), set(blocked.pending.options))
        with tempfile.TemporaryDirectory() as d:
            for i, choice in enumerate(buttons):
                path = Path(d) / f"test{i}.sqlite3"
                history = AtlasHistory(Choices(path))
                history.pending = blocked.pending
                card = object.__new__(ui.Prompt)
                card.pending = blocked.pending
                card.buttons = buttons
                card.on_choose = history.resolve
                x, y, r, h = buttons[choice]
                card.click(SimpleNamespace(x=(x + r) // 2, y=(y + h) // 2))
                answers = Choices(path).read(history.league, "P")
                self.assertFalse(Choices(path).read(history.league, "Q"))
                self.assertFalse(Choices(path).read("other", "P"))
                self.assertEqual(answers[blocked.pending.ticket], choice)
                resumed = play(s, decisions=answers)
                self.assertIsNone(resumed.pending)
                target = [(1, "Delirium", 2), (2, "Expedition", 4)]
                if choice[1]:
                    target[choice[1] - 1] = (choice[1], "Breach", 3)
                self.assertEqual(counts(resumed), target)
                self.assertTrue(
                    play(start(tab("Delirium", 5), b, c), decisions=answers).pending
                )

    def test_multiple_prompts(self):
        s = start(a, b, c, tab("Ritual", 4), STONE)
        first = play(s)
        self.assertTrue(first.stone)
        decisions = {first.pending.ticket: ("cancel", 0)}
        other = play(s, decisions=decisions)
        self.assertEqual(other.pending.row.name, "Ritual Tablet")

    def test_history_restart(self):
        with tempfile.TemporaryDirectory() as d, closing(
            sqlite3.connect(":memory:")
        ) as db:
            db.executescript(
                'CREATE TABLE gold_sessions(id,start);CREATE TABLE gold_states(session,start,trace);INSERT INTO gold_sessions VALUES("s",100)'
            )
            db.executemany(
                "INSERT INTO gold_states VALUES (?,?,?)",
                [(sid, t, raw) for sid, _, t, raw in history_fixture()],
            )
            path = Path(d) / "test.sqlite3"

            def refresh():
                h = AtlasHistory(Choices(path))
                sid, st, t, trace = entry(160, instance="d", sid="two", start=156)
                return h, h.setup(
                    db, [dict(start=t, trace=trace)], dict(id=sid, start=st), "P", 170
                )

            h, s = refresh()
            self.assertTrue(s.pending)
            h.resolve(s.pending, "already_empty", 2)
            live = refresh()[1]
            self.assertEqual(counts(live), [(1, "Delirium", 2), (2, "Breach", 3)])
            self.assertTrue(all(t.carried for t in live.tablets))

    def test_ui_cancel(self):
        setup = simulate()
        with patch.object(ui, "Prompt") as factory, patch.object(ui, "Layer") as layer:
            ui_obj = ui.Receipts(Mock(), (-1024, 0, 0, 560))
            ui_obj.history = Mock()
            factory.return_value.pending = setup.pending
            ui_obj.accept(("s", "P"), (), setup)
            ui_obj.accept(("s", "P"), (), setup)
            factory.assert_called_once()
            ui_obj.choose(setup.pending, "cancel", 0)
            ui_obj.history.resolve.assert_called_once_with(setup.pending, "cancel", 0)
            ui_obj.accept(("s", "P"), (), play(start(a, b)))
            layer.assert_called_once()
            ui_obj.close()


if __name__ == "__main__":
    unittest.main()
