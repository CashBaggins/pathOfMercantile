"""Own just the overlay's function-key shortcuts for the lifetime of its Tk loop."""
import ctypes
from ctypes import wintypes as wt
from threading import Event, Thread

import win32api
import win32con
import win32event
import win32gui


# RegisterHotKey would also reserve these combinations in unrelated foreground
# apps. Keep the existing per-press foreground decision and pass everything else on.
_HOOK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
_user = ctypes.WinDLL("user32", use_last_error=True)
_user.SetWindowsHookExW.argtypes = (ctypes.c_int, _HOOK, wt.HINSTANCE, wt.DWORD)
_user.SetWindowsHookExW.restype = wt.HANDLE
_user.CallNextHookEx.argtypes = (wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM)
_user.CallNextHookEx.restype = ctypes.c_ssize_t
_user.UnhookWindowsHookEx.argtypes = (wt.HANDLE,)
_user.UnhookWindowsHookEx.restype = wt.BOOL
_UP = (win32con.WM_KEYUP, win32con.WM_SYSKEYUP)
_MESSAGES = _UP + (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)


def _listen(handlers, owner, ready):
    keys = {getattr(win32con, "VK_" + key.upper()): handler for key, handler in handlers.items()}

    @_HOOK
    def callback(code, message, address):
        if code == 0 and message in _MESSAGES and address:
            # vkCode is the first DWORD of KBDLLHOOKSTRUCT. No text translation.
            handle = keys.get(wt.DWORD.from_address(address).value)
            if handle:
                try:
                    if not handle(message in _UP):
                        return 1
                except Exception:
                    pass  # Never block unrelated input on a lookup failure.
        return _user.CallNextHookEx(None, code, message, address)

    owner.callback = callback  # Keep the native thunk alive until the thread exits.
    hook = _user.SetWindowsHookExW(win32con.WH_KEYBOARD_LL, callback, win32api.GetModuleHandle(None), 0)
    if not hook:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ready.set()
        while True:
            result = win32event.MsgWaitForMultipleObjects(
                (owner.stop,), False, win32event.INFINITE, win32event.QS_ALLINPUT)
            if result == win32event.WAIT_OBJECT_0 or win32gui.PumpWaitingMessages():
                break
    finally:
        # Same thread as callback dispatch. Keep callback alive through removal.
        if not _user.UnhookWindowsHookEx(hook):
            raise ctypes.WinError(ctypes.get_last_error())


class Shortcuts:
    def __init__(self, handlers):
        self.stop = win32event.CreateEvent(None, True, False, None)
        ready = Event()

        def run():
            try:
                _listen(handlers, self, ready)
            except Exception as exc:
                print(f"Overlay shortcuts unavailable. {exc}", flush=True)
            finally:
                ready.set()

        self.worker = Thread(target=run, name="Overlay shortcuts", daemon=False)
        try:
            self.worker.start()
            ready.wait()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.stop is not None:
            win32event.SetEvent(self.stop)
            if self.worker.ident is not None:
                self.worker.join()
            self.callback = None
            self.stop.Close()
            self.stop = None
