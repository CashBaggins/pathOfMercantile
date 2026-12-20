"""Native teleprompter drawing contract. No windows, hooks or capture devices."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import gold_monitor as ui
import grind


class PaceDisplayTests(unittest.TestCase):
    def setUp(self):
        self.pace = SimpleNamespace(
            activity="vendor", grinding=True, share=23 / 53,
            grind=SimpleNamespace(seconds=23 * 60, gph=273000, xph=100000000),
            session=SimpleNamespace(gph=118000, xph=43000000),
            xp_estimated=True, mixed_xp=0,
        )
        self.board = ui.Board(level=71, live={"focus": "foreground"})
        self.board.pace = self.pace

    def strip(self, pct=17, error=False):
        panel = Mock(w=1008, h=31)
        ui.draw_xp(panel, self.board, pct, error=error)
        return {call.args[0]: call.args[2] for call in panel.text.call_args_list}

    def test_mockup_positions_and_distinct_rates(self):
        self.assertEqual(self.strip(), {
            13: "LV", 32: "71", 360: "≈ 17%", 371: "ETA", 445: "—",
            473: "GRIND", 546: "23m", 586: "43%", 636: "273K", 641: "GPH",
            727: "≈100M", 732: "XPH", 785: "SESSION", 885: "118K", 890: "GPH",
            962: "≈43M", 995: "XPH",
        })
        self.pace.xp_estimated = False
        self.pace.mixed_xp = 1
        self.assertEqual(self.strip()[727], "≈100M")
        self.assertEqual(self.strip()[962], "43M")

    def test_missing_bar_does_not_hide_measured_rates(self):
        self.pace.grind.gph = None
        self.pace.session.gph = 0
        self.pace.session.xph = -15500
        self.pace.grind.seconds = 72000
        self.board.live["focus"] = "background"
        cells = self.strip(None)
        self.assertEqual((cells[445], cells[546]), ("XP  ·  Away", "20h"))
        self.assertEqual((cells[636], cells[885], cells[962]), ("—", "0", "≈(16K)"))
        self.assertEqual(self.strip(error=True)[727], "—")
        self.board.pace = None
        self.assertEqual(self.strip()[586], "—")

    def test_board_contract_and_interrupted_read(self):
        self.board.pace = grind.measure(
            [dict(a=0, b=75, focus="background"),
             dict(a=75, b=100, focus="foreground", panel=None, kind="field", code="Map_Test")],
            [], [], [(92, 97, 0, None, None)], 100, first_gold=2)
        cells = self.strip()
        self.assertEqual((cells[586], cells[636], cells[727]), ("25%", "—", "—"))
        self.assertEqual((cells[885], cells[962]), ("0", "≈0"))
        for pace, error in ((self.board.pace, True), (None, False)):
            panel = Mock(w=242, h=211)
            ui.draw_statement(panel, ui.Row("Session"), pace, error=error)
            panel.c.create_oval.assert_not_called()
            self.assertIn("—", [call.args[2] for call in panel.text.call_args_list])

    def test_activity_is_in_the_statement_header_only(self):
        original = None
        for mode, active, color in (("mapping", True, ui.MINT), ("vendor", True, ui.MINT),
                                    ("market", False, ui.SUB), ("uncertain", False, ui.AMBER),
                                    ("stale", False, ui.AMBER), ("away", False, ui.SUB),
                                    ("stopped", False, ui.SUB)):
            self.pace.activity, self.pace.grinding = mode, active
            panel = Mock(w=242, h=211)
            ui.draw_statement(panel, ui.Row("Session", town=300, home=120, unknown=60), self.pace)
            if mode in ("stale", "stopped"):
                panel.c.create_oval.assert_not_called()
            else:
                panel.c.create_oval.assert_called_once_with(87, 10, 93, 16, fill=color, outline=color)
            labels = [call.args for call in panel.text.call_args_list]
            self.assertIn((100, 13, mode.upper(), 13, color), labels)
            rest = [item for item in labels if item[1] != 13]
            self.assertTrue({"Town", "Hideout", "Other / unknown"} <= {x[2] for x in rest})
            original = original or rest
            self.assertEqual(rest, original)
