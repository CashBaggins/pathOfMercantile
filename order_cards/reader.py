"""Decode only the personal-order grid in an execution_capture.crops sample."""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import cv2 as cv
import numpy as np
from . import native

VERSION = "order-card/1"
SIDES = ((116, 11), (210, 268))  # term centre and badge origin
STATUS = ("listed", "completed", "cancelled")
COUNTER = (714, 166, 27, 19)


def validate_crop(sample):
    """Shared geometry and integrity checks before interpreting either panel."""
    from activity_reader import EXCHANGE_CENTER

    layout = sample["layout"]
    if layout not in ("inventory", "centered"):
        raise ValueError("Invalid execution crop")
    _, _, w, h = sample["xywh"]
    pixels = sample["pixels"]
    if pixels.dtype != np.uint8 or pixels.shape != (h, w, 3):
        raise ValueError("Invalid execution crop")
    scale = 1 if h == 764 else 4 / 3
    for dx in (0,) if layout == "inventory" else EXCHANGE_CENTER:
        x0 = round((244 + dx) * scale)
        y0 = round(156 * scale)
        box = (x0, y0, round((1002 + dx) * scale) - x0, round(920 * scale) - y0)
        if tuple(sample["xywh"]) == box:
            break
    else:
        raise ValueError("Unknown geometry")
    digest = sha256(np.ascontiguousarray(pixels)).hexdigest()
    if sample["digest"] != digest:
        raise ValueError("Execution crop digest mismatch")
    return digest


def gray(bgr):
    return cv.cvtColor(bgr, cv.COLOR_BGR2GRAY)


def similarity(a, b):
    return float(cv.matchTemplate(a, b, cv.TM_CCOEFF_NORMED)[0, 0])


def components(g, cx):
    """All centre strokes must form one centred, closely spaced number."""
    patch = g[26:47, cx - 32 : cx + 33]
    # The completed-card animation brightens the parchment behind the type.
    cutoff = max(220, min(236, np.median(patch) + 41))
    mask = (patch >= cutoff).astype(np.uint8)
    mask[:2] = 0  # top bevel can flash white
    n, _, stats, _ = cv.connectedComponentsWithStats(mask)
    boxes = []
    for x, y, w, h, area in sorted(stats[1:n], key=lambda row: row[0]):
        if area < 5:
            continue
        # Downsampling can detach the lower bowl of a digit. Merge only
        # overlapping horizontal extents, never bridge adjacent numbers.
        if boxes and x < boxes[-1][2]:
            x0, y0, x1, y1 = boxes.pop()
            boxes.append((x0, min(y, y0), max(x + w, x1), max(y + h, y1)))
        else:
            boxes.append((x, y, x + w, y + h))
    result = []
    for x, y, right, bottom in boxes:
        w, h = right - x, bottom - y
        if not (2 <= w <= 11 and 9 <= h <= 16 and 2 <= y <= 6):
            return []
        if result and not 0 <= x - sum(result[-1][0]) <= 5:
            return []
        glyph = patch[:, x : x + w]
        result.append(((int(x), int(w)), glyph))
    if result and abs((result[0][0][0] + sum(result[-1][0])) / 2 - 32) > 2:
        return []
    return result


def normalize(a):
    z = a.astype(np.float32).reshape(len(a), -1)
    z -= z.mean(axis=1, keepdims=True)
    return z / np.maximum(np.linalg.norm(z, axis=1, keepdims=True), 1e-6)


def best(scores, minimum, margin):
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if not ranked:
        return None, 0.0
    name, score = ranked[0]
    if score < minimum or len(ranked) > 1 and score - ranked[1][1] < margin:
        return None, score
    return name, score


def rate_parts(g):
    """Small second line, only after a double arrow, never the scales icon.

    Return the visible punctuation separately. A missing decimal or colon is
    not permission to concatenate digits.
    """
    stats = cv.connectedComponentsWithStats((g[60:76, 194:250] >= 203).astype("uint8"))[
        2
    ][1:]
    boxes = sorted(
        (x + 194, w) for x, y, w, h, _ in stats if h >= 8 and w <= 9 and x >= 5
    )
    if len(boxes) < 2 or not 220 <= ((boxes[0][0] + sum(boxes[-1])) / 2) <= 225:
        return []
    out = []
    for i, (x, w) in enumerate(boxes):
        separator = ""
        if i:
            left = sum(boxes[i - 1])
            space = x - left
            if space >= 11:
                mark = g[65:73, left + 3 : x - 3]
                if space > 16 or min(mark[:4].max(), mark[5:].max()) < 177:
                    return []
                separator = ":"
            elif space >= 4:
                if space > 6 or g[70:73, left:x].max() < 177:
                    return []
                separator = "."
            elif space > 2 or space < 0:
                return []
        out.append((separator, g[60:76, x : x + w]))
    return out


