"""Build count-free print witnesses OFFLINE from independently reviewed controls.

Call propose() with native controls only. Never use a current hold, prediction,
regression target, live calibration proposal or quantity-shadow evaluation set.
Changes require separate review, negative replays and a new pin.
"""
from collections import defaultdict

import stack_guard
import stack_proof as proof


def propose(samples):
    groups = defaultdict(dict)
    for panel, name, value, tile in samples:
        marks = stack_guard._print(tile)
        read = stack_guard.text(tile, marks)
        if (not read or int(read[0]) != value or not name or
                panel not in ("tab", "bag") or read[3]+2 > proof.LAST):
            continue
        key = (panel, name, proof.body(tile))
        groups[key].setdefault(value, (read, marks, tile))
    result = {}
    for (panel, name, body), examples in sorted(groups.items()):
        if len(examples) < 2:
            continue
        controls = sorted(examples.values(), key=lambda item: item[0][3])
        (_, _, line, first_end), _, first = controls[0]
        # A second, different quantity must actually expose the suffix.
        # Beyond the outline its shadow can occupy one extra column. Count
        # that column only if it also agrees byte for byte with the shorter
        # control, starting no earlier than the latter's full safety margin.
        second, _, other = controls[1]
        start = second[3]+2
        # Even one earlier exposed strip can veto a false short prefix.
        # It is insufficient to authorize a new count on its own.
        veto = first_end+2
        if start > veto and proof.seal(first, start-1) == proof.seal(other, start-1):
            start -= 1
        glints = 0
        placements = set()
        for (_, x, y, right), marks, tile in controls:
            # Exact agreement on mutually visible art. Different renderings
            # cannot contribute fragments to a common witness.
            # Integer rounding can move the text while leaving the sprite
            # registered. Keep complete (column, baseline) pairs so a
            # shifted baseline cannot authorize an unseen combination.
            if y != line:
                line = None
            if (proof.rails(first) != proof.rails(tile)
                    or proof.seal(first, right+2) != proof.seal(tile, right+2)):
                break
            placements.add((x, y))
            glints |= proof.glints(tile, marks, proof.LAST)
        else:
            group = dict(
                rails=proof.rails(first), origins=sorted({x for x, _ in placements}), line=line,
                start=start, glints=format(glints, "x"),
                veto=veto, suffix=[proof.seal(first, x) for x in range(veto, proof.LAST+1)])
            if line is None and panel == "bag":
                group["placements"] = [list(pair) for pair in sorted(placements)]
            # The body key ends one row before the full inventory badge.
            # Only a separately reviewed complete badge may enable a retry
            # on a family where concealing a stem changes the denomination.
            if panel == "bag" and proof.needs_badge(name):
                badge = proof.badge_seal(first, name)
                if badge and all(proof.badge_seal(t, name) == badge for _, _, t in controls):
                    group["badge"] = badge
            result.setdefault(panel, {}).setdefault(name, {})[body] = group
    return result
