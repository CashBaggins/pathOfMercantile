"""Review-only inventory tooltips. No screen, balances, prices database or sale inference."""
from functools import lru_cache
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Timer

import cv2
import numpy as np


# Client pixels. Normalize once to the reference grid used by activity_reader.
BOX = (1504, 192, 1056, 952)
# x, y within the 792 x 714 reference crop. The footer sits immediately
# above the first highlighted row, including when the title is edge-clamped.
GRID = (144, 447, 632, 263)
# Use the class only to reject clipped highlights. Never fill in missing cells.
SIZES = {
    (1, 1): "RING|AMULET|CHARM",
    (2, 1): "BELT",
    (1, 3): "WAND|DAGGER",
    (1, 4): "STAFF|SPEAR",
    (2, 2): "HELMET|GLOVES|BOOTS|TALISMAN|TRAP|BUCKLER",
    (2, 3): "FOCUS|TARGE|BODY ARMOUR|SHIELD|CREST SHIELD|SCEPTRE|ONE HAND SWORD|"
            "ONE HAND MACE|QUIVER|ONE HAND AXE",
    (2, 4): "QUARTERSTAFF|TWO HAND MACE|BOW|CROSSBOW|TWO HAND SWORD|TWO HAND AXE|TOWER SHIELD",
}
CLASSES = {name: size for size, group in SIZES.items() for name in group.split("|")}


@lru_cache(maxsize=1)
def _coin():
    icon = cv2.imread(str(Path(__file__).with_name("monitor_icons") / "gold.png"), 0)
    return cv2.resize(icon, (28, 21), interpolation=cv2.INTER_AREA)


def _hover(image):
    x, y, w, h = GRID
    b, g, r = cv2.split(image[y:y+h, x:x+w])
    high = cv2.max(b, r)
    green = (g > 35) & (g > cv2.convertScaleAbs(high, alpha=1.18))
    density = cv2.resize(green.astype(np.float32), (12, 5), interpolation=cv2.INTER_AREA)
    parts = cv2.connectedComponentsWithStats((density > .20).astype("uint8"),
                                             connectivity=4)[2][1:]
    return [(int(i), int(j), int(a), int(b)) for i, j, a, b, n in parts
            if n == a*b and a <= 2 and b <= 4]


def _headers(image, row, center):
    # Long unbroken title rule above a dark body. Ignore floating '+gold',
    # which uses the same coin, and the permanent inventory balance below us.
    green = image[:row-44, center-154:center+154, 1]
    rules = np.flatnonzero((green > 66).mean(axis=1) > .94)
    for edge in reversed(rules):
        if edge < 30 or edge+9 >= len(green) or (green[edge+4:edge+9] < 60).mean() < .80:
            continue
        b, g, r = image[edge-4:edge+1, center-120:center+120].mean(axis=(0, 1))
        if r > 1.43*g and r > 1.55*b:
            rarity = "unique"
        elif g > 1.27*b and r > 1.5*b and g > 63:
            rarity = "rare"
        elif b > 1.2*g and b > 1.12*r:
            rarity = "magic"
        elif max(b, g, r)-min(b, g, r) < 10:
            rarity = "normal"
        else:
            rarity = None
        # Only the last title line and the item class. No body, chat or mods.
        b, g, r = cv2.split(image[edge-29:edge-4, center-168:center+168])
        name = (g > (174 if rarity == "normal" else 145)) & (r > 99)
        if name.sum() < 60:
            continue
        b, g, r = cv2.split(image[edge+6:edge+31, center-139:center+139])
        line = (g > 127) & (r > 125) & (b > 90)
        return int(edge), rarity, name, line, (g > 155) & (r > 145) & (b > 110)


def _aligned(hover, row, center):
    # The right edge clamps long titles left of the highlighted item.
    right = 140 if center >= 792-350 else 24
    return [(x, y, w, h) for x, y, w, h in hover if y == row and
            -24 <= GRID[0]+(x+w/2)*GRID[2]/12 - center <= right]


