"""Build local controls from reviewed, unoccluded 330 x 102 BGR card crops.

No order amounts, pairs or recordings are included in the distribution.
"""
from pathlib import Path
import json

import cv2 as cv
import numpy as np

from .reader import components, rate_parts, SIDES, STATUS, VERSION, gray


def build(
    examples, empty_counter, dest, *, ratios=(), double=None, single_counter=None
):
    """examples yields (crop, status label, two term strings, two badge labels).

    Badge labels are (currency, text, per-glyph pixel advances) or None. The
    reviewer marks boundaries because light icon highlights can touch digits.
    """
    pack = {"version": VERSION, "empty": gray(empty_counter)}
    if single_counter is not None:
        pack["single"] = gray(single_counter)
    if double is not None:
        pack["double"] = gray(double)
    for i, (card, text) in enumerate(ratios):
        parts = rate_parts(gray(card))
        digits = [d for d in text if d.isdigit()]
        if (
            len(parts) != len(digits)
            or "".join(s + d for (s, _), d in zip(parts, digits)) != text
        ):
            raise ValueError(f"Review ratio in example {i}")
        for j, ((_, glyph), digit) in enumerate(zip(parts, digits)):
            pack[f"rate:{digit}:{i}:{j}"] = glyph
    for i, (card, label, terms, badges) in enumerate(examples):
        if card.shape != (102, 330, 3) or label not in STATUS:
            raise ValueError("Invalid card control")
        g = gray(card)
        pack.setdefault(label, g[84:99, 95:236])
        if label == "listed":
            pack.setdefault("arrow", g[27:46, 155:175])
            pack.setdefault("buy", g[2:17, 9:55])
            pack.setdefault("sell", g[2:17, 275:322])
        for side, (cx, left) in enumerate(SIDES):
            if terms[side]:
                parts = components(g, cx)
                if not parts or len(parts) != len(terms[side]):
                    raise ValueError(
                        f"Review centre glyphs in example {i}, side {side}"
                    )
                for j, (digit, (_, glyph)) in enumerate(zip(terms[side], parts)):
                    pack[f"term:{digit}:{i}:{side}:{j}"] = glyph
            if not badges[side]:
                continue
            name, text, advances = badges[side]
            if len(text) != len(advances) or not text.isdecimal():
                raise ValueError("Check badge segmentation")
            strip = card[25:42, left : left + 50]
            x = 0
            for j, (digit, width) in enumerate(zip(text, advances)):
                if not 4 <= width <= 13:
                    raise ValueError("Invalid advance")
                pack[f"digit:{digit}:{i}:{side}:{j}"] = gray(strip[:, x : x + width])
                x += width
            # Only the clean tail beyond the glyphs. Used to veto truncated
            # numbers, never to select a quantity.
            pack[f"tail:{name}:{i}:{side}"] = strip[:, x:].copy()
    for key in (*STATUS, "buy", "sell", "arrow"):
        if key not in pack:
            raise ValueError("Missing " + key)
    np.savez_compressed(dest, **pack)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.manifest.read_text(encoding="utf-8-sig"))

    def load(name):
        return cv.imread(str(args.manifest.parent / name))

    build(
        ((load(x["file"]), x["label"], x["terms"], x["badges"]) for x in data["cards"]),
        load(data["empty"]),
        args.output,
        ratios=((load(k), v) for k, v in data.get("ratios", {}).items()),
        double=load(data["double"]) if "double" in data else None,
        single_counter=load(data["single"]) if "single" in data else None,
    )


if __name__ == "__main__":
    main()