def classify(glyph, bank):
    scores = {}
    for d, refs in bank.items():
        for ref in refs:
            diff = abs(glyph.shape[1] - ref.shape[1])
            if diff <= 2:
                s = (
                    similarity(glyph, cv.resize(ref, (glyph.shape[1], len(ref))))
                    - 0.03 * diff
                )
                scores[d] = max(scores.get(d, -1), s)
    return best(scores, 0.76, 0.035)


class Icons:
    """Rank the wallet's art by shape. Zero badges can desaturate the icon."""

    def __init__(self, sprites):
        self.names = list(sprites)
        self.crystals = {k: v for k, v in sprites.items() if "Essence of " in k}
        self.sprites = {
            k: cv.cvtColor(v, cv.COLOR_RGB2GRAY)
            for k, v in sprites.items()
            if k in native.FAMILIES
        }
        self.core = normalize(
            np.stack(
                [cv.cvtColor(v, cv.COLOR_RGB2GRAY)[:, :39] for v in sprites.values()]
            )
        )
        self.bank = normalize(
            np.stack(
                [
                    cv.resize(
                        cv.cvtColor(a, cv.COLOR_RGB2GRAY),
                        (41, 27),
                        interpolation=cv.INTER_AREA,
                    )
                    for a in sprites.values()
                ]
            )
        )

    def native_family(self, tile, left):
        # The Roman numeral covers the lower right of the normal template.
        # Rank all identities again on the unbadged region, grey or coloured.
        g = gray(tile[33:101, left : left + 68])
        views = normalize(
            np.stack(
                [g[y : y + 35, x : x + 39] for x in (6, 7, 8) for y in (22, 23, 24, 25)]
            )
        )
        scores = np.einsum("ij,kj->ik", self.core, views).max(axis=1)
        return best(dict(zip(self.names, map(float, scores))), 0.80, 0.12)

    def native_crystal(self, tile, left):
        """Resolve colour variants only on a fully coloured native face.

        A grey zero-count face cannot distinguish crystals sharing a shape.
        Keep one registration below the badge for structure and all hues.
        """
        patch = tile[58:93, left+8:left+61]
        if not self.crystals or patch.shape != (35, 53, 3):
            return None, 0.0
        shape = normalize(gray(patch)[None, :, :39])[0]
        scores = np.einsum("ij,j->i", self.core, shape)
        i = int(scores.argmax())
        name = self.names[i]
        if name not in self.crystals or scores[i] < .89 or any(
            scores[i] - s < .12 and k not in self.crystals
            for s, k in zip(scores, self.names)
        ):
            return None, 0.0

        def hue(rgb):
            smooth = cv.GaussianBlur(rgb, (5, 5), 1).astype(np.float32)
            return smooth - smooth.mean(axis=2, keepdims=True)

        rgb = cv.cvtColor(patch, cv.COLOR_BGR2RGB)
        col = hue(rgb)
        ref = self.crystals[name]
        if (cv.norm(col) < .7 * cv.norm(hue(ref))
                or cv.matchTemplate(rgb, ref, cv.TM_CCOEFF_NORMED)[0, 0] < .80):
            return None, 0.0
        hues = {
            k: float(cv.matchTemplate(col, hue(v), cv.TM_CCORR_NORMED)[0, 0])
            for k, v in self.crystals.items()
        }
        leader, fit = best(hues, .90, .05)
        if leader != name:
            return None, 0.0
        # Do not let a strong region compensate for a covered or mismatched half.
        for axis in (0, 1):
            for p, q in zip(np.array_split(rgb, 2, axis), np.array_split(ref, 2, axis)):
                if cv.matchTemplate(hue(p), hue(q), cv.TM_CCORR_NORMED)[0, 0] < .89:
                    return None, 0.0
        return name, min(fit, float(scores[i]))

    def read(self, card, left):
        # Below the badge, independent of numeric recognition. Small
        # translations cover both columns and the native-to-reference resize.
        views = np.stack(
            [
                card[y : y + 27, left + x : left + x + 41]
                for y in (42, 43, 44)
                for x in (3, 4, 5, 6)
            ]
        )
        # Avoid starting a BLAS thread pool on the gameplay machine.
        scores = np.einsum("ij,kj->ik", self.bank, normalize(views)).max(axis=1)
        return best(dict(zip(self.names, map(float, scores))), 0.76, 0.09)


