"""Screen landmarks and local-only OCR for 1920x1080 OBS samples."""
import hashlib
import json
from pathlib import Path
import re

import cv2 as cv
import numpy as np

from .video import run


def gray(im):
    return cv.cvtColor(im, cv.COLOR_BGR2GRAY) if im.ndim == 3 else im


def calibrate(close_example, merchant_example, earnings_example, path):
    """Build a private pack from reviewed OBS frames. Retain UI controls only."""
    x, m, e = (
        gray(cv.imread(str(p)))
        for p in (close_example, merchant_example, earnings_example)
    )
    if not all(i.shape == (1080, 1920) for i in (x, m, e)):
        raise ValueError("expected full 1080p crops")
    with path.open("xb") as out:
        np.savez_compressed(
            out,
            close=x[535:557, 1895:1918],
            merchant=m[56:82, 273:389],
            page=e[158:195, 295:366],
            earnings=e[98:118, 272:469],
            ex=e[190:213, 26:60],
            empty=e[178:216, 76:114],
        )


def similarity(area, ref):
    return round(float(cv.matchTemplate(area, ref, cv.TM_CCOEFF_NORMED).max()), 4)


def locate(frame, refs, *, cropped=False):
    """Find the close buttons independently from text. Rows may change side."""
    dx, dy = (660, 246) if cropped else (0, 0)
    expected = (600, 1260) if cropped else (1080, 1920)
    if frame.shape[:2] != expected:
        raise ValueError("unknown layout")
    groups = []
    for side in (1220, 1881):
        x = side - dx
        area = gray(frame[278 - dy : 826 - dy, x : x + 39])
        points = buttons(area, refs)
        if points:
            groups.append([side, points])
    score = (
        None if cropped else similarity(gray(frame[49:88, 260:400]), refs["merchant"])
    )
    return score, groups


def buttons(area, refs, start=278, *, inset=False):
    # The native right-hand probe ends inside the client. Only match the
    # visible part of the control, at its calibrated horizontal position.
    ref = refs["close"]
    if inset:
        area, ref = area[:, 12:], ref[:, :16]
    z = cv.matchTemplate(area, ref, cv.TM_CCOEFF_NORMED).max(axis=1)
    return [
        int(i) + start + 11
        for i in np.flatnonzero(z > (0.80 if inset else 0.67))
        if z[i] == z[max(0, i - 10) : i + 11].max()
    ]


def ocr(image, tess):
    """Keep line positions, so an unreadable row cannot shift the remaining prices."""
    from .ocr import LocalOCR

    raw = tess.read(image) if isinstance(tess, LocalOCR) else None
    if raw is None:
        exe = tess.exe if isinstance(tess, LocalOCR) else tess
        raw = run(
            [exe, "stdin", "stdout", "--psm", "6", "tsv"],
            cv.imencode(".png", image)[1].tobytes(),
            12,
        )
    lines = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        cells = line.split("\t", 11)
        if len(cells) != 12 or cells[0] != "5" or not cells[-1].strip():
            continue
        y = (int(cells[7]) + int(cells[9]) / 2 - 10) / 2
        lines.setdefault(tuple(cells[2:5]), []).append((y, cells[-1]))
    return [
        (float(np.median([v for v, _ in words])), " ".join(w for _, w in words))
        for words in lines.values()
    ]


def notice_strip(frame, side, ys, *, cropped=False):
    dx, dy = (660, 246) if cropped else (0, 0)
    left, top = side - 552 - dx, min(ys) - 56 - dy
    return gray(frame[max(0, top) : max(ys) + 22 - dy, left : side + 10 - dx])


def prepare(strip):
    return cv.copyMakeBorder(
        cv.resize(255 - strip, None, fx=2, fy=2),
        10,
        10,
        10,
        10,
        cv.BORDER_CONSTANT,
        value=255,
    )