def _parts(image):
    hover = _hover(image)
    hits = []
    for row in range(5):
        top = round(GRID[1]+row*GRID[3]/5)
        band = cv2.cvtColor(image[top-43:top-9], cv2.COLOR_BGR2GRAY)
        scores = cv2.matchTemplate(band, _coin(), cv2.TM_CCOEFF_NORMED)
        for x, y, w, h in cv2.connectedComponentsWithStats(
                (scores >= .85).astype("uint8"))[2][1:, :4]:
            _, score, _, (dx, dy) = cv2.minMaxLoc(scores[y:y+h, x:x+w])
            left, up = int(x+dx), int(top-43+y+dy)
            center = left+36
            if not 168 <= center <= image.shape[1]-168:
                continue
            head = _headers(image, up, center)
            if head or len(_aligned(hover, row, center)) == 1:
                hits.append((row, left, up, head, score))
    if len(hits) > 1:
        return "competing tooltips"
    gold = []
    if hits:
        row, left, up, head, score = hits[0]
        # Quoted digits are to the RIGHT of this coin. Two contrast views of
        # one observation, not two observations or independent verification.
        b, g, r = cv2.split(image[up-1:up+24, left+30:left+91])
        gold = [(g > t) & (r > t+8) for t in (110, 140)]
        hover = _aligned(hover, row, left+36)
        if not head:
            # Missing title. Preserve an aligned highlight and coin independently.
            head = (None, None, *[np.zeros((25, 1), bool)]*3)
    elif len(hover) == 1:
        x, row, w, _ = hover[0]
        up = round(GRID[1]+row*GRID[3]/5)-37
        center = min(round(GRID[0]+(x+w/2)*GRID[2]/12), image.shape[1]-168)
        head = _headers(image, up, center)
        score = None
        if not head:
            return "no tooltip"
    else:
        return "no tooltip"
    edge, rarity, *text = head
    return (row, edge, rarity, list(hover[0]) if len(hover) == 1 else None,
            round(score, 3) if score else None, [*text, *gold])


class Engine:
    """One private decoder pipe, used only on the optional worker thread.

    Send thresholded lines only. Never load the OCR DLL into the recorder.
    A hung decoder loses optional work, never waits on recorder shutdown.
    """
    child = None

    def start(self):
        self.child = subprocess.Popen(
            [sys.executable, "-B", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, OMP_THREAD_LIMIT="1", OPENBLAS_NUM_THREADS="1"),
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)

    def close(self):
        if self.child:
            child, self.child = self.child, None
            try:
                child.stdin.close()
            finally:
                child.stdout.close()
                try:
                    child.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

    def read(self, canvas):
        if not self.child:
            self.start()
        child = self.child
        timeout = Timer(2., child.kill)
        timeout.daemon = True
        timeout.start()
        try:
            # Fixed width, bounded height and length. No filesystem exchange.
            child.stdin.write(bytes([len(canvas)]) + canvas.tobytes())
            child.stdin.flush()
            size = int.from_bytes(child.stdout.read(4), "little")
            if not 0 < size <= 65536:
                raise OSError("OCR unavailable")
            reply = child.stdout.read(size)
            if len(reply) != size:
                raise OSError("OCR interrupted")
            return reply
        except Exception:
            self.close()
            raise
        finally:
            timeout.cancel()


def _ocr(chips, engine):
    canvas = np.full((sum(len(c)+14 for c in chips)+10, 366), 255, np.uint8)
    bounds = []
    top = 10
    for chip in chips:
        h, w = chip.shape
        x = (canvas.shape[1]-w)//2
        canvas[top:top+h, x:x+w] = 255-chip.astype("uint8")*255
        bounds.append((top, top+h))
        top += h+14
    raw = engine.read(canvas)
    lines = [[] for _ in chips]
    for word in raw.decode(errors="ignore").splitlines():
        fields = word.split("\t")
        if len(fields) == 12 and fields[0] == "5":
            y = (int(fields[7])+int(fields[9])/2)/3
            for i, (a, b) in enumerate(bounds):
                if a <= y <= b:
                    lines[i].append((fields[-1].upper(), int(float(fields[10]))))
    return [(" ".join(t for t, _ in words), min((s for _, s in words), default=0))
            for words in lines]


