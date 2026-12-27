import pyautogui
import pointer_buttons as buttons
import exchange_labels as labels
import book_capture as books
from scan_pause import BookUnverified, FocusLost
from PIL import Image, ImageStat
from typing import NamedTuple
import json
import os
from pathlib import Path
import scan_protocol
import time
from ascan_settings import get_settings
from datetime import datetime, timezone
from game_helper_functions import (
    human_like_delay,
    get_mouse_speed,
    secs_between_keys,
    gaussian_random_point_in_rect,
    retry_action,
    ActionFailedException,
    random_int
)

# --- Config Loading ---
try:
    with open('game_config.json', 'r') as f:
        config = json.load(f)
except FileNotFoundError:
    print("FATAL ERROR: game_config.json not found.")
    exit()


# --- PRIVATE HELPER FUNCTIONS (Internal Logic) ---

def game_is_focused():
    import win32gui
    import win32process
    from session import scan_stopping

    if scan_stopping():
        raise SystemExit("Scan cancelled. The overlay has closed.")
    hwnd = win32gui.GetForegroundWindow()
    pid = os.environ.get("POM_DESKTOP_GAME") or os.environ.get("POM_CAPTURE_PID")
    return (
        bool(hwnd)
        and win32gui.GetWindowText(hwnd) == "Path of Exile 2"
        and (not pid or win32process.GetWindowThreadProcessId(hwnd)[1] == int(pid))
    )


focus_lost = None


def require_game_focus():
    if get_settings().profile and (not game_is_focused() or (focus_lost and focus_lost.is_set())):
        raise FocusLost("Scan interrupted. Path of Exile 2 lost focus.")


def focused_tween(progress):
    require_game_focus()
    return pyautogui.easeOutQuad(progress)


def _owns_target(point):
    """Require a visible, unobstructed point inside the original calibrated game client."""
    import win32api
    import win32gui
    import win32process

    pid = os.environ.get("POM_DESKTOP_GAME") or os.environ.get("POM_CAPTURE_PID")
    if not pid or not pid.isdecimal():
        return False
    try:
        hwnd = win32gui.WindowFromPoint(tuple(map(int, point)))
        return (
            bool(hwnd)
            and win32gui.GetWindowText(hwnd) == "Path of Exile 2"
            and win32process.GetWindowThreadProcessId(hwnd)[1] == int(pid)
            and win32gui.IsWindowVisible(hwnd)
            and not win32gui.IsIconic(hwnd)
            and win32gui.GetClientRect(hwnd) == (0, 0, 2560, 1440)
            and win32gui.ClientToScreen(hwnd, (0, 0)) == (0, 0)
            and not any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 91, 92))
        )
    except win32gui.error:
        return False


def _new_view(*, selector=False):
    """Discard any previous view. The caller must match the next screen from scratch."""
    if focus_lost is not None:
        focus_lost.clear()
    try:
        require_game_focus()
    except FocusLost:
        if selector and _owns_target((1280, 720)):
            if focus_lost is not None:
                focus_lost.set()
            return
        # A short focus flicker before a new visual check needs no manual restart.
        for _ in range(8):
            time.sleep(0.1)
            if game_is_focused():
                if focus_lost is not None:
                    focus_lost.clear()
                require_game_focus()
                return
        raise


def _require_uncovered(point):
    # A topmost window can cover a target without taking keyboard focus.
    if (focus_lost is not None
            and (os.environ.get("POM_DESKTOP_GAME") or os.environ.get("POM_CAPTURE_PID"))
            and not _owns_target(point)):
        raise FocusLost("The game no longer owns the selector target.")


def _target_guard(point, verify=None, *, steady=None, stage="selector"):
    """An interrupted movement requires independent identification at its end."""
    try:
        require_game_focus()
    except FocusLost:
        if not _owns_target(point):
            raise FocusLost(f"{stage}: focus lost and target not owned at {point}.")
        if focus_lost is not None:
            focus_lost.set()
        if verify is not None:
            print(f"  [GUARD] {stage} at {point}: interruption, verifying independently.")
            if not verify():
                raise FocusLost(f"{stage}: independent verification failed after interruption.")
            if not _owns_target(point):
                raise FocusLost(f"{stage}: ownership changed during verification.")
    else:
        if verify is None:
            return
        _require_uncovered(point)
        if not (steady or verify)():
            raise FocusLost(f"{stage}: target unreadable during uninterrupted movement.")
        require_game_focus()  # Also check for a loss during the comparison.
        _require_uncovered(point)


def _move_to_selector(point):
    def tween(progress):
        _target_guard(point)
        return pyautogui.easeOutQuad(progress)

    _target_guard(point)
    pyautogui.moveTo(*point, duration=get_mouse_speed(), tween=tween)


def _check_pointer(point):
    if tuple(pyautogui.position()) != tuple(point):
        raise FocusLost("Pointer moved away from the verified target. Scan paused.")


