"""Exact seven-digit inventory gold at the two observed smaller sizes.

Frozen digit bitmaps from the independently calibrated compact typefaces.
A test checks agreement. The gold process need not import OCR, OpenCV or
the exchange scanner. Baselines and commas are specific to the wallet.
"""

from functools import lru_cache

FACES = (
    {  # 13 px zero
        ",": (4, 5, "6766c0"),
        "0": (11, 13, "1f07f18730ec0d81f03e07e0dc198738c3f0"),
        "1": (4, 13, "3fb33333333330"),
        "2": (8, 13, "7ceec70706060c0c183060ffff"),
        "3": (8, 15, "7ceec6060e1c3c0e070707060e3cf0"),
        "4": (10, 15, "060380e078360d866198c63ffff81806018060"),
        "5": (8, 15, "7f7e40c0c0fc1e0e070707060e3cf0"),
        "6": (10, 15, "0f07f385c0601807fbcee1f87e0d87719c63f0"),
        "7": (8, 15, "ffff06060c0c1c181830306060e0c0"),
        "8": (9, 15, "1e3f98ec3633d8f83c3f31f0783e1b1dfc"),
        "9": (10, 15, "1e0dc63b86e1f87e1d877fc660180e033bc7c0"),
    },
    {  # 12 px zero
        ",": (3, 5, "6dbc"),
        "0": (10, 12, "3f1ce61f07c0f03c0f03e0f86738fc"),
        "1": (5, 12, "7fc6318c6318c630"),
        "2": (8, 12, "fcce86060e0c0c183060ffff"),
        "3": (7, 14, "fd9e3870c70787060c38679c00"),
        "4": (10, 15, "0100c0703c0b06c330cc631ffffc0c0300c030"),
        "5": (7, 14, "7f83060f8f8387060c38639e00"),
        "6": (9, 14, "1f9ecc0c060773ffc3e1f0d86c3731f0"),
        "7": (8, 14, "fffe060c0c18181830306060c0c0"),
        "8": (9, 14, "3e3198cc6733f0f07e6761f0787633f0"),
        "9": (9, 14, "3e3198f87c1f0f86ff3d81c0c0eee3e0"),
    },
)


@lru_cache(maxsize=2)
def _alphabet(scale):
    # Each column is an integer encoding every pixel in the 26-row band.
    out = {}
    for char, (w, h, packed) in FACES[scale].items():
        bits = bytes.fromhex(packed)
        bottom = 23 if char == "," else 22 if char in "34579" else 20
        cols = [0] * w
        for offset in range(w * h):
            y, x = divmod(offset, w)
            if bits[offset // 8] & (128 >> (offset % 8)):
                cols[x] |= 1 << (bottom - h + y)
        out[char] = cols
    return out


def _decode(cols, alphabet, x):
    word = ""
    for pos in range(9):
        comma = pos in (1, 5)
        choices = [
            (char, len(glyph))
            for char, glyph in alphabet.items()
            if (char == ",") == comma and cols[x : x + len(glyph)] == glyph
        ]
        if len(choices) != 1:
            return None
        char, length = choices[0]
        word += char
        x += length
        if pos != 8:
            end = x
            while x < len(cols) and not cols[x]:
                x += 1
            if x - end > 4:
                return None
    if word[0] == "0" or not 90 <= x <= 93 or any(cols[x:]):
        return None
    return int(word.replace(",", ""))


def read_compact(crop):
    """Called only for coin-verified RGB crops after the usual read failed."""
    pixels = crop.load()
    cols = [0] * 98
    for y in range(26):
        for x in range(98):
            red, green, blue = pixels[x + 40, y + 20]
            if green < 174:
                continue
            # Light flash / white transition text is not a confirmed balance.
            if red <= 175 or blue >= 170 or red - blue <= 65:
                return None
            cols[x] |= 1 << y
    start = next((i for i, v in enumerate(cols) if v), None)
    if start is None or not 1 <= start <= 18:
        return None
    matches = [_decode(cols, _alphabet(scale), start) for scale in range(len(FACES))]
    found = [n for n in matches if n is not None]
    return found[0] if len(found) == 1 else None
