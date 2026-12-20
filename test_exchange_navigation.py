"""Offline exchange checks. All input and screen access are mocked."""
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from PIL import Image

import game_gui_navigator as nav
import game_data_get as scanner
import scan_planner as planner
from ascan_settings import PRESETS, PROFILE, read_json


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.focus = self.enterContext(patch.object(nav, "require_game_focus"))
        self.delay = self.enterContext(patch.object(nav, "human_like_delay"))
        self.enterContext(patch.object(nav, "_find_and_click", return_value=True))
        self.enterContext(patch("game_helper_functions.time.sleep"))
        for name in ("screenshot", "press", "mouseDown", "mouseUp", "moveTo", "click", "typewrite"):
            setattr(self, name, self.enterContext(patch.object(nav.pyautogui, name)))
        self.blank = Image.new("RGB", (2560, 1440))

    def exchange(self, x):
        screen = self.blank.copy()
        with Image.open("templates/have_banner.png") as banner:
            screen.paste(banner, (x, 245))
        return screen

    def picker(self, currency=None, light=155, label=True):
        screen = self.blank.copy()
        if label:
            with Image.open("templates/picker_all.png") as tab:
                screen.paste(tab, (706, 200))
        screen.paste((light, light, light), (860, 204, 918, 235))
        with Image.open("templates/search_box_anchor.png") as search:
            # Only the clear icon, no placeholder text.
            screen.paste(search.crop((340, 7, 374, 36)), (1543, 1239))
        if currency:
            with Image.open(nav.config["currency_name_templates"][currency]) as row:
                screen.paste(row, (1312, 364))
        return screen

    def test_inventory_toggled_once_even_if_layout_lags(self):
        shifted = self.exchange(1070)
        self.screenshot.side_effect = [shifted, shifted, self.exchange(1514)]
        nav._center_exchange()
        self.press.assert_called_once_with("i")

    def test_centered_or_unknown_never_toggle(self):
        self.screenshot.return_value = self.exchange(1514)
        nav._center_exchange()
        self.screenshot.return_value = self.blank
        with self.assertRaises(nav.ActionFailedException):
            nav._center_exchange()
        self.press.assert_not_called()

    def test_visible_currency_needs_no_typing(self):
        self.screenshot.side_effect = [self.picker("Divine Orb"), self.exchange(1514)]
        nav.select_currency("Divine Orb", "currency_have_window")
        self.typewrite.assert_not_called()
        self.click.assert_not_called()
        self.mouseDown.assert_called_once()

    def test_owned_must_switch_before_even_a_visible_result_on_either_side(self):
        for selector in ("currency_have_window", "currency_want_window"):
            with self.subTest(selector=selector):
                self.click.reset_mock()
                self.delay.reset_mock()
                owned = self.picker("Chaos Orb", light=100)
                ready = self.picker("Chaos Orb")
                self.screenshot.side_effect = [owned, owned, ready, self.exchange(1514)]
                with patch.object(nav, "_find_and_click_currency",
                                  wraps=nav._find_and_click_currency) as lookup:
                    nav.select_currency("Chaos Orb", selector)
                self.click.assert_called_once_with(890, 220)
                self.assertEqual(lookup.call_count, 1)
                self.assertIs(lookup.call_args.args[1].frame, ready)
                self.typewrite.assert_not_called()
                self.assertEqual(self.delay.call_args_list, [
                    call(0.375, 0.625), call(0.125, 0.25), call(0.05, 0.12),
                    call(0.086, 0.122), call(0.125, 0.25)])

    def test_zero_owned_chaos_rechecks_all_before_and_after_typing(self):
        self.screenshot.side_effect = [self.picker(light=100), self.picker(),
                                      self.picker("Chaos Orb"), self.exchange(1514)]
        with patch.object(nav, "get_settings", return_value=SimpleNamespace(profile=True)):
            nav.select_currency("Chaos Orb", "currency_have_window")
        self.assertEqual(self.click.call_args_list, [call(890, 220), call(1393, 1253)])
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), "Chaos Orb")
        self.mouseDown.assert_called_once()
        self.assertEqual(self.delay.call_args_list, [
            call(0.375, 0.625), call(0.125, 0.25), call(0.125, 0.25),
            call(0.125, 0.25), call(0.05, 0.12), call(0.086, 0.122), call(0.125, 0.25)])

    def test_failed_switch_or_unclear_tab_stops_without_typing_or_selecting(self):
        for frame, clicks in [(self.picker("Chaos Orb", light=100), 1),
                              (self.picker(light=133), 0), (self.picker(label=False), 0)]:
            with self.subTest(clicks=clicks):
                self.click.reset_mock()
                self.screenshot.return_value = frame
                with self.assertRaises(nav.ActionFailedException):
                    nav.select_currency("Chaos Orb", "currency_have_window")
                self.assertEqual(self.click.call_count, clicks)
                self.typewrite.assert_not_called()
                self.mouseDown.assert_not_called()

    def test_changed_filter_during_search_cannot_supply_a_result(self):
        self.screenshot.side_effect = [self.picker()] + [self.picker("Chaos Orb", light=100)] * 3
        with self.assertRaises(nav.ActionFailedException):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.mouseDown.assert_not_called()

    def test_focus_loss_before_switch_sends_no_input(self):
        self.screenshot.return_value = self.picker(light=100)
        self.focus.side_effect = [None, SystemExit]
        with self.assertRaises(SystemExit):
            nav.select_currency("Chaos Orb", "currency_have_window")
        self.click.assert_not_called()
        self.moveTo.assert_not_called()
        self.typewrite.assert_not_called()

    def test_every_picker_is_checked_for_presets_discovery_and_refresh(self):
        base = read_json(PROFILE / PRESETS["alchemy-capped"])
        route = [planner.CHAOS, planner.EX, planner.ALCH]
        target = dict(route=route, legs=list(zip(route, route[1:] + route[:1])))
        plans = [planner.prepare(base, 15, planner.CROSSES[:n]) for n in planner.OPTIONS.values()]
        plans.extend([planner.prepare(base, 15, [planner.CROSSES[-1]]),
                      planner.prepare(base, 15, [], target)])
        configs = [read_json(PROFILE / path) for path in PRESETS.values()]
        configs.extend(planner.effective(plan, base) for plan in plans)
        owned = nav.Picker(self.blank, (1393, 1253), False)
        ready = owned._replace(all_selected=True)
        for method in ("open_trade_window", "close_trade_window", "capture_market_data", "_is_centered"):
            self.enterContext(patch.object(nav, method, return_value=True))
        for config in configs:
            groups = config["trade_sessions"]
            names = [name for group in groups
                     for name in (group["base_currency"], *group["target_currencies"])]
            self.click.reset_mock()
            with (patch.object(nav, "_picker_frame", side_effect=[owned, ready] * len(names)),
                  patch.object(nav, "_find_and_click_currency", return_value=True) as select):
                scanner.capture_cycle(16, groups)
            self.assertEqual(select.call_args_list, [call(name, ready) for name in names])
            self.assertEqual(self.click.call_count, len(names))

    def test_fallback_and_no_typing_outside_picker(self):
        self.screenshot.return_value = self.blank
        with self.assertRaises(nav.ActionFailedException):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.typewrite.assert_not_called()
        self.click.assert_not_called()
        self.screenshot.side_effect = [self.picker(), self.picker("Chaos Orb"), self.exchange(1514)]
        nav.select_currency("Chaos Orb", "currency_want_window")
        self.assertEqual(self.typewrite.call_args.args[0], "Chaos Orb")
        self.mouseDown.assert_called_once()