def _slot_region(side):
    # Centered client coordinates. Only Have has a calibrated inventory-open anchor.
    x, y = config["navigation"][labels.HAVE]["centered"] if side == labels.HAVE else (848, 245)
    return x - 12, y - 12, 222, 64


def _banner_matches(template, location, confidence):
    """Strict reacquisition only. Never borrow continuity across a focus break."""
    frame = _screen()
    if frame is None or not _match(template, frame, location, confidence):
        print(f"  [GUARD] Interrupted opening at {location}: "
              f"{'no screen' if frame is None else 'heading did not match'}.")
        return False
    side = labels.HAVE if template == config["navigation"][labels.HAVE]["template"] else labels.WANT
    return _slot_evidence(frame, side, location, confidence) == "heading"


def _anchor(frame, key, region, confidence=.8):
    # Matching the local crop avoids converting the entire screen for each check.
    x, y, w, h = region
    crop = frame.crop((x, y, x+w, y+h))
    found = _match(config["navigation"][key]["template"], crop, (0, 0, w, h), confidence)
    return (x+int(found.left), y+int(found.top)) if found else None


def _slot_evidence(frame, side, location, confidence):
    """A verified click zone survives a shaded heading only on a corroborated layout."""
    have = config["navigation"][labels.HAVE]
    x, y = have["with_inventory"]
    if _anchor(frame, labels.HAVE, (x-12, y-12, 222, 64)):
        raise FocusLost(f"{side}: inventory displaced the exchange.")
    if _anchor(frame, "picker_all", config["navigation"]["picker_all"]["region"]):
        raise FocusLost(f"{side}: picker already open. Check the exchange.")
    region = _slot_region(side)
    target = _anchor(frame, side, region, confidence)
    if target:
        # A few pixels of template jitter stay inside the same slot. Do not retarget.
        if max(abs(target[0]-location[0]), abs(target[1]-location[1])) > 2:
            raise FocusLost(f"{side}: heading moved to {target}.")
        return "heading"
    other = labels.HAVE if side == labels.WANT else labels.WANT
    if _anchor(frame, other, region):
        raise FocusLost(f"{side}: opposite heading at the opening target.")
    opposite = _anchor(frame, other, _slot_region(other))
    ratio = _anchor(frame, "pre_screenshot_hover_target", (1160, 200, 250, 72))
    if opposite and ratio:
        ox, oy, _, _ = _slot_region(other)
        if max(abs(opposite[0] - ox - 12), abs(opposite[1] - oy - 12),
               abs(ratio[0] - 1181), abs(ratio[1] - 218)) > 2:
            raise FocusLost(f"{side}: exchange anchors displaced, opposite={opposite}, ratio={ratio}.")
        return "opposite heading and market ratio"
    print(f"  [GUARD] {side}: heading missing, opposite={opposite}, ratio={ratio}.")
    return None


def _save_strip(profile, frame, box, kind):
    folder = profile / "live" / "navigation"
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / f"{kind}-{i}.png" for i in range(6)]
    dest = min(paths, key=lambda p: p.stat().st_mtime_ns if p.exists() else -1)
    frame.crop(box).save(dest)
    return dest.name


