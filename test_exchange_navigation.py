"""Offline exchange checks. All input and screen access are mocked."""
import unittest
from unittest.mock import patch

from PIL import Image

import game_gui_navigator as nav


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(nav, "require_game_focus"))
        self.enterContext(patch.object(nav, "human_like_delay"))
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

    def picker(self, currency=None):
        screen = self.blank.copy()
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
        self.mouseDown.assert_called_once()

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