def _price(lines, masks, class_line):
    if len(lines) != 2 or lines[0][0] != lines[1][0]:
        return None
    raw = lines[0][0]
    if not re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})?", raw, re.ASCII):
        return None
    if "," not in raw:
        # A whole suffix can be covered cleanly (two OCR passes then agree
        # on the same wrong prefix). Grouped prices require three trailing
        # digits. For short prices verify width independently: each digit
        # shifts the centered coin by half the 9 px advance. The class
        # strip is cut about coin-left + 36, with first ink at +35.
        ink = np.flatnonzero(class_line.any(axis=0))
        expected = (29 + 9*len(raw))/2 - 36
        if (not ink.size or
                abs((ink[0]+ink[-1]+1-class_line.shape[1])/2-expected) > 2):
            return None
    for mask in masks:
        y, x = np.where(mask)
        # Require the leading digit at the coin, and ink to the end of the
        # expected run. Clipping or an unexplained suffix holds just the quote.
        end = 4 + 9*len(raw.replace(",", "")) + 4*raw.count(",")
        if (not len(x) or not 3 <= x.min() <= 9 or abs(x.max()-end) > 4
                or y.min() < 2 or y.max() > 23 or np.ptp(y) < 8):
            return None
    return int(raw.replace(",", ""))


class Reader:
    def __init__(self):
        self.last = self.result = None
        self.engine = Engine()
        self.offline = None

    def read(self, bgra, epoch):
        image = cv2.cvtColor(cv2.resize(bgra, (792, 714), interpolation=cv2.INTER_AREA),
                             cv2.COLOR_BGRA2BGR)
        parts = _parts(image)
        if isinstance(parts, str):
            self.last = None
            return dict(gap=parts)
        row, edge, rarity, footprint, coin, chips = parts
        key = (epoch, row, edge, rarity, footprint, tuple(np.packbits(c).tobytes() for c in chips))
        if self.last == key:
            return dict(self.result, coin_score=coin)
        obs = dict(kind="tooltip", rarity=rarity, highlight=footprint, footprint=None,
                   quote_gold=None, item_class=None, base_candidate=None, coin_score=coin)
        if self.offline == epoch and self.offline is not None:
            return dict(obs, gap="ocr unavailable this visit")
        try:
            lines = _ocr(chips, self.engine)
        except Exception as exc:
            self.offline = epoch
            return dict(obs, gap="ocr "+type(exc).__name__)
        title, name_score = lines[0]
        classes = {name for name, _ in lines[1:3] if name in CLASSES}
        if len(classes) == 1:
            obs["item_class"] = classes.pop()
            if footprint and tuple(footprint[2:]) == CLASSES[obs["item_class"]]:
                obs["footprint"] = footprint
        if (rarity in ("normal", "rare") and name_score >= 60
                and re.fullmatch("[A-Z][A-Z '-]{2,40}", title)
                and not chips[0][:, [0, -1]].any()):
            obs["base_candidate"] = title
        obs["quote_gold"] = _price(lines[3:], chips[3:], chips[1])
        obs["ocr_scores"] = [s for _, s in lines]
        obs["held"] = [name for name in ("footprint", "item_class", "rarity",
                                         "base_candidate", "quote_gold") if obs[name] is None]
        self.last, self.result = key, obs
        return obs


if __name__ == "__main__":
    from contextlib import closing
    from merchant_capture.ocr import LocalOCR

    cv2.setNumThreads(1)
    with closing(LocalOCR(r"C:\Program Files\Tesseract-OCR\tesseract.exe")) as engine:
        engine.load()
        while size := sys.stdin.buffer.read(1):
            raw = sys.stdin.buffer.read(size[0]*366)
            if len(raw) != size[0]*366:
                break
            chip = np.frombuffer(raw, np.uint8).reshape(size[0], 366)
            reply = engine.read(cv2.resize(chip, None, fx=3, fy=3))
            if not reply:
                break
            sys.stdout.buffer.write(len(reply).to_bytes(4, "little")+reply)
            sys.stdout.buffer.flush()
