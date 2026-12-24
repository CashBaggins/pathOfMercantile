"""2560 x 1440 English inventory. Only 150 x 60 RGB crops enter this module."""
import re
from PIL import Image
from wallet_compact import read_compact

BOX = (1694, 1140, 150, 60)
# Width, height and 5 x 7 densities from the inventory font at 2560 x 1440.
FEATURES = {
    "0": [12,15,0,213,255,213,0,128,128,0,213,128,255,85,0,85,255,255,85,0,85,255,255,85,0,85,128,128,213,0,213,64,0,170,192,85,0],
    "1": [6,14,128,128,255,255,255,0,128,192,255,255,0,0,128,255,255,0,0,128,255,255,0,0,128,255,255,0,0,128,255,255,0,0,128,255,255],
    "2": [9,14,192,192,255,255,64,128,0,0,255,192,0,0,0,255,128,0,0,128,255,64,0,64,255,64,0,64,192,0,0,0,255,255,255,255,255],
    "3": [10,16,64,255,192,255,64,43,43,0,255,128,0,0,192,192,0,0,0,128,255,128,0,0,0,255,255,0,0,43,255,85,128,192,255,64,0],
    "4": [11,17,0,0,43,128,0,0,43,198,128,0,0,192,128,128,0,85,170,170,128,0,255,128,213,192,128,85,85,198,170,43,0,0,170,128,0],
    "5": [9,16,128,255,255,255,128,255,85,0,0,0,192,255,255,192,0,0,0,128,255,128,0,0,0,255,255,0,0,85,255,85,128,255,255,64,0],
    "6": [11,17,0,64,255,255,192,43,255,28,0,0,128,255,128,128,0,255,170,85,213,213,192,192,0,128,255,85,255,28,170,170,0,64,213,128,0],
    "7": [9,16,255,255,255,255,255,0,85,85,255,85,0,0,255,192,0,0,64,255,128,0,0,192,255,0,0,85,213,0,0,0,192,64,0,0,0],
    "8": [11,17,0,192,255,192,0,128,170,0,255,85,64,255,170,192,0,43,170,198,213,43,192,128,0,255,192,213,170,28,213,85,0,128,213,64,0],
    "9": [11,17,0,192,170,192,0,170,128,0,213,170,255,128,0,128,255,128,255,170,213,255,0,0,0,192,128,85,85,113,213,43,64,128,170,0,0],
    "coin": [28,21,0,17,128,68,0,0,0,99,68,0,0,0,85,0,0,43,85,114,17,0,0,85,71,85,14,0,0,142,187,71,0,0,43,170,43],
    ",": [4,6,0,0,255,255,0,0,255,255,255,255,0,255,255,255,255,0,255,255,255,255,0,255,255,255,255,0,255,255,255,0,255,255,0,0,0],
}


def signature(rows):
    ink = [i for i, row in enumerate(rows) if any(row)]
    if not ink:
        return None
    rows = rows[ink[0]:ink[-1]+1]
    size = (len(rows[0]), len(rows))
    bitmap = Image.frombytes("L", size, b"".join(rows))
    return (*size, *bitmap.resize((5, 7), Image.Resampling.BOX).tobytes())


def distance(actual, reference):
    if any(abs(actual[i] - reference[i]) > 1 for i in (0, 1)):
        return 255
    return sum(abs(a-b) for a,b in zip(actual[2:], reference[2:])) / 35


def _ink(crop):
    pixels = crop.load()
    def mask(x, y):
        red, green, blue = pixels[x,y]
        return 255 if red > 175 and green > 156 and blue < 170 and red - blue > 65 else 0
    return mask


def has_wallet_icon(crop):
    if crop.size != BOX[2:] or crop.mode != "RGB":
        return False
    mask = _ink(crop)
    coin = signature([bytes(mask(x,y) for x in range(10,38)) for y in range(20,46)])
    return bool(coin and distance(coin, FEATURES["coin"]) <= 12)


def read_balance(crop):
    if not has_wallet_icon(crop):
        return None
    balance = _standard(crop)
    return balance if balance is not None else read_compact(crop)


def _standard(crop):
    mask = _ink(crop)
    rows = [bytes(mask(x,y) for x in range(40,138)) for y in range(20,46)]
    if any(row[0] or row[-1] for row in rows):
        return None
    start = None
    previous_end = None
    digits = ""
    for x, column in enumerate(zip(*rows)):
        if any(column):
            if start is None:
                if previous_end is not None and x - previous_end > 4:
                    return None  # A missing internal digit can still parse as valid gold.
                start = x
        elif start is not None:
            chars = read_group([row[start:x] for row in rows])
            if chars is None:
                return None
            digits += chars
            previous_end = x
            start = None
    # The 1440p counter is right aligned, including when the leading digit changes.
    if previous_end is None or not 89 <= previous_end <= 94:
        return None
    if re.fullmatch(r"0|[1-9][0-9]{0,2}(?:,[0-9]{3})*", digits):
        return int(digits.replace(",", ""))
    return None


_EXACT = {tuple(ref): key for key, ref in FEATURES.items() if key != "coin"}
_WIDTHS = sorted({ref[0] for ref in _EXACT})


def read_group(rows):
    # A group can contain several glyphs without a blank column, as in "7,".
    # Keep the normal single-glyph path fast. For joined glyphs require one
    # unique partition with every width, height and density matching exactly.
    sample = signature(rows)
    if not sample:
        return None
    if sample in _EXACT:
        return _EXACT[sample]
    width = sample[0]
    if width >= 10:  # narrowest digit plus a comma
        paths = {0: ""}
        for start in range(width):
            if start not in paths:
                continue
            for size in _WIDTHS:
                end = start + size
                if end > width:
                    break
                glyph = _EXACT.get(signature([row[start:end] for row in rows]))
                if glyph:
                    prefix = paths[start]
                    paths[end] = None if end in paths or prefix is None else prefix + glyph
        if width in paths:
            return paths[width]
    # A clipped number must not be replaced by its closest-looking digit.
    return None