class Reader:
    def __init__(self, pack, sprites=None):
        self.calibration = sha256(Path(pack).read_bytes()).hexdigest()
        with np.load(pack, allow_pickle=False) as data:
            if str(data["version"]) != VERSION:
                raise ValueError("Unsupported calibration")
            self.refs = {k: data[k] for k in (*STATUS, "empty", "buy", "sell", "arrow")}
            self.terms, self.digits, self.tails, self.rates = (
                defaultdict(list) for _ in range(4)
            )
            self.double = data.get("double")
            self.single = data.get("single")
            for k in data.files:
                if ":" in k:
                    kind, label, _, _ = k.split(":", 3)
                    {
                        "term": self.terms,
                        "digit": self.digits,
                        "tail": self.tails,
                        "rate": self.rates,
                    }[kind][label].append(data[k])
        if sprites is None:
            from currency_tab import SAMPLES, EXTRAS, SAMPLE_ICONS

            with np.load(SAMPLES, allow_pickle=False) as base, np.load(
                EXTRAS, allow_pickle=False
            ) as extra:
                sprites = {name: base[name] for name in SAMPLE_ICONS}
                sprites.update(extra)
        self.icons = Icons(sprites)
        self._previous = {}

    def term(self, g, cx):
        text, confidence = "", 1.0
        for _, glyph in components(g, cx):
            digit, score = classify(glyph, self.terms)
            if not digit:
                return None, 0.0
            text += digit
            confidence = min(confidence, score)
        return (int(text), confidence) if text and text[0] != "0" else (None, 0.0)

    def displayed_ratio(self, g):
        if self.double is None:
            return None, 0.0
        score = float(
            cv.matchTemplate(g[60:74, 174:205], self.double, cv.TM_CCOEFF_NORMED).max()
        )
        if score < 0.86:
            return None, 0.0
        text = ""
        for sep, glyph in rate_parts(g):
            digit, s = classify(glyph, self.rates)
            if not digit:
                return None, 0.0
            text += sep + digit
            score = min(score, s)
        sides = text.split(":")
        if (
            len(sides) != 2
            or "1" not in sides
            or any(v.count(".") > 1 or v.startswith("0") for v in sides)
        ):
            return None, 0.0
        return text, score

    def badge(self, card, left, currency):
        strip = card[25:42, left : left + 50]
        g = gray(strip)
        x, text, confidence = 0, "", 1.0
        tails = self.tails.get(currency, ())
        while x <= 39 and len(text) < 5:
            matches = {}
            widths = {}
            for d, refs in self.digits.items():
                if text and text[0] == "0":
                    break
                for ref in refs:
                    w = ref.shape[1]
                    # Integer rounding at glyph boundaries can move later
                    # digits by one pixel. Never skip a leading stroke.
                    for shift in (0, -1, 1) if text else (0,):
                        start = x + shift
                        if start + w > 50:
                            continue
                        s = similarity(g[:, start : start + w], ref) - 0.015 * abs(
                            shift
                        )
                        if s > matches.get(d, -1):
                            matches[d], widths[d] = s, w + shift
            digit, score = best(matches, 0.75, 0.04)
            if text and (score < 0.67 or text == "0"):
                break
            if not digit:
                return None, 0.0
            text += digit
            confidence = min(confidence, score)
            x += widths[digit]
        if not text or x > 39:
            return None, 0.0
        # The zero graphic is grey. Colour can veto a zero, never supply it.
        if text == "0" and np.ptp(card[43:70, left : left + 48], axis=2).mean() > 16:
            return None, 0.0

        # A bright missing suffix must not silently shorten a stack. Verify
        # the entire remainder of the count strip against independent art.
        for t in tails:
            width = min(50 - x, t.shape[1])
            if width < 11 or width < 50 - x - 2:
                continue
            error = cv.absdiff(strip[:, -width:], t[:, -width:]).mean(axis=(0, 2))
            if (
                error.mean() < 17
                and np.convolve(error, np.ones(4) / 4, "valid").max() < 32
            ):
                return int(text), confidence
        return None, 0.0

    def locate(self, grid):
        """Two independent landmarks. Position is evidence, never identity."""
        g = gray(grid)
        hits = []
        # Search both columns, including displaced lower rows. Never assume
        # an earlier observation still applies to a particular cell.
        for name, dx, dy in (("arrow", 155, 27), ("buy", 9, 2)):
            for left, right in ((0, 70), (333, 429)):
                strip = g[207 + dy :, left + dx : right + dx + self.refs[name].shape[1]]
                scores = cv.matchTemplate(strip, self.refs[name], cv.TM_CCOEFF_NORMED)
                for _ in range(5):
                    _, s, _, (x, y) = cv.minMaxLoc(scores)
                    if s < 0.78:
                        break
                    scores[max(0, y - 48) : y + 49, :] = -1
                    x, y = left + x, 207 + y
                    if x + 330 > 758 or y + 102 > 764:
                        continue
                    hits.append((s, x, y))
        found = []
        for _, x, y in sorted(hits, reverse=True):
            if any(abs(x - a) < 100 and abs(y - b) < 60 for a, b in found):
                continue
            found.append((x, y))
        return sorted(found, key=lambda p: (p[1], p[0]))

    def decode(self, card, *, tile=None):
        g = gray(card)
        arrow = similarity(g[27:46, 155:175], self.refs["arrow"]) >= 0.75
        buy = similarity(g[2:17, 9:55], self.refs["buy"]) >= 0.73
        sell = similarity(g[2:17, 275:322], self.refs["sell"]) >= 0.73
        label, score = best(
            {k: similarity(g[84:99, 95:236], self.refs[k]) for k in STATUS}, 0.8, 0.09
        )
        if sum((arrow, buy, sell, label is not None)) < 2:
            return None
        # Mask pointer-coloured strokes separately from panel obstruction.
        # Don't allow a high correlation below the badge to clear a covered digit.
        cursor = cv.inRange(card, (105, 0, 118), (255, 93, 255))

        def covered(x, y, w, h):
            return cv.countNonZero(cursor[y : y + h, x : x + w]) >= 12

        visibility = {}
        confidence = {}
        values = {}

        def field(name, value, score, blocked=False):
            values[name] = None if blocked else value
            visibility[name] = (
                "covered" if blocked else ("unreadable" if value is None else "visible")
            )
            confidence[name] = 0.0 if values[name] is None else round(float(score), 4)

        field("label", label, score, covered(95, 83, 141, 17))
        for (cx, left), (key, amount, badge) in zip(
            SIDES,
            (("take", "requested", "buy_badge"), ("give", "offered", "sell_badge")),
        ):
            base, score = self.icons.read(g, left)
            origin = 16 if left == 11 else 358
            if (
                tile is not None
                and self.icons.sprites
                and (not base or base in native.FAMILIES)
            ):
                core, fit = self.icons.native_family(tile, origin)
                if core in native.FAMILIES and base in (None, core):
                    base, score = core, fit
                elif base and core and core != base:
                    base, score = None, 0.0
                elif not base and not core:
                    base, score = self.icons.native_crystal(tile, origin)
            currency = base
            count = self.term(g, cx)
            counter = self.badge(card, left, base)
            if tile is not None:
                currency, score = native.currency(
                    base, score, tile, origin, self.icons.sprites.get(base)
                )
                count = native.resolve_term(tile, round(cx * 4 / 3), count)
                strip = card[25:42, left : left + 50]
                tails = self.tails.get(base, ())
                alt = native.badge(tile, origin, strip, tails, counter) if base else None
                # A complete native print is independent of the item face,
                # Roman mark and status. Keep any known art checks in force.
                if not alt and counter[0] is None:
                    alt = native.outlined_badge(tile, origin, strip, tails)
                if alt:
                    counter = alt if counter[0] in (None, alt[0]) else (None, 0.0)
                elif (
                    base in native.FAMILIES
                    and counter[0] is not None
                    and all(d in native.PROVEN for d in str(counter[0]))
                ):
                    counter = None, 0.0
            elif base in native.FAMILIES and native.reduced_tier_suspect(card, left):
                currency, score = None, 0.0
            field(key, currency, score, covered(left, 41, 50, 32))
            field(amount, *count, blocked=covered(cx - 32, 26, 65, 21))
            field(badge, *counter, blocked=covered(left, 25, 50, 17))

        missing = [k for k, v in values.items() if v is None]
        occluded = not (arrow and buy and sell) or "covered" in visibility.values()
        if occluded:
            missing.append("incomplete_view")
        if values["give"] and values["give"] == values["take"]:
            missing.append("same_currency")
            for key in ("give", "take"):
                field(key, None, 0.0)
                missing.append(key)
        requested, offered = values["requested"], values["offered"]
        received, held = values["buy_badge"], values["sell_badge"]
        # A label is literal UI evidence. A completed card may still
        # show an amount on the selling side. It is not a zero or a refund.
        status = label = values["label"]
        remaining = None
        if label == "listed" and offered and held is not None:
            if 0 < held < offered:
                # A missing buy badge already has its own reason. Keep the
                # literal listing and remainder without inferring a fill.
                if received == 0:
                    missing.append("inconsistent_listing")
                elif received is not None and received > 0:
                    status = "partial"
            elif held != offered or (received is not None and received > 0):
                missing.append("inconsistent_listing")
            remaining = held
        if label == "completed":
            if held == 0:
                remaining = 0
            if held or (requested and received is not None and received < requested):
                missing.append("terminal_counters")
        ratio, match = (
            self.displayed_ratio(g)
            if label == "completed" and not covered(175, 60, 75, 16)
            else (None, 0.0)
        )
        return dict(
            **values,
            status=status,
            remaining=remaining,
            collectible=received,
            completed_ratio_text=ratio,
            completed_ratio_confidence=round(match, 4),
            requested_per_offered=requested / offered
            if offered and requested
            else None,
            occluded=occluded,
            ambiguous=bool(missing),
            reasons=missing,
            visibility="partial" if missing else "visible",
            field_visibility=visibility,
            field_confidence=confidence,
            confidence=min(confidence.values()) if not missing else 0.0,
        )

    def read(self, sample, *, session):
        """Read a guarded Sampler packet. Return facts, never journal claims."""
        if not session:
            raise ValueError("Session required")
        stamp = datetime.fromisoformat(sample["at"])
        if stamp.tzinfo is None:
            raise ValueError("UTC offset required")
        at = stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
        layout = sample["layout"]
        x0, y0, w, h = sample["xywh"]
        pixels = sample["pixels"]
        digest = validate_crop(sample)
        scale = 1 if h == 764 else 4 / 3
        grid = (
            cv.resize(pixels, (758, 764), interpolation=cv.INTER_AREA)
            if scale != 1
            else pixels
        )
        cards = []
        decoded = {}
        gaps = [dict(sample["gap"])] if sample.get("gap") else []
        for x, y in self.locate(grid):
            xx, yy = round(x * w / 758), round(y * h / 764)
            ww, hh = round((x + 330) * w / 758) - xx, round((y + 102) * h / 764) - yy
            box = [x0 + xx, y0 + yy, ww, hh]
            tile = pixels[yy : yy + hh, xx : xx + ww].copy()
            # Native tier marks can change without changing the reduced image.
            part = grid[y : y + 102, x : x + 330]
            key = (sha256(tile).digest(), sha256(np.ascontiguousarray(part)).digest())
            result = decoded.get(key) or self._previous.get(key)
            if result is None:
                result = (
                    self.decode(part, tile=tile) if scale != 1 else self.decode(part)
                )
            if result is None:
                continue
            decoded[key] = result
            data = deepcopy(result)
            slot = f"{x},{y}"
            data.update(
                layout=layout,
                panel="exchange",
                slot=slot,
                xywh=box,
                first_seen_utc=at,
                last_seen_utc=at,
                session=session,
                frame_digest=digest,
                card_digest=sha256(tile).hexdigest(),
                calibration=self.calibration,
            )
            if data["ambiguous"]:
                gaps.append(
                    dict(
                        start=at,
                        stop=at,
                        slot=slot,
                        reason="partial_card",
                        fields=data["reasons"],
                    )
                )
            cards.append(data)
        self._previous = decoded
        x, y, wc, hc = COUNTER
        counter = gray(grid[y : y + hc, x : x + wc])
        empty = similarity(counter, self.refs["empty"]) >= 0.87
        single = self.single is not None and similarity(counter, self.single) >= 0.87
        visible_count = 0 if empty else (1 if single else None)
        if visible_count is None or len(cards) != visible_count:
            # Higher counts and hidden counters cannot certify coverage.
            gaps.append(
                dict(
                    start=at,
                    stop=at,
                    reason="unresolved_grid",
                    found=len(cards),
                    counter=visible_count,
                )
            )
        if visible_count is not None and len(cards) > visible_count:
            for card in cards:
                card["reasons"].append("counter_conflict")
                card.update(ambiguous=True, confidence=0.0, visibility="partial")
        return dict(
            schema=VERSION,
            session=session,
            at=at,
            layout=layout,
            xywh=list(sample["xywh"]),
            digest=digest,
            cards=cards,
            gaps=gaps,
            empty_counter=empty,
            visible_count=visible_count,
        )
