import scan_protocol as protocol
import scan_planner
import scan_pause
import early_check
import sys
import os
import json
import time
import game_gui_navigator as nav
from game_helper_functions import ActionFailedException
import pyautogui
from ascan_settings import get_settings
from game_gui_navigator import (human_like_delay)

# --- Config and State Management ---
SETTINGS = get_settings()
SHARED = SETTINGS.active_share
STATE_FILE = os.path.join(SHARED, "run_state.json")
CONFIG_FILE = os.path.join(SHARED, "trade_config.json")

def load_or_initialize_scan_id():
    """Reads the last scan_id from the state file, or creates it if it doesn't exist."""
    try:
        with open(STATE_FILE, 'r') as f:
            state_data = json.load(f)
            return state_data.get('last_scan_id', -1)
    except FileNotFoundError:
        print(f"[INFO] '{STATE_FILE}' not found. Initializing with scan_id -1.")
        return -1

def capture_cycle(current_scan_id, trade_sessions, checkpoint=None):
    resumable = checkpoint is not None
    checkpoint = [] if checkpoint is None else checkpoint
    discovery = isinstance(checkpoint, scan_pause.DiscoveryProgress)

    def stop_here():
        # Never cancel mid-click, while typing or while publishing a lot.
        scan_pause.check_cancel()
        if discovery and checkpoint.handoff and checkpoint.handoff.boundary(checkpoint):
            checkpoint.handoff.close_exchange(nav)
            return True
        return False

    def select(name, side):
        try:
            nav.select_currency(name, side)
            return True
        except ActionFailedException as exc:
            if discovery and isinstance(exc, nav.MissingResult):
                centered = nav.dismiss_missing_result(exc)
                checkpoint.exclude(name)
                if not centered:
                    raise nav.FocusLost(
                        "Picker dismissal unconfirmed. Close the exchange before resuming."
                    ) from exc
                return False
            if resumable:
                raise nav.FocusLost(f"Selection stopped at {name}: {exc}") from exc
            sys.exit(f"Could not select {name}. Capture stopped: {exc}")

    # --- Phase 1: Open Trade Window (Once per cycle) ---
    try:
        print("\n[PHASE 1/2] Performing initial setup...")
        nav.open_trade_window()
        print("\n[SUCCESS] Trade window is open for this cycle.")
    except ActionFailedException as e:
        if resumable:
            raise nav.FocusLost(f"Exchange did not open or center: {e}") from e
        sys.exit(f"Exchange setup failed. Stopping without further input: {e}")

    # --- Phase 2: Loop Through Trade Sessions ---
    print("\n[PHASE 2/2] Starting data collection sessions...")
    for session in trade_sessions:
        base_currency = session["base_currency"]
        target_currencies = session["target_currencies"]

        print(f"\n--- Starting Trade Session: Base Currency = {base_currency} ---")

        # Select Have once, at the first remaining market in the group.
        have_selected = False
        for target_currency in target_currencies:
            scan_pause.check_cancel()
            if discovery and checkpoint.skip():
                if stop_here():
                    return
                continue
            if not have_selected:
                if not select(base_currency, "currency_have_window"):
                    checkpoint.skip()
                    if stop_here():
                        return
                    continue
                have_selected = True
                scan_pause.check_cancel()
            print(f"\n--- Processing Pair: {target_currency} vs. {base_currency} ---")
            try:
                if not select(target_currency, "currency_want_window"):
                    checkpoint.skip()
                    if stop_here():
                        return
                    continue
                nav.human_like_delay(0.35, 0.50)
                nav.capture_market_data(
                    scan_id=current_scan_id,
                    screenshot_index=len(checkpoint),
                    currency_want=target_currency,
                    currency_have=base_currency,
                    **(checkpoint.identity if discovery else {}),
                )
                checkpoint.append((base_currency, target_currency))
                print(f"[SUCCESS] Successfully captured data for {target_currency}.")
            except ActionFailedException as e:
                if resumable:
                    raise nav.BookUnverified(f"Cannot locate book for {target_currency} vs {base_currency}: {e}") from e
                sys.exit(f"Capture stopped at '{target_currency}' vs '{base_currency}': {e}")

            if stop_here():
                return

    # --- Close the trade window at the very end of the cycle ---
    print("\n--- All sessions for this cycle are complete. Closing trade window. ---")
    protocol.mark("closing_exchange")
    nav.close_trade_window()
    protocol.mark("close_sequence_ended")

def run_plan(profile, shared, session, scan, config, league, request, device, cycle):
    """One manual discovery may carry exactly one explicit request for a fresh check."""
    handoff = None
    try:
        with protocol.capture(shared, scan, session, config, league, local=profile / "live") as state:
            if scan_planner.discovery(request):
                handoff = early_check.Handoff(profile, state)
            scan_pause.run(profile, shared, session, scan, config, request, cycle, device, handoff=handoff)
        if handoff and handoff.info:
            focused, selected = handoff.focused(shared, request)
            scan_pause.check_cancel()
            with protocol.capture(shared, scan+1, session, focused, league, local=profile / "live",
                                  expected=state) as check:
                handoff.event("focused", scan_id=scan+1, capture_id=check["capture_id"])
                scan_pause.run(profile, shared, session, scan+1, focused, selected, cycle, device,
                               incoming=handoff)
            handoff.event("awaiting_result", scan_id=scan+1)
    except BaseException as exc:
        if handoff and handoff.info:
            cancelled = isinstance(exc, SystemExit) and exc.code == protocol.EXIT_CANCELLED
            handoff.event("cancelled" if cancelled else "interrupted" if isinstance(exc, SystemExit)
                          else "unavailable", reason=type(exc).__name__)
        raise
    finally:
        if handoff:
            handoff.close()


