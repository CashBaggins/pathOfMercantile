"""Propose artwork guards offline from reviewed calibration tiles only.

Run python stack_guard_review.py <reviewed-directory>. Output goes to stdout.
Never read the diagnostic ring, wallet, regression set or shadow cohort here.
Nothing is installed. Independently replay damage controls before registration.
"""
from collections import defaultdict
import json
from pathlib import Path

import currency_tab
import currency_validation
import stack_guard


def propose(samples):
    """Require two different readings with the same independently visible art."""
    candidates = defaultdict(list)
    for panel, name, value, tile in samples:
        parsed = stack_guard.text(tile)
        if not parsed or int(parsed[0]) != value:
            continue
        ref = stack_guard.reference(tile)
        candidates[panel, name, ref["body"]].append((value, ref))
    for (panel, name, _), examples in sorted(candidates.items()):
        if len({value for value, _ in examples}) < 2:
            continue
        # One complete record, never a mosaic. Every second view must
        # independently corroborate all columns exposed in both views.
        _, first = min(examples, key=lambda pair: pair[1]["start"])
        if all(other["left"] == first["left"] and other["prefix"] == first["prefix"]
               and first["suffix"][other["start"]-first["start"]:] == other["suffix"]
               and len(other["suffix"]) >= 12 for _, other in examples):
            yield dict(panel=panel, item=name, profile=first)


def reviewed(folder):
    labels = json.loads((folder / "labels.json").read_bytes())
    if len(labels) > currency_validation.MAX_REVIEWED:
        raise ValueError("Reviewed sample budget exceeded")
    reader = currency_tab.Reader()
    for filename, label in labels.items():
        if label["role"] != "calibration" or not label["value"]:
            continue
        expected = label["value"]
        if (isinstance(expected, bool) or not isinstance(expected, int)
                or expected < 1 or label["item"] not in reader.tracked):
            raise ValueError("Invalid reviewed stack")
        if Path(filename).name != filename or not filename.endswith(".png"):
            raise ValueError("Unexpected sample name")
        _, meta, tile = currency_validation._load(folder / filename, label["sha256"])
        item, value, issue = currency_validation._replay(reader, meta, tile)
        # Include quantity-only abstentions. Identity must already be
        # established. propose() separately proves the reviewed print.
        if item != label["item"] or (value, issue) not in ((expected, None), (None, "digits")):
            continue
        if meta["source"] == "bag" and expected > currency_tab.stack_marks.LIMITS[item]:
            continue
        yield meta["source"], item, expected, tile


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviewed_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(list(propose(reviewed(args.reviewed_directory))), indent=2))
