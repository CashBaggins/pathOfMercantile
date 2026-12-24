"""Optional offline replay of native currency tiles. No live OCR or writes."""
import io

import area_evidence
import area_recovery


def replay(folder, session, start, states, moves, anchors, diagnostics=None):
    """Recheck only rejected count bands. Keep original acceptance separate."""
    import numpy as np
    from PIL import Image
    import currency_tab

    reader = currency_tab.Reader()

    def reread(data, meta):
        name = meta.get("item")
        pos = tuple(meta.get("origin", ()))
        bag = meta.get("source") == "bag"
        if not name or not (
            pos in currency_tab.BAG
            if bag
            else meta.get("source") == "tab" and currency_tab.FIXED.get(name) == pos
        ):
            return meta
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            actual, n, issue, score = reader.read_slot(
                np.asarray(image), pos, None if bag else name, bag=bag
            )
        if issue or name != actual or not n:
            return meta
        return dict(meta, reason=None, value=n, icon_score=score, reread=True)

    original = area_recovery.lookup(folder, session, start, anchors)
    # The old first-sighting path and archived identity use only original
    # reads. Supply the replay to the separate location reconstruction.
    ring = folder / "live" / "capture-evidence" / "currency"
    through = max((event[0] for event in anchors if event[1] is not None), default=start)
    samples = area_recovery._scan(ring, session, start, through, reread=reread)
    corrected = [meta for _, meta in samples if meta.get("reread")]
    original.samples = lambda: samples
    return area_evidence.classify(
        states, moves, anchors, recovery=original, diagnostics=diagnostics
    ), corrected
