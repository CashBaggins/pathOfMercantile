"""Offline exchange checks. All input and screen access are mocked."""
from types import SimpleNamespace
from threading import Event
import ast
from pathlib import Path
import os
import unittest
from unittest.mock import call, patch

from PIL import Image

import game_gui_navigator as nav
import game_data_get as scanner
import scan_planner as planner
from ascan_settings import PRESETS, PROFILE, read_json


def offline_inputs(case):
    """Deny unplanned desktop calls even if the navigator takes a new path."""
    def denied(*args, **kwargs):
        raise AssertionError("Unexpected desktop I/O in offline navigation test")

    device = SimpleNamespace(locate=nav.pyautogui.locate,
                             ImageNotFoundException=nav.pyautogui.ImageNotFoundException,
                             MINIMUM_DURATION=nav.pyautogui.MINIMUM_DURATION,
                             easeOutQuad=nav.pyautogui.easeOutQuad)
    for key in ("screenshot", "locateOnScreen", "moveTo", "moveRel", "position",
                "keyDown", "keyUp", "press", "typewrite"):
        setattr(device, key, denied)
    case.enterContext(patch.object(nav, "pyautogui", device))
    case.enterContext(patch.object(nav, "buttons", SimpleNamespace(click=denied, held=denied)))


def exchange(x, currency=None, side=nav.labels.HAVE):
    screen = Image.new("RGB", (2560, 1440))
    with Image.open("templates/have_banner.png") as banner:
        screen.paste(banner, (x, 245))
    if currency:
        path = nav.config["currency_name_templates"][currency]
        name = Image.fromarray(nav.books._native(currency, path))
        screen.paste(name, (nav.books.SLOTS[side]+2, 320-name.height//2))
    return screen


def picker(currency=None, light=155, label=True, side=nav.labels.HAVE):
    screen = Image.new("RGB", (2560, 1440))
    if side:
        hue = (235, 178, 95) if side == nav.labels.HAVE else (242, 246, 117)
        screen.paste(hue, (1250, 145, 1290, 158))
    if label:
        with Image.open("templates/picker_all.png") as tab:
            screen.paste(tab, (706, 200))
    screen.paste((light, light, light), (860, 204, 918, 235))
    # Textured parchment must survive the tooltip shade.
    for x in range(868, 912, 4):
        screen.paste((light - 12,) * 3, (x, 208, x + 1, 232))
    with Image.open("templates/search_box_anchor.png") as search:
        # Only the clear icon, no placeholder text.
        screen.paste(search.crop((340, 7, 374, 36)), (1543, 1239))
    if currency:
        with Image.open(nav.config["currency_name_templates"][currency]) as row:
            screen.paste(row, (1312, 364))
    return screen


class MotionTests(unittest.TestCase):
    def test_all_navigation_moves_are_timed_and_clicks_cannot_reposition(self):
        # Even a coordinate-free PyAutoGUI click issues a zero-time move.
        for module in (nav, scanner, nav.buttons):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = ast.unparse(node.func)
                with self.subTest(module=module.__name__, line=node.lineno):
                    self.assertNotIn(name, {"pyautogui.click", "pyautogui.mouseDown", "pyautogui.mouseUp",
                                            "pyautogui.dragTo", "pyautogui.dragRel", "win32api.SetCursorPos"})
                    if name in {"pyautogui.moveTo", "pyautogui.moveRel"}:
                        args = {k.arg: ast.unparse(k.value) for k in node.keywords}
                        self.assertEqual(args.get("duration"), "get_mouse_speed()")
                        self.assertIn(args.get("tween"), ("focused_tween", "tween"))
        with patch("game_helper_functions.random_float", return_value=.15) as rng:
            self.assertGreater(nav.get_mouse_speed(), nav.pyautogui.MINIMUM_DURATION)
            rng.assert_called_once_with(.15, .4)

    def test_buttons_only_primary_flags_original_pauses_and_release_on_interrupt(self):
        buttons = nav.buttons
        with (patch.object(buttons.win32api, "mouse_event") as send,
              patch.object(buttons.win32api, "GetSystemMetrics") as swapped,
              patch.object(buttons.pyautogui, "failSafeCheck") as check,
              patch.object(buttons.time, "sleep") as pause):
            for swap, down, up in ((0, 2, 4), (1, 8, 16)):
                swapped.return_value = swap
                buttons.click()
                with self.assertRaises(SystemExit), buttons.held():
                    raise SystemExit()
                self.assertEqual(send.call_args_list, [call(flag, 0, 0, 0, 0)
                                                       for flag in (down | up, down, up)])
                self.assertEqual(pause.call_args_list, [call(nav.pyautogui.PAUSE)] * 3)
                send.reset_mock()
                pause.reset_mock()
            check.side_effect = nav.pyautogui.FailSafeException
            with self.assertRaises(nav.pyautogui.FailSafeException):
                buttons.click()
            send.assert_not_called()


class FocusTests(unittest.TestCase):
    """Verify window identity and the ordinary selector click without any desktop I/O."""

    def setUp(self):
        offline_inputs(self)
        self.settings = self.enterContext(
            patch.object(nav, "get_settings", return_value=SimpleNamespace(profile=True))
        )
        self.lost = self.enterContext(patch.object(nav, "focus_lost", Event()))
        self.focus = self.enterContext(patch.object(nav, "game_is_focused", return_value=True))
        self.owns = self.enterContext(patch.object(nav, "_owns_target", return_value=True))
        self.enterContext(patch.object(nav, "human_like_delay"))
        self.enterContext(patch("time.sleep"))
        self.move = self.enterContext(patch.object(nav.pyautogui, "moveTo"))
        self.enterContext(patch.object(nav.pyautogui, "position", side_effect=lambda: self.move.call_args.args))
        self.down = self.enterContext(patch.object(nav.buttons, "held"))
        self.up = self.down.return_value.__exit__
        self.click = self.enterContext(patch.object(nav.buttons, "click"))
        self.typewrite = self.enterContext(patch.object(nav.pyautogui, "typewrite"))
        self.screen = self.enterContext(patch.object(nav.pyautogui, "screenshot"))
        self.enterContext(
            patch.object(
                nav.pyautogui, "locateOnScreen", return_value=SimpleNamespace(left=1500, top=245)
            )
        )

    def test_brief_flicker_during_delay_expires_on_fresh_verified_view(self):
        self.lost.set()
        self.screen.return_value = exchange(1514)
        self.assertTrue(nav._is_centered())
        self.assertFalse(self.lost.is_set())
        self.click.assert_not_called()
        self.typewrite.assert_not_called()

    def test_visible_exchange_on_another_monitor_can_take_only_the_normal_click(self):
        self.focus.return_value = False
        with patch.object(nav, "_banner_matches", return_value=True) as match:
            for key in ("currency_have_window", "currency_want_window"):
                nav._find_and_click(key)
                self.assertEqual(match.call_args.args[0], nav.config["navigation"][key]["template"])
        self.assertEqual(self.down.call_count, 2)
        self.assertEqual(self.up.call_count, 2)
        self.assertEqual(self.down.call_args.args, ())
        self.typewrite.assert_not_called()
        with self.assertRaises(nav.FocusLost):
            nav.require_game_focus()

    def test_blocked_or_changed_target_never_gets_clicked(self):
        for focused, visible, matched in (
            (True, True, False),
            (True, False, True),
            (False, False, True),
            (False, True, False),
        ):
            self.focus.return_value = focused
            self.owns.return_value = visible
            with patch.dict(os.environ, POM_DESKTOP_GAME="111"), patch.object(
                nav, "_banner_matches", return_value=matched
            ), self.assertRaises(nav.FocusLost):
                nav._find_and_click("currency_have_window")
        self.down.assert_not_called()
        self.click.assert_not_called()

    def test_stale_currency_result_and_changed_filter_cannot_be_clicked(self):
        self.focus.return_value = False
        original = nav.Picker(picker("Chaos Orb"), (1393, 1253), True)
        for focused in (True, False):
            self.focus.return_value = focused
            for replacement in (picker("Divine Orb"), picker("Chaos Orb", light=100),
                                picker("Chaos Orb", side=nav.labels.WANT)):
                self.screen.return_value = replacement
                with self.assertRaises(nav.FocusLost):
                    nav._find_and_click_currency("Chaos Orb", original, side=nav.labels.HAVE)
        self.down.assert_not_called()
        self.click.assert_not_called()

    def test_native_name_cannot_lose_letters_even_if_whole_cell_still_matches(self):
        original = nav.Picker(picker("Chaos Orb"), (1393, 1253), True)
        path = nav.config["currency_name_templates"]["Chaos Orb"]
        covered = original.frame.copy()
        covered.paste((80, 80, 80), (1344, 366, 1364, 414))
        self.assertTrue(nav._match(path, covered, (1312, 364, 258, 53)))
        self.screen.return_value = covered
        with self.assertRaises(nav.FocusLost):
            nav._find_and_click_currency("Chaos Orb", original, side=nav.labels.HAVE)
        self.assertFalse(nav._find_and_click_currency(
            "Chaos Orb", original._replace(frame=covered), side=nav.labels.HAVE))
        self.down.assert_not_called()

    def test_native_hover_confirms_same_name_when_heading_and_tab_shaded(self):
        before = picker("Chaos Orb")
        frame = before.copy()
        box = (690, 110, 1390, 237)
        frame.paste(frame.crop(box).point(lambda x: x // 4), box)
        self.screen.return_value = frame
        self.assertTrue(nav._find_and_click_currency(
            "Chaos Orb", nav.Picker(before, (1393, 1253), True), side=nav.labels.HAVE))
        self.down.assert_called_once()
        self.assertTrue(1277 < self.move.call_args.args[0] < 1333)

    def test_unfocused_search_gets_no_keystrokes(self):
        self.focus.return_value = False
        self.screen.return_value = picker(side=nav.labels.WANT)
        with patch.object(nav, "_find_and_click"), self.assertRaises(nav.FocusLost):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.click.assert_called_once()
        self.typewrite.assert_not_called()

    def test_pointer_drift_does_not_snap_back_or_click(self):
        self.screen.return_value = picker()
        page = nav.Picker(self.screen.return_value, (1393, 1253), True)
        with patch.object(nav.pyautogui, "position", return_value=(50, 80)), self.assertRaises(nav.FocusLost):
            nav._picker_click(page.search_point, page)
        self.click.assert_not_called()
        self.assertEqual(self.move.call_count, 1)
        self.assertEqual(self.move.call_args.args, page.search_point)
        self.assertGreater(self.move.call_args.kwargs["duration"], .1)

    def test_npc_endpoint_includes_random_return_offset_and_pauses_on_drift(self):
        with (patch.object(nav, "gaussian_random_point_in_rect", return_value=(1100, 210)),
              patch.object(nav, "random_int", side_effect=[9, 3, -2, -1] * 2),
              patch.object(nav.pyautogui, "moveRel") as relative,
              patch.object(nav.pyautogui, "position",
                           side_effect=[(1100, 210), (1103, 209), (1100, 210), (1234, 209)])):
            nav._find_and_click("trader_npc")
            self.assertEqual([c.args for c in relative.call_args_list], [(9, -2), (-6, 1)])
            with self.assertRaises(nav.FocusLost):
                nav._find_and_click("trader_npc")
            self.click.assert_called_once_with()

    def test_switched_side_before_filter_or_search_never_clicks(self):
        for light in (100, 155):
            self.screen.side_effect = [picker(light=light), picker(light=light, side=nav.labels.WANT)]
            with patch.object(nav, "_find_and_click"), self.assertRaises(nav.FocusLost):
                nav.select_currency("Chaos Orb", nav.labels.HAVE)
        self.click.assert_not_called()
        self.typewrite.assert_not_called()

    def test_keyboard_waits_for_the_expected_click_to_restore_focus(self):
        self.focus.return_value = False
        self.screen.side_effect = [picker()] * 4 + [picker("Chaos Orb")] * 2 + [exchange(1514, "Chaos Orb")]

        def activate(*point):
            self.typewrite.assert_not_called()
            self.focus.return_value = True

        self.click.side_effect = activate
        with patch.object(nav, "_find_and_click"):
            nav.select_currency("Chaos Orb", "currency_have_window")
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), "Chaos Orb")
        self.assertEqual(self.click.call_args_list, [call(), call()])
        self.assertEqual([c.args for c in self.move.call_args_list[:2]], [(1393, 1253)] * 2)

    def test_mid_word_loss_still_stops_immediately(self):
        self.screen.return_value = picker(side=nav.labels.WANT)
        self.typewrite.side_effect = lambda *args, **kwargs: self.lost.set()
        with patch.object(nav, "_find_and_click"), self.assertRaises(nav.FocusLost):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.typewrite.assert_called_once()
        self.assertEqual(self.typewrite.call_args.args[0], "C")

    def test_keyboard_action_never_recovers_from_wrong_game_or_shutdown(self):
        self.focus.return_value = False
        with self.assertRaises(nav.FocusLost):
            nav._new_view()
        self.focus.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            nav._new_view(selector=True)
        self.move.assert_not_called()
        self.down.assert_not_called()

    def test_banner_must_be_present_in_same_centered_layout(self):
        frame = exchange(1514)
        self.screen.return_value = frame
        template = nav.config["navigation"]["currency_have_window"]["template"]
        with Image.open(template) as banner:
            region = (1514, 245, *banner.size)
        self.assertTrue(nav._banner_matches(template, region, 0.8))
        self.screen.return_value = exchange(1070)
        self.assertFalse(nav._banner_matches(template, region, 0.8))


class WindowOwnershipTests(unittest.TestCase):
    def test_original_process_and_unobstructed_calibrated_window_required(self):
        import win32gui, win32api, win32process

        with (
            patch.dict(os.environ, POM_DESKTOP_GAME="123"),
            patch.object(win32gui, "WindowFromPoint", return_value=80) as target,
            patch.object(win32gui, "GetWindowText", return_value="Path of Exile 2"),
            patch.object(win32gui, "IsWindowVisible", return_value=True),
            patch.object(win32gui, "IsIconic", return_value=False),
            patch.object(win32gui, "GetClientRect", return_value=(0, 0, 2560, 1440)),
            patch.object(win32gui, "ClientToScreen", return_value=(0, 0)) as origin,
            patch.object(win32api, "GetAsyncKeyState", return_value=0) as key,
            patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 123)) as pid,
        ):
            self.assertTrue(nav._owns_target((1456, 300)))
            target.assert_called_once_with((1456, 300))
            pid.return_value = (1, 333)
            self.assertFalse(nav._owns_target((1456, 300)))
            pid.return_value = (1, 123)
            origin.return_value = (100, 0)
            self.assertFalse(nav._owns_target((1456, 300)))
            origin.return_value = (0, 0)
            key.return_value = 0x8000
            self.assertFalse(nav._owns_target((1456, 300)))


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        offline_inputs(self)
        self.focus = self.enterContext(patch.object(nav, "require_game_focus"))
        self.delay = self.enterContext(patch.object(nav, "human_like_delay"))
        self.enterContext(patch.object(nav, "_find_and_click", return_value=True))
        self.enterContext(patch("game_helper_functions.time.sleep"))
        self.click = self.enterContext(patch.object(nav.buttons, "click"))
        self.mouseDown = self.enterContext(patch.object(nav.buttons, "held"))
        for name in ("screenshot", "press", "moveTo", "typewrite"):
            setattr(self, name, self.enterContext(patch.object(nav.pyautogui, name)))
        self.blank = Image.new("RGB", (2560, 1440))
        self.enterContext(patch.object(nav.pyautogui, "position", side_effect=lambda: self.moveTo.call_args.args))

    def test_inventory_toggled_once_even_if_layout_lags(self):
        shifted = exchange(1070)
        self.screenshot.side_effect = [shifted, shifted, exchange(1514)]
        nav._center_exchange()
        self.press.assert_called_once_with("i")

    def test_centered_or_unknown_never_toggle(self):
        self.screenshot.return_value = exchange(1514)
        nav._center_exchange()
        self.screenshot.return_value = self.blank
        with self.assertRaises(nav.ActionFailedException):
            nav._center_exchange()
        self.press.assert_not_called()

    def test_visible_currency_needs_no_typing(self):
        self.screenshot.side_effect = [picker("Divine Orb")] * 2 + [exchange(1514, "Divine Orb")]
        nav.select_currency("Divine Orb", "currency_have_window")
        self.typewrite.assert_not_called()
        self.click.assert_not_called()
        self.mouseDown.assert_called_once()

    def test_owned_must_switch_before_even_a_visible_result_on_either_side(self):
        for selector in ("currency_have_window", "currency_want_window"):
            with self.subTest(selector=selector):
                self.click.reset_mock()
                self.delay.reset_mock()
                owned = picker("Chaos Orb", light=100, side=selector)
                ready = picker("Chaos Orb", side=selector)
                self.screenshot.side_effect = [owned, owned, ready, ready, exchange(1514, "Chaos Orb", selector)]
                with patch.object(nav, "_find_and_click_currency",
                                  wraps=nav._find_and_click_currency) as lookup:
                    nav.select_currency("Chaos Orb", selector)
                self.click.assert_called_once_with()
                self.assertEqual(self.moveTo.call_args_list[-3].args, (890, 220))
                self.assertEqual(lookup.call_count, 1)
                self.assertIs(lookup.call_args.args[1].frame, ready)
                self.typewrite.assert_not_called()
                self.assertEqual(self.delay.call_args_list, [
                    call(0.375, 0.625), call(0.125, 0.25), call(0.05, 0.12),
                    call(0.086, 0.122), call(0.125, 0.25)])

    def test_zero_owned_chaos_rechecks_all_before_and_after_typing(self):
        self.screenshot.side_effect = [picker(light=100)] * 2 + [picker()] * 2 + [
            picker("Chaos Orb"), picker("Chaos Orb"), exchange(1514, "Chaos Orb")]
        with patch.object(nav, "get_settings", return_value=SimpleNamespace(profile=True)):
            nav.select_currency("Chaos Orb", "currency_have_window")
        self.assertEqual(self.click.call_args_list, [call(), call()])
        self.assertEqual([c.args for c in self.moveTo.call_args_list[:3]],
                         [(890, 220), (1393, 1253), (1393, 1253)])
        for move in self.moveTo.call_args_list:
            self.assertGreater(move.kwargs["duration"], 0.1)
            self.assertTrue(callable(move.kwargs["tween"]))
        self.mouseDown.assert_called_once_with()
        self.assertEqual("".join(c.args[0] for c in self.typewrite.call_args_list), "Chaos Orb")
        self.mouseDown.assert_called_once()
        self.assertEqual(self.delay.call_args_list, [
            call(0.375, 0.625), call(0.125, 0.25), call(0.125, 0.25),
            call(0.125, 0.25), call(0.05, 0.12), call(0.086, 0.122), call(0.125, 0.25)])

    def test_failed_switch_or_unclear_tab_stops_without_typing_or_selecting(self):
        for frame, clicks in [(picker("Chaos Orb", light=100), 1),
                              (picker(light=133), 0), (picker(label=False), 0)]:
            with self.subTest(clicks=clicks):
                self.click.reset_mock()
                self.screenshot.return_value = frame
                with self.assertRaises(nav.ActionFailedException):
                    nav.select_currency("Chaos Orb", "currency_have_window")
                self.assertEqual(self.click.call_count, clicks)
                self.typewrite.assert_not_called()
                self.mouseDown.assert_not_called()

    def test_changed_filter_during_search_cannot_supply_a_result(self):
        self.screenshot.side_effect = [picker(side=nav.labels.WANT)] * 2 + [
            picker("Chaos Orb", light=100, side=nav.labels.WANT)] * 3
        with self.assertRaisesRegex(nav.FocusLost, "All"):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.mouseDown.assert_not_called()

    def test_focus_loss_before_switch_sends_no_input(self):
        self.screenshot.return_value = picker(light=100)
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
        have, want = nav.labels.HAVE, nav.labels.WANT
        owned = {side: nav.Picker(picker(side=side, light=100), (1393, 1253), False)
                 for side in (have, want)}
        ready = {side: nav.Picker(picker(side=side), (1393, 1253), True, side) for side in (have, want)}
        for method in ("open_trade_window", "close_trade_window", "capture_market_data", "_verify_selected"):
            self.enterContext(patch.object(nav, method, return_value=True))
        for config in configs:
            groups = config["trade_sessions"]
            sides = [s for group in groups for s in [have] + [want] * len(group["target_currencies"])]
            frames = [page for s in sides for page in (owned[s], ready[s])]
            self.screenshot.side_effect = [owned[s].frame for s in sides]
            self.click.reset_mock()
            with (patch.object(nav, "_picker_frame", side_effect=frames),
                  patch.object(nav, "_find_and_click_currency", return_value=True) as select):
                scanner.capture_cycle(16, groups)
            expected = []
            for group in groups:
                expected.append(call(group["base_currency"], ready[have], side=have))
                expected.extend(call(t, ready[want], side=want)
                                for t in group["target_currencies"])
            self.assertEqual(select.call_args_list, expected)
            self.assertEqual(self.click.call_count, len(sides))

    def test_fallback_and_no_typing_outside_picker(self):
        self.screenshot.return_value = self.blank
        with self.assertRaises(nav.ActionFailedException):
            nav.select_currency("Chaos Orb", "currency_want_window")
        self.typewrite.assert_not_called()
        self.click.assert_not_called()
        self.screenshot.side_effect = [picker(side=nav.labels.WANT)] * 2 + [
            picker("Chaos Orb", side=nav.labels.WANT)] * 2 + [exchange(1514, "Chaos Orb", nav.labels.WANT)]
        nav.select_currency("Chaos Orb", "currency_want_window")
        self.assertEqual(self.typewrite.call_args.args[0], "Chaos Orb")
        self.mouseDown.assert_called_once()
