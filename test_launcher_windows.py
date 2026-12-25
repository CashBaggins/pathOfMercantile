"""Exercise real Tk and the native message pump on an invisible, disposable desktop."""
import ctypes
from functools import partial
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4


@unittest.skipUnless(sys.platform == "win32", "Windows desktop isolation")
class HiddenDesktop(unittest.TestCase):
    def test_duplicate_restore_and_explorer_recovery(self):
        import win32event
        import win32process

        name = "NavTest" + uuid4().hex
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.CreateDesktopW.restype = ctypes.c_void_p
        handle = user.CreateDesktopW(name, None, None, 0, 0x1ff, None)
        if not handle:
            self.skipTest("Isolated desktop unavailable")
        self.addCleanup(user.CloseDesktop, ctypes.c_void_p(handle))
        info = win32process.STARTUPINFO()
        info.lpDesktop = name  # Never switch the user's desktop.
        with tempfile.TemporaryDirectory() as folder:
            command = subprocess.list2cmdline([sys.executable, "-B", __file__, name, folder])
            proc, thread, _, _ = win32process.CreateProcess(
                None, command, None, None, False, subprocess.CREATE_NO_WINDOW, None, None, info)
            thread.Close()
            self.addCleanup(proc.Close)
            self.assertEqual(win32event.WaitForSingleObject(proc, 20000), 0)
            result = Path(folder) / "result"
            details = result.read_text() if result.exists() else "No result"
            self.assertTrue(details == "ok", details)
            self.assertEqual(win32process.GetExitCodeProcess(proc), 0)


def exercise(name, folder):
    import traceback
    import win32api
    import win32gui
    import win32service
    desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    assert win32service.GetUserObjectInformation(desktop, 2) == name
    import tkinter as tk
    import session
    from launcher import health, lifecycle, links, ui, windows
    from threading import Event

    session.STOP, session.GOLD, session.ASCAN, ui.DISPLAY = [
        "Local\\" + name + str(i) for i in range(4)]
    ui.PROFILE = links.CONFIG = folder
    links.guide_root = lambda: None
    health.archive = lambda: health.Signal("Offline")
    disconnected = Event()
    health.laptop = lambda *_: (disconnected.wait(5), health.Signal("Offline"))[1]
    lifecycle.launch = Mock(side_effect=AssertionError("No real sessions"))
    notify = Mock()
    lock = windows.acquire(name)
    root = tk.Tk()
    app = ui.App(root, partial(windows.Tray, name=name, notify=notify))
    result = folder / "result"

    def failed(*args):
        result.write_text("".join(traceback.format_exception(*args)))
        root.quit()

    root.report_callback_exception = failed

    def start():
        assert app.state.phase == "Idle" and len(app.rows) == 24
        assert "ocr" in app.jobs
        for item in ("Session status", "Display layout", "Gameplay display", "Settings",
                     "Scan settings", "Guides", "Run order", "Session history"):
            app.rows[item].invoke()
            root.update_idletasks()
            assert app.dialog.title() == item
            body = app.dialog.winfo_children()[0]
            assert body.winfo_reqheight() <= body.winfo_height(), item
            app.dismiss()
        app.change("pilot", True)
        assert lifecycle.load(app.settings_path)["pilot"] is True
        with (patch.object(lifecycle, "inspect", return_value=lifecycle.State("Playing", "test", "Off", True)),
              patch.dict("os.environ", POM_CAPTURE_EVIDENCE="1", POM_INVENTORY_PROBE="1")):
            app.refresh()
            assert "This session    Off" in app.timing_label.cget("text")
            assert "Next start    Eligible" in app.timing_label.cget("text")
            app.change("pilot", None)
            assert lifecycle.load(app.settings_path)["pilot"] is None
        app.dismiss()
        app.hide()
        disconnected.set()
        assert root.state() == "withdrawn"
        # Duplicate short-lived process on the same private desktop.
        import win32process
        import win32event
        info = win32process.STARTUPINFO()
        info.lpDesktop = name
        command = subprocess.list2cmdline([sys.executable, "-B", "-c",
            f"from launcher.windows import acquire; assert acquire({name!r}) is None"])
        child, thread, _, _ = win32process.CreateProcess(None, command, None, None, False,
            subprocess.CREATE_NO_WINDOW, None, str(Path(__file__).parent), info)
        thread.Close()
        assert win32event.WaitForSingleObject(child, 5000) == 0
        assert win32process.GetExitCodeProcess(child) == 0
        child.Close()
        root.after(350, reopened)

    def reopened():
        assert root.state() == "normal"
        assert app.signals["Laptop OCR"].label == "Offline"
        with (patch.object(win32gui, "SetForegroundWindow"), patch.object(win32gui, "GetCursorPos", return_value=(0, 0)),
              patch.object(win32gui, "TrackPopupMenu", return_value=0)):
            app.tray.menu()
        app.hide()
        win32gui.PostMessage(app.tray.hwnd, app.tray.recreated, 0, 0)
        win32gui.PostMessage(app.tray.hwnd, windows.TRAY, 0, windows.wc.WM_LBUTTONUP)
        root.after(350, finish)

    def finish():
        assert root.state() == "normal"
        assert notify.call_count == 2
        failure = {key: dict(reason="Exit 1", failed=True, ticket="mock", id=key)
                   for key in ("gold", "display", "ascan")}
        with (patch.object(ui.desktop_workers, "report", return_value=failure),
              patch.object(lifecycle, "inspect", return_value=lifecycle.State("Playing", "test"))):
            app.hide()
            app.component_updates()
            assert root.state() == "withdrawn"
            app.restore()
            app.refresh()
            app.status()
            root.update_idletasks()
            assert app.signals["Recorder"].label == "Failed"
            assert app.signals["Trade tracking"].level in ("warn", "bad")
            assert app.signals["Desktop"].label == "Degraded"
            body = app.dialog.winfo_children()[0]
            assert body.winfo_reqheight() <= body.winfo_height()
            assert all(button.winfo_ismapped() for button in app.recover_buttons.values())
            app.dismiss()
        app.refresh()
        lifecycle.launch.assert_not_called()
        result.write_text("ok")
        app.quit()

    root.after(200, start)
    root.after(8000, root.quit)
    root.mainloop()
    app.tray.close()
    assert notify.call_args.args[0] == win32gui.NIM_DELETE
    root.destroy()
    lock.Close()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1].startswith("NavTest"):
        exercise(sys.argv[1], Path(sys.argv[2]))
    else:
        unittest.main()
