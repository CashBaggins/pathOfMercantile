"""Windows entry point. Running the session CLI does not require this module."""
import ctypes
from contextlib import closing
import tkinter as tk
import win32gui

from . import windows


def main():
    lock = windows.acquire()
    if lock is None:
        return
    with closing(lock):
        if hasattr(ctypes.windll.user32, "SetThreadDpiAwarenessContext"):
            ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        from .ui import App
        root = tk.Tk()
        try:
            app = App(root)
            try:
                root.mainloop()
            finally:
                app.tray.close()
        finally:
            root.destroy()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        win32gui.MessageBox(0, str(error), windows.TITLE, 0x10)
        raise

