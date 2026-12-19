"""Player level milestones and a passive 2560x1440 HUD gauge. No game input."""
import os
import re
from datetime import datetime
from pathlib import Path

from ascan_settings import get_settings

# Cumulative XP by character level, 2026-12-19. https://poe2db.tw/us/GameConstants
XP = [
    None,
    0,
    525,
    1760,
    3781,
    7184,
    12186,
    19324,
    29377,
    43181,
    61693,
    85990,
    117506,
    157384,
    207736,
    269997,
    346462,
    439268,
    551295,
    685171,
    843709,
    1030734,
    1249629,
    1504995,
    1800847,
    2142652,
    2535122,
    2984677,
    3496798,
    4080655,
    4742836,
    5490247,
    6334393,
    7283446,
    8348398,
    9541110,
    10874351,
    12361842,
    14018289,
    15859432,
    17905634,
    20171471,
    22679999,
    25456123,
    28517857,
    31897771,
    35621447,
    39721017,
    44225461,
    49176560,
    54607467,
    60565335,
    67094245,
    74247659,
    82075627,
    90631041,
    99984974,
    110197515,
    121340161,
    133497202,
    146749362,
    161191120,
    176922628,
    194049893,
    212684946,
    232956711,
    255001620,
    278952403,
    304972236,
    333233648,
    363906163,
    397194041,
    433312945,
    472476370,
    514937180,
    560961898,
    610815862,
    664824416,
    723298169,
    786612664,
    855129128,
    929261318,
    1009443795,
    1096169525,
    1189918242,
    1291270350,
    1400795257,
    1519130326,
    1646943474,
    1784977296,
    1934009687,
    2094900291,
    2268549086,
    2455921256,
    2658074992,
    2876116901,
    3111280300,
    3364828162,
    3638186694,
    3932818530,
    4250334444,
]


class Milestones:
    """Follow only the selected character. Never substitute the area's monster level."""

    def __init__(self, path=None, character=None):
        self.path = Path(path or get_settings().client_log)
        character = character or os.getenv("POM_CHARACTER", "FlashBaggins")
        self.pattern = re.compile(
            rb"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \d+ \w+ \[(?:INFO|DEBUG) Client \d+\] : "
            + re.escape(character.encode())
            + rb" \([^)]+\) is now level (\d+)\.?\r?\n$"
        )
        self.events = []
        self.key = None
        self.pos = 0

    def read(self):
        try:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                if self.key != stat.st_ino or self.pos > stat.st_size:
                    self.pos, self.key = 0, stat.st_ino
                stream.seek(self.pos)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    self.pos += len(line)
                    if b"is now level " not in line:
                        continue
                    hit = self.pattern.match(line)
                    if hit and 2 <= int(hit[2]) <= 100:
                        stamp = datetime.strptime(hit[1].decode(), "%Y/%m/%d %H:%M:%S").timestamp()
                        if not self.events or stamp > self.events[-1][0]:
                            self.events.append((stamp, int(hit[2])))
        except (OSError, ValueError):
            pass
        return self.events


def progress(green):
    """Validate all 19 separators, the dark rail and one continuous fill front.

    Input is the green channel of (760, 1416, 1800, 1437) in game client pixels.
    The UI hides a few pixels under each divider. Return a whole percent.
    """
    if len(green) != 1040 * 21:
        return None
    dividers = [round(2.5 + 51.5 * i) for i in range(1, 20)]
    if any(max(green[4160 + x - 1 : 4160 + x + 2]) < 137 for x in dividers):
        return None
    covered = {x for d in dividers for x in range(d - 4, d + 5)}
    first_dark, last_light = 1030, 9
    for x in range(10, 1030):
        if x in covered:
            continue
        if not 38 <= green[4160 + x] <= 105 or not 20 <= green[18720 + x] <= 76:
            return None
        # Two rows independently separate the filled channel from the empty trough.
        a, b = green[12480 + x], green[13520 + x]
        if min(a, b) > 165:
            last_light = x
        elif max(a, b) < 145:
            first_dark = min(first_dark, x)
        elif abs(a - b) > 35:
            return None
    if not 0 < first_dark - last_light <= 12:
        return None
    return round((last_light + first_dark - 19) * 50 / 1020)


def sample():
    """Only the narrow XP strip while the game owns the foreground."""
    import win32gui as gui

    hwnd = gui.GetForegroundWindow()
    if not hwnd or gui.GetWindowText(hwnd) != "Path of Exile 2":
        return None
    if gui.GetClientRect(hwnd) != (0, 0, 2560, 1440):
        return None
    x, y = gui.ClientToScreen(hwnd, (760, 1416))
    if any(gui.WindowFromPoint((x + dx, y + 10)) != hwnd for dx in range(0, 1040, 40)):
        return None
    # Use a bounded capture (PIL's Windows ImageGrab would copy every monitor).
    import mss
    from PIL import Image

    with mss.mss() as grab:
        raw = grab.grab((x, y, x + 1040, y + 21))
        if gui.GetForegroundWindow() == hwnd:
            return progress(Image.frombytes("RGB", raw.size, raw.rgb).getchannel("G").tobytes())


class Gauge:
    def __init__(self):
        self.level = self.pending = self.value = self.at = None

    def update(self, level, now, observation):
        if self.level != level:
            self.level, self.pending, self.value, self.at = level, None, None, None
        if observation is not None and observation == self.pending:
            self.value, self.at = observation, now
        self.pending = observation
        return self.value if self.at is not None and now - self.at <= 30 else None
