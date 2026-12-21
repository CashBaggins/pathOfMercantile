"""Reuse the installed local Tesseract runtime on the isolated OCR thread."""
import ctypes as c
import os
from pathlib import Path

import numpy as np


class LocalOCR:
    def __init__(self, executable):
        self.exe = str(executable)
        self.handle = None
        self.disabled = False

    def load(self):
        folder = Path(self.exe).resolve().parent
        library = folder / "libtesseract-5.dll"
        if os.name != "nt" or not Path(self.exe).is_absolute() or not library.is_file():
            raise OSError("local OCR library unavailable")
        # Only the private worker opens this absolute, installed DLL path.
        self.lib = c.CDLL(str(library))
        p, i, s = c.c_void_p, c.c_int, c.c_char_p

        def fn(name, output, *inputs):
            f = getattr(self.lib, "Tess" + name)
            f.restype = output
            f.argtypes = inputs
            return f

        create = fn("BaseAPICreate", p)
        init = fn("BaseAPIInit3", i, p, s, s)
        mode = fn("BaseAPISetPageSegMode", None, p, i)
        self.image = fn("BaseAPISetImage", None, p, p, i, i, i, i)
        self.tsv = fn("BaseAPIGetTsvText", p, p, i)
        self.free = fn("DeleteText", None, p)
        self.clear = fn("BaseAPIClear", None, p)
        self.reset = fn("BaseAPIClearAdaptiveClassifier", None, p)
        self.destroy = fn("BaseAPIDelete", None, p)
        self.handle = create()
        if not self.handle or init(
            self.handle, os.fsencode(folder / "tessdata"), b"eng"
        ):
            self.close()
            raise OSError("English OCR unavailable")
        mode(self.handle, 6)

    def close(self):
        if self.handle:
            self.destroy(self.handle)
            self.handle = None

    def read(self, image):
        if self.disabled:
            return None
        try:
            if not self.handle:
                self.load()
            pixels = np.ascontiguousarray(image, dtype=np.uint8)
            height, width = pixels.shape
            self.reset(self.handle)
            self.image(self.handle, pixels.ctypes.data, width, height, 1, width)
            ptr = self.tsv(self.handle, 0)
            if not ptr:
                raise ValueError("TSV unavailable")
            try:
                return c.string_at(ptr)
            finally:
                self.free(ptr)
                self.clear(self.handle)
        except (OSError, AttributeError, ValueError):
            self.close()
            self.disabled = True
            return None