def _diagnose_opening(frame, side, point):
    """At most six native header strips in the existing ignored desktop log directory."""
    profile = get_settings().profile
    if not isinstance(profile, Path) or frame is None or not game_is_focused():
        return
    x, y, width, height = _slot_region(side)
    if not all(_owns_target(p) for p in (point, (x, y), (x+width-1, y+height-1), (x+width//2, y+height//2))):
        return
    try:
        name = _save_strip(profile, frame, (x, y, x+width, y+height), "opening")
        print(f"  [GUARD] {side} at {point}: native header {name} {datetime.now(timezone.utc).isoformat()}")
    except OSError as exc:
        print(f"  [GUARD] Could not save opening diagnostic: {exc}")


def _opening_continues(side, location, point, confidence):
    # Re-read at most once on missing evidence, before any mouse-down.
    for attempt in (1, 2):
        if attempt == 2:
            time.sleep(.2)
        require_game_focus()
        _require_uncovered(point)
        _check_pointer(point)
        frame = _screen()
        if frame is not None:
            try:
                basis = _slot_evidence(frame, side, location, confidence)
            except FocusLost:
                _diagnose_opening(frame, side, point)
                raise
            if basis:
                if attempt > 1 or basis != "heading":
                    print(f"  [GUARD] {side} at {point}: steady, read {attempt}, {basis}.")
                return True
    _diagnose_opening(frame, side, point)
    raise FocusLost(f"{side}: centered slot unconfirmed after two reads at {point}.")


def _click_once(*, hold=None):
    # retry_action may retry a lookup, never an uncertain down/up or its delay.
    try:
        if hold is None:
            buttons.click()
        else:
            with buttons.held():
                human_like_delay(*hold)
    except Exception as exc:
        raise FocusLost(f"Click outcome uncertain ({type(exc).__name__}). Check the game before resuming.") from exc


def _find_and_click(config_key, action='click', search_region=None, confidence=0.8):
    """Internal function to find a template and perform a mouse action."""
    selector = config_key in ("currency_have_window", "currency_want_window")
    _new_view(selector=selector)
    print(f"[INFO] Searching for template '{config_key}'...")
    item_config = config['navigation'].get(config_key)
    if not item_config:
        raise ActionFailedException(f"Config key '{config_key}' not found in game_config.json")

    template_path = item_config.get('template')
    if selector:
        search_region = _slot_region(config_key)
    elif config_key == "pre_screenshot_hover_target":
        search_region = (1160, 200, 250, 72)
    location = pyautogui.locateOnScreen(template_path, region=search_region, confidence=confidence)

    if not location:
        print(f"  [ERROR] Could not find template '{config_key}'.")
        return None

    print(f"  [SUCCESS] Found '{config_key}' at {location}.")

    if not selector:
        require_game_focus()
    if action == 'click':
        click_zone = item_config.get('click_zone')
        if not isinstance(click_zone, list) or len(click_zone) != 4:
            raise ActionFailedException(f"Invalid click_zone for '{config_key}'.")

        zone_x, zone_y = location.left + click_zone[0], location.top + click_zone[1]
        zone_w, zone_h = click_zone[2], click_zone[3]
        target_x, target_y = gaussian_random_point_in_rect(zone_x, zone_y, zone_w, zone_h)

        print(f"  [ACTION] Clicking '{config_key}' at ({target_x}, {target_y})")
        if selector:
            _move_to_selector((target_x, target_y))
        else:
            require_game_focus()
            pyautogui.moveTo(target_x, target_y, duration=get_mouse_speed(), tween=focused_tween)
        human_like_delay(0.25, 0.35)

        # --- Preserving the special case for the NPC ---
        if config_key == "trader_npc":
            _check_pointer((target_x, target_y))
            require_game_focus()
            random_x_movement = random_int(1,10)
            random_x_movement_return = random_x_movement - random_int(0,3)
            random_y_movement = random_int(-3,3)
            random_y_movement_return = random_y_movement - random_int(-1,1)
            require_game_focus()
            pyautogui.moveRel(random_x_movement, random_y_movement, duration=get_mouse_speed(), tween=focused_tween)
            require_game_focus()
            pyautogui.moveRel(-random_x_movement_return, -random_y_movement_return, duration=get_mouse_speed(), tween=focused_tween)
            require_game_focus()
            final = (target_x + random_x_movement - random_x_movement_return,
                     target_y + random_y_movement - random_y_movement_return)
            _check_pointer(final)
            _require_uncovered(final)
            _click_once()
            print("  [INFO] Clicked trader NPC.")
        else:
            if selector:
                point = (target_x, target_y)
                _target_guard(point, lambda: _banner_matches(template_path, location, confidence),
                              steady=lambda: _opening_continues(config_key, location, point, confidence),
                              stage=f"open {config_key}")
            else:
                require_game_focus()
                _require_uncovered((target_x, target_y))
            _check_pointer((target_x, target_y))
            _click_once(hold=(0.027, 0.035))
        # -----------------------------------------------------------------

    elif action == 'hover':
        hover_zone = item_config.get('hover_zone', [0, 0, location.width, location.height])
        zone_x, zone_y = location.left + hover_zone[0], location.top + hover_zone[1]
        zone_w, zone_h = hover_zone[2], hover_zone[3]
        target_x, target_y = gaussian_random_point_in_rect(zone_x, zone_y, zone_w, zone_h)

        print(f"  [ACTION] Hovering '{config_key}' in zone at ({target_x}, {target_y})")
        require_game_focus()
        pyautogui.moveTo(target_x, target_y, duration=get_mouse_speed(), tween=focused_tween)
        _check_pointer((target_x, target_y))
        _require_uncovered((target_x, target_y))

    return location

def _match(template, frame, region, confidence=0.9):
    try:
        return pyautogui.locate(template, frame, region=tuple(region), confidence=confidence)
    except pyautogui.ImageNotFoundException:
        return None


def _exchange_layout(*, resuming=False):
    """Distinguish the two calibrated 2560x1440 layouts before sending keys."""
    _new_view(selector=True)
    if resuming:
        # A picker can hide both exchange anchors. Do not click through it
        # looking for the trader after an unconfirmed dismissal.
        frame = _screen()
        if frame is None:
            raise FocusLost("Cannot see the game before resuming.")
        if _all_state(frame) is not None or (_search_point(frame) and labels.picker_side(frame)):
            return "picker"
        return _layout_in(frame)
    return _layout_in(pyautogui.screenshot())


def _layout_in(frame):
    if frame.size != (2560, 1440):
        raise ActionFailedException(f"Unexpected primary screen size: {frame.size}")
    have = config["navigation"]["currency_have_window"]
    for side in (labels.HAVE, labels.WANT):
        if _match(config["navigation"][side]["template"], frame, _slot_region(side), 0.8):
            return "centered"
    x, y = have["with_inventory"]
    if _match(have["template"], frame, (x-12, y-12, 222, 64), 0.8):
        return "with_inventory"
    return None


def _center_exchange():
    layout = retry_action(_exchange_layout, delay=0.2)
    if layout == "with_inventory":
        print("[ACTION] Closing inventory to center the exchange.")
        require_game_focus()
        pyautogui.press("i")
        human_like_delay(0.25, 0.4)
        retry_action(_is_centered, delay=0.2)


def _is_centered():
    return _exchange_layout() == "centered"


class Picker(NamedTuple):
    """One opening only. Never carry a tab or a result across exchange slots."""
    frame: Image.Image
    search_point: tuple[int, int] | None
    all_selected: bool
    side: str | None = None


def _screen():
    try:
        frame = pyautogui.screenshot()
    except OSError as exc:
        print(f"  [WARN] Could not read the currency picker: {exc}")
        return None
    if frame.size != (2560, 1440):
        raise FocusLost("Picker resolution changed. Check the game window.")
    return frame


def _search_point(frame):
    search = config["navigation"]["search_box"]
    with Image.open(search["template"]) as template:
        icon = template.crop((template.width-37, 7, template.width-3, 36))
    clear = _match(icon, frame, search["clear_icon_region"])
    if clear:
        return int(clear.left)-150, int(clear.top)+clear.height//2
    return None


def _all_state(frame, *, inactive_only=False):
    """True, False or unreadable. Shaded parchment is not evidence of Owned."""
    tab = config["navigation"]["picker_all"]
    x, y, w, h = tab["highlight_region"]
    light = ImageStat.Stat(frame.crop((x, y, x+w, y+h)).convert("L")).median[0]
    if not (75 <= light <= 125 or (not inactive_only and 140 <= light <= 185)):
        return None
    if not _match(tab["template"], frame, tab["region"], 0.8):
        return None
    return light >= 140


def _picker_frame():
    """Independent observation on entry, after a tab switch or on recovery."""
    _new_view(selector=True)
    frame = _screen()
    if frame is None:
        return None
    point = _search_point(frame)
    active = _all_state(frame)
    seen = labels.picker_side(frame)
    # A visible result needs no search box. Still require a centered picker
    # anchor in addition to All, and an off-tab destination before switching.
    if active is None or (point is None and not (active and seen)):
        return None
    return Picker(frame, point, active, seen)


def _confirmed_all():
    picker = _picker_frame()
    return picker if picker and picker.all_selected else None


def _observed_side(picker):
    return picker.side or labels.picker_side(picker.frame)


def _reacquire_all(picker):
    """After interruption, independently prove the picker before looking for a row."""
    live = _confirmed_all()
    side = _observed_side(picker)
    if (not live or not side or _observed_side(live) != side
            or (live.search_point and picker.search_point and live.search_point != picker.search_point)):
        raise FocusLost("Cannot re-establish the picker after a focus change.")
    return live


def _lookup_frame(picker, *, search=False):
    try:
        require_game_focus()
    except FocusLost:
        if not game_is_focused():
            raise
        live = _reacquire_all(picker)
        require_game_focus()
        return live if not search or live.search_point else None
    return _continuation(picker, search=search)


def _same_picker(picker):
    # After an interruption the action history no longer supplies missing evidence.
    live = _picker_frame()
    side = _observed_side(picker)
    return bool(live and side and _observed_side(live) == side
                and live.all_selected == picker.all_selected
                and live.search_point == picker.search_point)


def _continuation(picker, *, search=False, tab=False):
    """Only verify the next target. Reject positive contradictions on the way."""
    frame = _screen()
    if frame is None:
        return None
    seen = labels.picker_side(frame)
    if seen and seen != _observed_side(picker):
        raise FocusLost("Exchange picker switched sides.")
    if not tab and _all_state(frame, inactive_only=True) is False:
        raise FocusLost("All is no longer selected.")
    if search:
        target = _search_point(frame)
        if not target:
            return None
        if picker.search_point and target != picker.search_point:
            raise FocusLost("Currency search field moved.")
        picker = picker._replace(search_point=target)
    if tab:
        control = config["navigation"]["picker_all"]
        if not _match(control["template"], frame, control["region"], 0.8):
            return None
    return picker._replace(frame=frame, side=_observed_side(picker))


def _picker_click(point, picker):
    _move_to_selector(point)
    search = point == picker.search_point

    def steady():
        for attempt in range(2):
            if attempt:
                time.sleep(.2)
            require_game_focus()
            _check_pointer(point)
            _require_uncovered(point)
            if _continuation(picker, search=search, tab=not search):
                return True
        return False

    _target_guard(point, lambda: _same_picker(picker),
                  steady=steady,
                  stage="search field" if search else "All tab")
    _check_pointer(point)
    _click_once()


def _open_all_currencies(side):
    """The verified slot click establishes the side. Each opening resets All."""
    interrupted = False

    def observe(require_all=False):
        nonlocal interrupted
        interrupted |= bool(focus_lost and focus_lost.is_set())
        picker = _picker_frame()
        if not picker:
            return None
        seen = _observed_side(picker)
        if seen and seen != side:
            # A later unreadable frame must not erase a contradiction.
            interrupted = True
            raise ActionFailedException("Wrong exchange side.")
        if require_all and not picker.all_selected:
            return None
        if not seen and (interrupted or (focus_lost and focus_lost.is_set())):
            raise FocusLost("Cannot establish the picker side after interruption.")
        return picker._replace(side=side)

    try:
        picker = retry_action(observe, delay=0.2)
    except ActionFailedException as exc:
        raise ActionFailedException("Cannot verify the requested exchange side, picker or All tab.") from exc
    if picker.all_selected:
        return picker
    print("[ACTION] Selecting All currencies.")
    x, y, w, h = config["navigation"]["picker_all"]["highlight_region"]
    _picker_click((x + w//2, y + h//2), picker)
    # Move off the tab so the hover itself cannot confirm a failed switch.
    _move_to_selector(picker.search_point)
    human_like_delay(0.125, 0.25)
    try:
        return retry_action(observe, require_all=True, delay=0.2)
    except ActionFailedException as exc:
        raise ActionFailedException("Could not confirm All currencies. Search stopped.") from exc


class _ResultChanged(FocusLost):
    """A result changed before mouse-down. Only a fresh lookup can recover it."""

    def __init__(self, name, point, search_point):
        super().__init__(f"{name} moved or was obscured before the click.")
        self.point = point
        self.search_point = search_point


def _result_geometry(location, text_x):
    # Native template edges sit at different offsets inside the icon.
    # Anchor the click to the lettering, and reject an off-grid match.
    if text_x is None:  # A label match already returns a calibrated center.
        x, y = location
        column = round(x * 3 / 4) - labels.WIDTH // 2
        return column * 4 // 3, y, 22
    _, y, _, h = location
    column = min((c * 4 // 3 for c in labels.COLUMNS), key=lambda c: abs(c - text_x))
    # First visible strokes typically sit 2-4 px inside the name lane.
    if not -1 <= text_x - column <= 8:
        raise FocusLost("Currency found outside the calibrated result columns.")
    return column, y + h // 2, h // 2 - (1 if h > 65 else 5)


def _find_and_click_currency(currency_name, picker=None, *, side=None, filtered=False):
    """Internal function to find and click a specific currency template."""
    print(f"[INFO] Searching for currency template '{currency_name}'...")
    template_path = config['currency_name_templates'].get(currency_name)
    if not template_path:
        raise ActionFailedException(f"No template for currency '{currency_name}' in config.")

    search_region = config['navigation']['currency_search_results_region']
    picker = picker or _confirmed_all()
    if (not picker or not picker.all_selected or side not in labels.SLOTS
            or _observed_side(picker) != side):
        return False
    target = labels.reference(currency_name, template_path) if labels.is_label(template_path) else None
    text_x = None
    if target is not None:
        location = labels._row(picker.frame, target, None)
    else:
        location = _match(template_path, picker.frame, search_region)
        if not location and filtered:
            location = books.locate_native_name(picker.frame, currency_name, template_path, search_region)
            if location:
                print("  [INFO] Matched the complete filtered name on the original frame.")
        if location:
            text_x = books.native_row(picker.frame, location, currency_name, template_path)
            if text_x is None:
                return False

    if location:
        print(f"  [SUCCESS] Found currency '{currency_name}' at {location}.")

        column, y, half_height = _result_geometry(location, text_x)
        # The icon spans ~53 client pixels before the text. Keep even the
        # cursor graphic off the name and stay clear of the row dividers.
        point = gaussian_random_point_in_rect(column - 47, y - 11, 5, 22)

        def same_result(*, interrupted=False):
            if interrupted:
                live = _reacquire_all(picker)
                if target is not None:
                    matched = labels._row(live.frame, target, location) is not None
                else:
                    matched = books.native_row(live.frame, location, currency_name, template_path) == text_x
            else:
                for attempt in range(2):
                    if attempt:
                        time.sleep(0.2)
                    live = _continuation(picker)
                    if live and labels.stationary(picker.frame, live.frame, column, y, half_height):
                        return True
                    # Only move off a changed result in a recognizable picker.
                    if live and picker.search_point and _search_point(live.frame) == picker.search_point:
                        raise _ResultChanged(currency_name, point, picker.search_point)
                raise FocusLost("Lost the result and the currency picker.")
            if not matched:
                raise FocusLost(f"Cannot confirm {currency_name} after a focus change.")
            return True

        _move_to_selector(point)
        _check_pointer(point)
        _target_guard(point, lambda: same_result(interrupted=True), steady=same_result,
                      stage=f"result {side} {currency_name}")
        _check_pointer(point)
        _click_once(hold=(0.05, 0.12))
        human_like_delay(0.086, 0.122)
        return True

    print(f"  [INFO] '{currency_name}' not visible in the picker.")
    return False


def _diagnose_result(picker, side, currency_name):
    """Keep the native grid from the last filtered miss, never a second view."""
    try:
        profile = get_settings().profile
        if (not isinstance(profile, Path) or not game_is_focused()
                or (focus_lost and focus_lost.is_set())
                or labels.picker_side(picker.frame) != side or _all_state(picker.frame) is not True):
            return
        x, y, w, h = config["navigation"]["currency_search_results_region"]
        if not all(_owns_target((u, v)) for u in (x, x+w//2, x+w-1) for v in (y, y+h//2, y+h-1)):
            return
        file = _save_strip(profile, picker.frame, (x, y, x+w, y+h), "picker")
        print(f"  [GUARD] Unresolved {side} / {currency_name}: {file} {datetime.now(timezone.utc).isoformat()}")
    except Exception as exc:
        print(f"  [GUARD] Skipped picker diagnostic: {exc}")


class MissingResult(ActionFailedException):
    """All filtered lookups missed. No result click or reflow occurred."""

    def __init__(self, name, side, picker):
        super().__init__(f"Cannot find {name} in the requested All picker.")
        self.side = side
        self.point = picker.search_point


def dismiss_missing_result(miss):
    """Discovery only. Never send Escape into an unverified window or replay it."""
    require_game_focus()
    frame = _screen()
    if (frame is None or not miss.point or labels.picker_side(frame) != miss.side
            or _search_point(frame) not in (None, miss.point)
            or _all_state(frame) is not True or not _owns_target(miss.point)
            or not _owns_target((1280, 720))):
        raise FocusLost("Cannot confirm the filtered picker. No dismissal sent.")
    _check_pointer(miss.point)
    require_game_focus()
    pyautogui.press("esc")
    human_like_delay(0.125, 0.25)  # same handoff as a normal selection
    require_game_focus()
    frame = _screen()
    _check_pointer(miss.point)
    require_game_focus()
    return (frame is not None and not labels.picker_side(frame)
            and _all_state(frame) is None and _layout_in(frame) == "centered")


def _select_result(currency_name, side, picker=None, *, filtered=False):
    """Retry only unclicked results. Never type twice or replay a mouse-down."""
    changed = False
    interrupted = False
    misses = 0
    established = picker if filtered else None
    for attempt in range(3):
        if attempt:
            time.sleep(0.5)  # existing search retry interval, only on a miss
        try:
            # Allow intermediate search results to settle without retyping
            # or requiring the heading to reappear between frames.
            if established:
                interrupted |= bool(focus_lost and focus_lost.is_set())
                picker = _lookup_frame(established)
                if picker is None:
                    continue
                established = picker
            if filtered:
                found = _find_and_click_currency(currency_name, picker, side=side, filtered=True)
            else:
                found = _find_and_click_currency(currency_name, picker, side=side)
        except _ResultChanged as exc:
            if attempt == 2:
                raise
            require_game_focus()
            _check_pointer(exc.point)
            _require_uncovered(exc.point)
            _require_uncovered(exc.search_point)
            print(f"  [WARN] {exc} Clearing hover and checking the results again.")
            _move_to_selector(exc.search_point)
            _check_pointer(exc.search_point)
            # Reflow invalidates the row, not the verified side and filter.
            # Re-locate the name from scratch on the next observation.
            established = picker
            changed = True
        else:
            if found or (picker is not None and not filtered and not changed):
                return found
            misses += 1
            if attempt == 2 and filtered and not changed:
                _diagnose_result(picker, side, currency_name)
                if (misses == 3 and not interrupted and picker.all_selected
                        and _observed_side(picker) == side):
                    raise MissingResult(currency_name, side, picker)
        picker = None
    error = FocusLost if changed else ActionFailedException
    raise error(f"Cannot find {currency_name} in the requested All picker.")


# --- PUBLIC API FUNCTIONS (Called from the main script) ---

def open_trade_window():
    """Finds the NPC, clicks, and navigates the dialogue to open the trade window."""
    print("\n--- Opening Trade Window ---")
    retry_action(_find_and_click, config_key="trader_npc", action='click')
    human_like_delay(1.75, 2.75)
    retry_action(_find_and_click, config_key="dialogue_option", action='click')
    human_like_delay(0.75, 1.75)
    _center_exchange()
    print("[SUCCESS] Trade window is open.")


def select_currency(currency_name, window_config_key):
    """Click one verified picker result. Only the book frame establishes the pair."""
    print(f"\n--- Selecting '{currency_name}' in '{window_config_key}' ---")
    path = config["currency_name_templates"].get(currency_name)
    if not path:
        raise ActionFailedException(f"No selector for '{currency_name}'.")
    if labels.is_label(path):
        try:
            labels.reference(currency_name, path)
        except ValueError as exc:
            raise ActionFailedException(str(exc)) from exc
    retry_action(_find_and_click, config_key=window_config_key, action='click')
    human_like_delay(0.375, 0.625)
    picker = _open_all_currencies(window_config_key)
    if not _select_result(currency_name, window_config_key, picker):
        # Only a miss makes the search control necessary.
        if not picker.search_point:
            def search_ready():
                return _lookup_frame(picker, search=True)
            picker = retry_action(search_ready, delay=0.2)
        _picker_click(picker.search_point, picker)
        human_like_delay(0.125, 0.25)
        print(f"[ACTION] Typing: '{currency_name}'")
        try:
            require_game_focus()
        except FocusLost:
            # No characters have been sent yet. Reacquire a verified search
            # box once. A focus change mid-word still stops immediately.
            _new_view()
            if not _same_picker(picker):
                raise
            require_game_focus()
            _picker_click(picker.search_point, picker)
            human_like_delay(0.125, 0.25)
            require_game_focus()
        if get_settings().profile:
            interval = secs_between_keys()
            for character in currency_name:
                require_game_focus()
                pyautogui.typewrite(character, interval=interval, _pause=False)
        else:
            pyautogui.typewrite(currency_name, interval=secs_between_keys())
        human_like_delay(0.125, 0.25)
        _select_result(currency_name, window_config_key, picker, filtered=True)
    human_like_delay(0.125, 0.25)
    # The picker can close under the pointer and shade the returned names.
    # The next action locates its own target (Want or Market Ratio). Do not
    # re-click or require readable slots until the normal hover has moved away.
    print(f"[ACTION] Clicked '{currency_name}' in {window_config_key}.")


def _diagnose_book(lot, frame, captured, reason):
    """Keep only the last rejected exchange strip. Never take a second screenshot."""
    try:
        profile = get_settings().profile
        if not isinstance(profile, Path) or not game_is_focused() or (focus_lost and focus_lost.is_set()):
            return
        if not all(_owns_target((x, y)) for y in (218, 320, 355) for x in (848, 960, 1280, 1600, 1733)):
            return
        point = tuple(pyautogui.position())
        name = _save_strip(profile, frame, (848, 218, 1734, 356), "book")
        print(f"  [GUARD] {lot} {captured.isoformat()} at {point}: {reason} ({name})")
    except Exception as exc:
        print(f"  [GUARD] Skipped book diagnostic: {exc}")


def _read_book(have, want, *, rejected=None):
    """One read on the normal path. Never use an anchor from another frame."""
    references = config["currency_name_templates"]
    blank = None
    for attempt in range(1, 4):
        if attempt > 1:
            time.sleep(0.5)  # original anchor retry delay
        require_game_focus()
        captured = datetime.now(timezone.utc)
        try:
            frame = pyautogui.screenshot()
        except OSError as exc:
            require_game_focus()
            blank = None
            print(f"  [WARN] {have} / {want} screen read {attempt}/3: {exc}")
            continue
        require_game_focus()
        try:
            centered = _layout_in(frame) == "centered"
            if not centered:
                raise books.Unverified("Exchange missing or displaced")
            image, depth = books.verified(frame, have, want, references)
        except books.Unverified as exc:
            blank = None
            print(f"  [WARN] {have} / {want} frame {attempt}/3: {exc}")
            if attempt == 2:
                _retry_tooltip(frame, have, want, references)
            elif attempt == 3 and centered and rejected is not None:
                # Defer diagnostic I/O until Alt has been released.
                rejected.append((frame, captured, str(exc)))
            continue
        if (depth and min(depth)) or depth == blank:
            print(f"  [CAPTURE] Verified {have} / {want} on frame {attempt}, levels {depth}")
            return image, captured, depth
        # An empty side can also be a rendering transition. Confirm before archiving.
        blank = depth
    raise BookUnverified(f"No verified book for {have} / {want}. Resume at this market.")


def _retry_tooltip(frame, have, want, references):
    """Only re-arm the existing hover on a positively identified exchange."""
    if _layout_in(frame) != "centered":
        return
    try:
        books.verify_pair(frame, have, want, references)
    except books.Unverified:
        return
    require_game_focus()
    hover = config["navigation"]["pre_screenshot_hover_target"]["template"]
    target = _match(hover, frame, (1160, 200, 250, 72), .8)
    require_game_focus()
    pyautogui.keyUp("alt")
    if target:
        require_game_focus()
        pyautogui.moveTo(*pyautogui.center(target), duration=get_mouse_speed(), tween=focused_tween)
    require_game_focus()
    pyautogui.keyDown("alt")
    human_like_delay(0.095, 0.13)


def capture_market_data(scan_id, screenshot_index, currency_want, currency_have, *,
                        capture_id=None, service=None):
    """Only publish the image whose selected markets and two depth panels passed."""
    print("\n--- Capturing Market Data ---")
    alt_down = False
    rejected = []
    try:
        # A ratio anchor permits navigation only. _read_book verifies both
        # requested names and depth on the exact frame to be published.
        retry_action(_find_and_click, config_key="pre_screenshot_hover_target", action='hover')
        require_game_focus()
        random_x_movement = random_int(1,10)
        random_x_movement_return = random_x_movement - random_int(0,3)
        random_y_movement = random_int(-3,3)
        random_y_movement_return = random_y_movement - random_int(-1,1)
        require_game_focus()
        pyautogui.moveRel(random_x_movement, random_y_movement, duration=get_mouse_speed(), tween=focused_tween)
        require_game_focus()
        pyautogui.moveRel(-random_x_movement_return, -random_y_movement_return, duration=get_mouse_speed(), tween=focused_tween)
        
        require_game_focus()
        pyautogui.keyDown('alt')
        alt_down = True
        print("  [INFO] ALT key down.")
        human_like_delay(0.095, 0.13)
        pyautogui.keyUp('alt')
        alt_down = False
        require_game_focus()
        pyautogui.keyDown('alt')
        alt_down = True
        human_like_delay(0.095, 0.13)

        file_basename = f"scan_{scan_id:06d}_{screenshot_index:03d}"
        scan_protocol.mark("book_read", file_basename)
        image, captured, depth = _read_book(currency_have, currency_want, rejected=rejected)
        require_game_focus()
        # The current OCR / execution contract needs both sides. Keep real no-depth
        # evidence out of model fallback and the executable CSV, and finish the scan.
        two_sided = bool(depth and min(depth))
        destination = "pending" if two_sided else "failed"
        screenshots_dir = str(get_settings().active_share / destination)
        os.makedirs(screenshots_dir, exist_ok=True)
        screenshot_path = os.path.join(screenshots_dir, f'{file_basename}.png')
        metadata = {
            "scan_id": scan_id,
            "lot_id": file_basename,
            "timestamp_utc": captured.strftime("%Y-%m-%d %H:%M:%S"),
            "currency_want": currency_want,
            "currency_have": currency_have,
            "status": "unprocessed" if two_sided else "no_depth",
            "visible_levels": list(depth),
        }
        if not depth:
            metadata["panel"] = "competing_only"
        if capture_id and service:
            metadata.update(capture_id=capture_id, service=service)
        if get_settings().profile:
            from ascan import league_clock
            with (get_settings().profile / "league.json").open(encoding="utf-8") as src:
                league = json.load(src)
            metadata.update(session=get_settings().session, league=league["league"], **league_clock(league, captured))
        require_game_focus()
        metadata_path = os.path.join(screenshots_dir, f'{file_basename}.json')
        with open(metadata_path, 'x') as f:
            json.dump(metadata, f, indent=4)
        print(f"  [SUCCESS] Metadata saved for Lot ID: {file_basename}")
        # Publish only a closed PNG. Leave a partial file for diagnosis on interruption.
        with open(screenshot_path + ".part", "xb") as frame:
            image.save(frame, format="PNG")
        os.rename(screenshot_path + ".part", screenshot_path)
        scan_protocol.mark("image_published" if two_sided else "empty_archived", file_basename)
        print(f"  [SUCCESS] Screenshot saved to {screenshot_path}")
        if not two_sided:
            print("  [INCOMPLETE] No two-sided depth. This market is excluded and its capture preserved.")

        human_like_delay(0.6, 1.05)
    finally:
        if alt_down:
            pyautogui.keyUp('alt')
            print("  [INFO] ALT key up.")
        if rejected:
            _diagnose_book(file_basename, *rejected[0])


def _handoff_layout():
    # Unlike resuming after explicit consent, never clear a prior focus interruption here.
    require_game_focus()
    frame = _screen()
    try:
        if (frame is None or _all_state(frame) is not None or _search_point(frame)
                or labels.picker_side(frame)):
            raise FocusLost("Unclear exchange or open picker.")
        layout = _layout_in(frame)
    except (ActionFailedException, OSError) as exc:
        raise FocusLost("Cannot confirm the exchange layout.") from exc
    require_game_focus()
    return layout


def verify_closed_exchange():
    if _handoff_layout() is not None:
        raise FocusLost("Close the exchange before the focused check.")
    # The regular opening sequence must still locate the actual NPC before any input.


def close_for_handoff():
    if _handoff_layout() != "centered" or not _owns_target((1280, 720)):
        raise FocusLost("Cannot confirm the centered exchange.")
    close_trade_window()


def close_trade_window():
    """Presses the Escape key to close the main trade window."""
    print("\n--- Closing Trade Window ---")
    require_game_focus()
    pyautogui.press('esc')
    human_like_delay(1.0, 1.5) # Wait for the window to close
    print("[SUCCESS] Trade window closed. Returning to main game world.")
