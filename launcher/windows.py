"""Tray and single-instance plumbing on Tk's own Windows message loop."""
from contextlib import closing
import ctypes
from pathlib import Path
from queue import SimpleQueue
from threading import Thread
from tkinter import TclError
import time

import win32api
import win32con as wc
import win32event
import win32gui as gui
import win32process
import winerror

ICON = str(Path(__file__).with_name("divine.ico"))
TITLE = "Path of Mercantile"
INSTANCE = "PathOfMercantileNavigation"
RESTORE = wc.WM_APP + 1
TRAY = wc.WM_APP + 2


def acquire(name=INSTANCE):
    lock = win32event.CreateMutex(None, False, "Local\\" + name)
    if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
        return lock
    with closing(lock):
        # The first instance may still be loading Tk.
        for _ in range(60):
            handle = gui.FindWindow(name, name)
            if handle:
                ctypes.windll.user32.AllowSetForegroundWindow(win32process.GetWindowThreadProcessId(handle)[1])
                gui.PostMessage(handle, RESTORE, 0, 0)
                return None
            time.sleep(.05)
    raise RuntimeError("The launcher is starting or unavailable. No second copy was opened.")


def position(screens, width, height):
    primary = next((s for s in screens if s["Flags"] & 1), screens[0])
    _, top, right, bottom = primary["Monitor"]
    nearby = [s for s in screens if s["Monitor"][0] >= right
              and s["Monitor"][1] < bottom and s["Monitor"][3] > top]
    screen = min(nearby, key=lambda s: (s["Monitor"][0], abs(s["Monitor"][1]-top)), default=primary)
    l, t, r, b = screen["Work"]
    return max(l, r - width - 28), max(t, t + (b - t - height) // 2)


class Tray:
    def __init__(self, root, commands, restore, name=INSTANCE, notify=gui.Shell_NotifyIcon):
        self.root, self.commands, self.restore, self.notify = root, commands, restore, notify
        self.installed = False
        self.pending = SimpleQueue()
        self.tip = TITLE
        self.icon = gui.LoadImage(0, ICON, wc.IMAGE_ICON, win32api.GetSystemMetrics(wc.SM_CXSMICON),
                                  win32api.GetSystemMetrics(wc.SM_CYSMICON), wc.LR_LOADFROMFILE)
        self.recreated = gui.RegisterWindowMessage("TaskbarCreated")
        wcx = gui.WNDCLASS()
        wcx.lpszClassName = name
        wcx.hInstance = win32api.GetModuleHandle(None)
        wcx.lpfnWndProc = self.message
        self.atom = gui.RegisterClass(wcx)
        self.hwnd = gui.CreateWindow(self.atom, name, 0, 0, 0, 0, 0, 0, 0, wcx.hInstance, None)
        self.update(self.tip)
        Thread(target=self.dispatch, daemon=True, name="Tray notifications").start()

    def dispatch(self):
        # Windows can invoke the window procedure outside Tcl's event loop.
        # Tk marshals calls from another thread onto its main loop. Block
        # between shell messages instead of polling or re-entering Tcl.
        while (callback := self.pending.get()) is not None:
            try:
                self.root.after(0, callback)
            except (RuntimeError, TclError):
                if not self.hwnd:
                    return
                raise

    def update(self, text):
        if self.installed and text == self.tip:
            return
        self.tip = text[:120]
        data = (self.hwnd, 1, gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP, TRAY, self.icon, self.tip)
        try:
            self.notify(gui.NIM_MODIFY if self.installed else gui.NIM_ADD, data)
            self.installed = True
        except gui.error:
            self.installed = False

    def message(self, hwnd, msg, wparam, lparam):
        if msg == self.recreated:
            self.installed = False
            self.update(self.tip)
        elif msg == RESTORE or (msg == TRAY and lparam == wc.WM_LBUTTONUP):
            self.pending.put(self.restore)
        elif msg == TRAY and lparam == wc.WM_RBUTTONUP:
            self.pending.put(self.menu)
        elif msg == wc.WM_QUERYENDSESSION:
            return 1
        elif msg == wc.WM_ENDSESSION:
            if wparam:
                self.pending.put(self.root.quit)
        else:
            return gui.DefWindowProc(hwnd, msg, wparam, lparam)
        return 0

    def warn(self, text):
        """Best-effort, silent shell notification. Never raise the launcher."""
        if self.installed:
            data = (self.hwnd, 1, gui.NIF_INFO, TRAY, self.icon, self.tip, text[:240],
                    0, TITLE, gui.NIIF_WARNING | gui.NIIF_NOSOUND)
            try:
                self.notify(gui.NIM_MODIFY, data)
            except (gui.error, TypeError, ValueError):
                pass  # The tooltip and Session status remain available.

    def menu(self):
        entries = self.commands()
        menu = gui.CreatePopupMenu()
        try:
            for i, (label, fn) in enumerate(entries, 1):
                flags = wc.MF_SEPARATOR if not label else wc.MF_STRING if fn else wc.MF_GRAYED
                gui.AppendMenu(menu, flags, i, label)
            x, y = gui.GetCursorPos()
            try:
                gui.SetForegroundWindow(self.hwnd)
            except gui.error:
                pass  # Windows can deny activation while another app owns focus.
            selected = gui.TrackPopupMenu(menu, wc.TPM_RIGHTBUTTON | wc.TPM_RETURNCMD,
                                          x, y, 0, self.hwnd, None)
            gui.PostMessage(self.hwnd, wc.WM_NULL, 0, 0)
        except gui.error:
            return
        finally:
            gui.DestroyMenu(menu)
        if selected and entries[selected-1][1]:
            self.root.after_idle(entries[selected-1][1])

    def close(self):
        self.pending.put(None)
        try:
            if self.installed:
                self.notify(gui.NIM_DELETE, (self.hwnd, 1))
        except gui.error:
            pass
        finally:
            gui.DestroyWindow(self.hwnd)
            self.hwnd = None
            gui.UnregisterClass(self.atom, win32api.GetModuleHandle(None))
            gui.DestroyIcon(self.icon)
