"""Primary button events at the current pointer. Never issue a movement."""
from contextlib import contextmanager
import time

import pyautogui
import win32api
import win32con


def _primary():
    # Preserve PyAutoGUI's failsafe, primary-button selection and pauses.
    # Its public click/down/up helpers also reposition the cursor with zero
    # duration, even if no coordinates were supplied.
    pyautogui.failSafeCheck()
    if win32api.GetSystemMetrics(win32con.SM_SWAPBUTTON):
        return win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP
    return win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP


def click():
    down, up = _primary()
    win32api.mouse_event(down | up, 0, 0, 0, 0)
    time.sleep(pyautogui.PAUSE)


@contextmanager
def held():
    down, up = _primary()
    win32api.mouse_event(down, 0, 0, 0, 0)
    try:
        time.sleep(pyautogui.PAUSE)
        yield
    finally:
        win32api.mouse_event(up, 0, 0, 0, 0)
        time.sleep(pyautogui.PAUSE)
