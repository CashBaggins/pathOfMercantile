"""Native fixed-size Tk regression. Only disposable windows on an isolated desktop."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows desktop")
class DockLayout(unittest.TestCase):
    def test_wallet_follows_actual_size_and_respects_manual_move(self):
        from unittest.mock import patch
        import gui

        coords = {1: (0, 0, 816, 461), 2: (0, 454, 816, 823)}
        dock = gui.DeskStack([(1, 0, 0, 816, 461), (2, 0, 454, 816, 369)], 1047, 233)

        def position(hwnd, _, x, y, width, height, flags):
            if hwnd == 1:
                height = min(height, 490)  # Native constraint, no error returned.
            coords[hwnd] = (x, y, x+width, y+height)

        with (patch.object(gui.win32gui, "GetWindowRect", side_effect=coords.get),
              patch.object(gui.win32gui, "SetWindowPos", side_effect=position) as move):
            dock.fit(440)
            self.assertEqual(coords[2][1], 483)  # Visible bottom excludes seven pixels.
            dock.fit(366)
            self.assertEqual(coords[2][1], 454)
            coords[1] = (11, 8, 827, 469)
            move.reset_mock()
            dock.fit(440)
            move.assert_not_called()

    def test_fixed_tk_desk_expands_and_returns(self):
        result = subprocess.run(
            [sys.executable, "-B", __file__], cwd=Path(__file__).parent, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, text=True,
            env=dict(os.environ, POM_SESSION="desk-test"),
        )
        if result.returncode == 77:
            self.skipTest("Private desktop unavailable")
        self.assertEqual(result.returncode, 0, result.stderr)


def exercise():
    import ctypes
    from uuid import uuid4
    import win32api
    import win32con as c
    import win32gui
    import win32service

    # Give this child thread its own desktop before importing Tk. No switch access.
    name = "DeskLayout" + uuid4().hex
    access = c.DESKTOP_READOBJECTS | c.DESKTOP_WRITEOBJECTS | c.DESKTOP_CREATEWINDOW | c.DESKTOP_CREATEMENU
    try:
        desktop = win32service.CreateDesktop(name, 0, access, None)
        desktop.SetThreadDesktop()
    except win32service.error:
        sys.exit(77)
    current = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    if win32service.GetUserObjectInformation(current, 2) != name:
        raise RuntimeError("Desktop isolation failed")
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))

    import tkinter as tk
    import gui
    from test_desk_progress import Steps
    from test_desk_routes import projection

    case = Steps()
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda _, exc, tb: errors.append(exc)
    try:
        case.setUp()
        key = case.d.attempt_key
        case.d.plans.key = key
        case.d.plans.rows[key] = (case.quote, projection(case.quote, key, "selected"))
        case.d.marked = (key, case.quote)
        case.d.mark_index = 0
        case.d.mark_history = [case.d.marked]
        # Exercise real rendering and Configure callbacks without constructing a
        # scanner, starting workers, registering hotkeys or reading the live desk.
        window, wallet = tk.Toplevel(root), tk.Toplevel(root)
        window.geometry("800x422")
        window.resizable(False, False)
        wallet.geometry("800x330")
        wallet.resizable(False, True)
        bar = tk.Frame(window, height=56)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        window.canvas = tk.Canvas(window, highlightthickness=0)
        window.canvas.pack(fill="both", expand=True)
        window.desk = case.d
        window.editor = window.scan_process = window.display_trace = window.dock = None
        window.update_display = lambda: gui.ArbitrageOverlay.update_display(window)
        window.canvas.bind("<Configure>", lambda event: window.update_display())
        root.update_idletasks()
        window.dock = gui.stack_windows(window, wallet, (0, 0, 1920, 1040))
        desk_id, wallet_id = (win32gui.GetAncestor(w.winfo_id(), c.GA_ROOT) for w in (window, wallet))

        def visible(hwnd):
            return gui.visible_frame(hwnd, win32gui.GetWindowRect(hwnd))

        for view in ("journal", "main", "journal", "route", "prices", "marks", "journal"):
            height = 366 if view == "journal" else 440
            case.d.view = view
            window.update_display()
            root.update()  # Drain native Configure and Tk geometry events before measuring.
            if errors:
                raise errors[0]
            case.assertEqual(win32gui.GetClientRect(desk_id)[2:], (800, height+56))
            case.assertEqual((window.canvas.winfo_width(), window.canvas.winfo_height()), (800, height))
            case.assertEqual((window.alert_photo.width(), window.alert_photo.height()), (800, height))
            case.assertEqual(visible(desk_id)[3], visible(wallet_id)[1])
    finally:
        root.destroy()
        case.doCleanups()


if __name__ == "__main__":
    exercise()
