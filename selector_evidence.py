"""Optional passive exchange label collection. Never clicks or changes the registry."""
import argparse
from hashlib import sha256
from pathlib import Path
import time

import numpy as np
from PIL import Image, PngImagePlugin

from exchange_labels import BOTTOM, COLUMNS, HAVE, TOP, picker_side


def sample(picker):
    """Retain native text strips only, with no icons, balances or search box."""
    if not picker:
        return None
    side = picker_side(picker.frame)
    if side is None:
        return None
    strips = []
    for x in COLUMNS:
        left = (x - 1) // 3 * 4
        strips.append(np.asarray(picker.frame.crop(
            (left, TOP * 4 // 3, left + 236, BOTTOM * 4 // 3)).convert("L")))
    state = "all" if picker.all_selected else "other"
    return make_page(side, state, np.hstack(strips))


def make_page(side, state, image):
    # Quantize just for the digest, preserve the original grayscale for review.
    digest = sha256((image > 160).tobytes()).hexdigest()[:20]
    prefix = "have" if side == HAVE else "want"
    return f"{prefix}-{state}-{digest}.png", image


def save(folder, page, *, stamp=None, layout=None):
    name, pixels = page
    folder.mkdir(exist_ok=True, parents=True)
    metadata = PngImagePlugin.PngInfo()
    if stamp and layout:
        metadata.add_text("at_utc", stamp)
        metadata.add_text("layout", layout)
    try:
        with (folder / name).open("xb") as out:
            Image.fromarray(pixels).save(out, format="PNG", pnginfo=metadata, compress_level=1)
    except FileExistsError:
        return False
    return True


def observe(folder, seconds=180, limit=48):
    import game_gui_navigator as nav

    print(f"Reading focused picker labels only for up to {seconds}s. Ctrl+C stops. {folder}")
    previous = None
    seen = set()
    saved = 0
    end = time.monotonic() + seconds
    while time.monotonic() < end and saved < limit:
        time.sleep(.35)
        page = None
        if nav.game_is_focused():
            picker = nav._picker_frame()
            if picker and nav.game_is_focused():
                page = sample(picker)
        key = page[0] if page else None
        # Give transitions and tooltip fades time to settle.
        if key and key == previous and key not in seen:
            seen.add(key)
            if save(folder, page):
                saved += 1
                print(f"Saved {saved} · {key}", flush=True)
        previous = key
    print(f"Finished with {saved} new pages. No selector settings changed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=Path("D:/MercantilePrivate/selector-review"))
    args = parser.parse_args()
    try:
        observe(args.folder)
    except KeyboardInterrupt:
        print("Collection stopped.")