if __name__ == '__main__':
    if SETTINGS.profile:
        from ascan import check_live
        from session import scan_stopping, wait_or_stop
        if cancel_name := os.environ.get("POM_SCAN_CANCEL"):
            import win32event
            from session import SYNCHRONIZE
            scan_pause.cancel_handle = win32event.OpenEvent(SYNCHRONIZE, False, cancel_name)
            scan_pause.check_cancel()
        if scan_stopping():
            sys.exit("Scan cancelled before startup.")
        try:
            check_live(SETTINGS.profile, SHARED)
            league = protocol.read(SETTINGS.profile / "league.json")["league"]
            protocol.ready(SHARED, league)
        except (protocol.Offline, protocol.Pending) as exc:
            print(f"Preflight failed: {exc}")
            sys.exit(exc.exit_code)
        except (OSError, ValueError) as exc:
            print(f"Preflight failed: {exc}")
            sys.exit(protocol.EXIT_PREFLIGHT)
    # --- Load all configuration from the JSON file ---
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
        if SETTINGS.profile:
            # Only the displayed, explicitly triggered plan may drive this child.
            if not scan_planner.planned(SETTINGS.session) or not os.environ.get("POM_SCAN_REQUEST"):
                raise ValueError("Choose a search in Arbitrage Alert and trigger it manually.")
            request = json.loads(os.environ["POM_SCAN_REQUEST"])
            if not isinstance(request, dict) or request.get("policy") != scan_planner.POLICY:
                raise ValueError("Invalid desktop request. Reopen the search in Arbitrage Alert.")
            config = scan_planner.effective(request, config)
        TRADE_SESSIONS = config['trade_sessions']
        CYCLE_WAIT_SECONDS = config['cycle_wait_seconds']
        NUMBER_OF_CYCLES = config['number_of_cycles']
    except FileNotFoundError:
        print(f"[FATAL] The configuration file '{CONFIG_FILE}' was not found. Aborting.")
        sys.exit(1)
    except KeyError as e:
        print(f"[FATAL] The configuration file is missing a required key: {e}. Aborting.")
        sys.exit(1)
    except (ValueError, TypeError, IndexError) as error:
        print(f"Invalid scan plan: {error}")
        sys.exit(protocol.EXIT_PREFLIGHT)

    if SETTINGS.profile:
        print("Focus Path of Exile 2 within 15 seconds. Waiting for the game...")
        deadline = time.monotonic() + 15
        while not nav.game_is_focused():
            scan_pause.check_cancel()
            if time.monotonic() > deadline:
                sys.exit("Scan cancelled. Path of Exile 2 is not in front.")
            time.sleep(0.2)
        time.sleep(1)
        nav.require_game_focus()
    else:
        pyautogui.hotkey('alt', 'tab')
        human_like_delay(0.5, 0.7)

    # --- Main Loop ---
    for cycle_num in range(NUMBER_OF_CYCLES):
        nav.require_game_focus()
        scan_pause.check_cancel()
        last_id = load_or_initialize_scan_id()
        current_scan_id = last_id + 1
        print(f"\n{'='*60}\n--- STARTING CYCLE {cycle_num + 1}/{NUMBER_OF_CYCLES} | SCAN ID: {current_scan_id} ---\n{'='*60}")
        if SETTINGS.profile:
            try:
                config = scan_planner.bind(SETTINGS.profile, SHARED, SETTINGS.session,
                                           current_scan_id, request)
                run_plan(SETTINGS.profile, SHARED, SETTINGS.session, current_scan_id, config,
                         league, request, nav, capture_cycle)
            except (protocol.Offline, protocol.Pending) as exc:
                print(f"Scan stopped: {exc}")
                sys.exit(exc.exit_code)
            except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
                print(f"Scan stopped: {exc}")
                sys.exit(protocol.EXIT_PREFLIGHT)
        else:
            protocol.write(SHARED / "run_state.json", {"last_scan_id": current_scan_id})
            capture_cycle(current_scan_id, TRADE_SESSIONS)

        # --- Wait at the end of a full cycle ---
        if cycle_num < NUMBER_OF_CYCLES - 1:
            print(f"\n--- CYCLE {cycle_num + 1} COMPLETE ---")
            print(f"--- WAITING for {CYCLE_WAIT_SECONDS} seconds before next cycle ---")
            if SETTINGS.profile:
                if wait_or_stop(CYCLE_WAIT_SECONDS):
                    sys.exit("Scan cancelled between cycles.")
            else:
                time.sleep(CYCLE_WAIT_SECONDS)

    print(f"\n{'='*60}\n--- ALL {NUMBER_OF_CYCLES} CYCLES COMPLETE. SCRIPT FINISHED. ---\n{'='*60}")