CATALOG = json.loads(
    Path(__file__)
    .resolve()
    .parents[1]
    .joinpath("currency_stack_limits.json")
    .read_text(encoding="utf-8")
)
NAMES = {k.casefold(): k for k in CATALOG}
# Left-edge ornament and leading Y often merge. The button gate, trailing
# verb, amount, currency and repeated independent observations still apply.
SALE = re.compile(
    r"our\s+(?:(\d[\d,]*)\s*[x×]\s+)?(.{2,80}?)\s+"
    r"(?:has|have)[\s'’]+sold\s+for\s+(\d[\d,]*)\s*[x×]\s*(.+)",
    re.I,
)


def number(s):
    if not re.fullmatch(r"[1-9]\d{0,6}|[1-9]\d{0,2}(?:,\d{3}){1,2}", s):
        return None
    return int(s.replace(",", ""))


def parse(line):
    match = SALE.search(line)
    if not match:
        return None
    qty, item, amount, rest = match.groups()
    item = " ".join(item.split())
    if not qty and re.match(r"\d\S*\s*[x×]\s", item, re.I):
        return None
    waystone = re.fullmatch(r"(.*?)Waystone\s*\(Tier\s*([1-9]\d?)\)", item, re.I)
    if "waystone" in item.casefold() and not waystone:
        return None
    if waystone:
        item = f"{waystone[1]}Waystone (Tier {int(waystone[2])})"
    quantity = number(qty or "1")
    price = number(amount)
    # The inline price icon often OCRs as punctuation or two stray characters.
    rest = rest.strip(" .!|()<>/\\‘’“”\"',:;")
    currency = None
    for candidate in (
        rest,
        *[
            rest[i:].lstrip()
            for i in range(1, min(len(rest), 6))
            if rest[i - 1].isspace() and i <= 4
        ],
    ):
        if candidate.casefold() in NAMES:
            currency = NAMES[candidate.casefold()]
            break
    if not (price and quantity and currency and re.search("[A-Za-z]", item)):
        return None
    return dict(
        item=item,
        quantity=quantity,
        quantity_printed=bool(qty),
        price=price,
        currency=currency,
    )


def read_notice(strip, side, ys, tess, *, top=None):
    """One raw observation per button. Retain ambiguous rows but no unrelated chat."""
    lines = ocr(prepare(strip[:, 25:]), tess)
    return rows_from_lines(strip, side, ys, lines, top=top)


def rows_from_lines(strip, side, ys, lines, *, top=None):
    top = max(ys) + 22 - len(strip) if top is None else top
    result = []
    for j, y in enumerate(ys):
        # Only the first row can expand to include the hideout instructions.
        near = [
            (v, text)
            for v, text in lines
            if abs(v + top - y) <= 10 or (j == 0 and -32 <= v + top - y < -10)
        ]
        matched = [(p, line) for v, line in near if (p := parse(line))]
        if not matched:
            # Long item names wrap before the currency. Never borrow a price
            # or currency from the next notification.
            for v, text in lines:
                if not (-38 <= v + top - y <= -6) or "sold for" not in text.lower():
                    continue
                for u, tail in lines:
                    if 17 < u - v < 25:
                        tail = re.sub(
                            r"^[^\s]{0,2}[ |_]+(?=[A-Z])", "", tail.strip(" |.,")
                        )
                        if tail.casefold() not in NAMES and not re.fullmatch(
                            r"[A-Z][a-z]{1,15}", tail
                        ):
                            continue
                        full = text + " " + tail
                        if p := parse(full):
                            matched.append((p, full))
        line = next((line for _, line in near if "sold for" in line.lower()), "")
        if len(matched) == 1:
            data, line = matched[0]
        else:
            data = None
        fragment = re.search(r"(?:your|our)\s+.{1,130}sold for .{1,55}", line, re.I)
        patch = strip[max(0, y - top - 11) : y - top + 12, -519:]
        result.append(
            dict(
                side=side,
                y=y,
                text=fragment[0] if fragment else None,
                read=data,
                reason=None if data else "unreadable or unrelated",
                pixels=hashlib.sha256(patch.tobytes()).hexdigest(),
            )
        )
    return result
