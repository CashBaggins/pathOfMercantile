# Passive currency exchange cards

Offline reader for the English personal order grid. Nothing in this package
starts a service, accesses a window, reads OBS, chooses an order ID or updates
a wallet. It needs a reviewed local calibration pack. Keep the pack, crops,
manifests and journal outside the checkout.

## Worker boundary

Use one reader per consumer. The exchange sampler owns the foreground, geometry,
title and queue checks. The consumer must preserve each accepted sample before
decoding and record a gap on loss, invalid input, shutdown or reader failure.
Never bypass a failed sampler check with a guessed crop. The sampler and
execution journal belong to the trade tracking code.

```python
from order_cards import Reader
from execution_sources import import_panel

reader = Reader(private_control_path)
# On the background consumer, after preserving a guarded packet
packet = reader.read(sample, session=recorder_session)
import_panel(journal, relevant_attempt_ids, packet)
```

Keep evidence even when there are no known attempts. The current journal
adapter can link observations only when given attempt IDs. Retain unlinked
packets and replay them when appropriate. A passive producer must never
depend on an alert, a manual trade entry or a recording. During integration,
reuse the existing merchant child's guarded capture callback. Keep exchange
work off the gold thread and out of the merchant earnings tables. Enforce
bounded private retention and drain the sampler's final gap on shutdown.

The sampler supplies a timezone-aware `at`, optional `gap`, `layout`
(`inventory` or `centered`), native client `xywh`, SHA-256 `digest`
and a contiguous BGR `pixels` array. The canonical crop spans x 244–1002
(shifted by 334 for centered), y 156–920 at 1080p. For 1440p round each
edge separately after scaling by 4/3. Unsupported geometry, naive timestamps
and mismatched hashes raise ValueError. Use `decode` on isolated card crops
only for calibration or field tests. It cannot establish panel visibility.

## Reading order-card/1

Every packet carries the frame reference, timestamp, session, layout, cards
and gaps. Preserve it intact, including packets without readable cards.

* Each card carries a grid-relative reference-space position, a native client
  box, frame and card digests, and a calibration hash. Hash the native BGR
  tile in row-major order. Identical cards in two places produce two readings.
  Neither position nor digest proves which order it was.
* `take` and `requested` come from Buying and the left centre quantity.
  `give` and `offered` come from Selling and the right centre quantity.
  `requested_per_offered` is their quotient. Preserve the integers for exact
  comparisons. The separate `completed_ratio_text` requires a completed
  label, double-arrow marker, digits and punctuation. It can differ from
  the original terms. The scales quote and the editor are excluded.
* `label` is the visible listed, completed or cancelled caption. `status`
  additionally distinguishes a partial listing with a positive buying badge
  and a selling badge strictly between zero and the original offer.
  `buy_badge` (`collectible`) and `sell_badge` are amounts currently shown.
  They can change after withdrawals. No cumulative fill, return, collection,
  fee or net proceeds are inferred.
* A completed card can show a positive selling badge or reduced proceeds.
  Preserve the literal counters and `terminal_counters` for review. In
  particular a residual is never forced to zero. A vanished card provides
  no evidence of a terminal event.
* Missing fields are null. Field scores are similarity measures, not
  probabilities. `ambiguous`, `occluded`, `field_visibility`, `reasons`
  and `gaps` travel with the reading. A verified zero-slot counter differs
  from missing pixels. Only zero and one have calibrated counter controls.
  Multiple cards still decode independently with an unverified total.
* First and last seen times on each raw reading refer to that sample.
  `order_cards.spans.sightings(packets)` optionally summarizes consecutive
  identical tiles in the same position and session. An interruption, time
  jump, hidden field or changed tile breaks the run. These are observation
  bounds, never posting times, order identities or evidence of continuous
  visibility.

## Calibration and tests

Run `python -m unittest test_order_cards` for synthetic tests. Run
`python -m order_cards.calibrate MANIFEST OUTPUT.npz` to build private
controls. The JSON paths are relative to the manifest. A synthetic example
of one entry follows. Supply clear examples of all three labels, representative
glyphs and the exact currency names used by the existing icon catalog.

```json
{
  "empty": "counter-empty.png",
  "single": "counter-single.png",
  "double": "completion-marker.png",
  "ratios": {"complete.png": "2.4:1"},
  "cards": [
    {"file":"open.png", "label":"listed", "terms":["24","10"],
     "badges":[["Currency A","0",[10]],["Currency B","10",[6,10]]]}
  ]
}
```

Use 330 × 102 reference-space cards. The empty and single controls are
27 × 19 crops at (714,166) in the exchange crop. The optional completion
marker is 15 × 14 around the double arrow in the second ratio field.
The two badge strips begin at card (11,25) and (268,25). Mark each digit's
advance in pixels, including spacing. Use null for an unused badge or term.
The builder extracts isolated glyphs and the clear strip following the
counter. A missing or mismatched tail prevents accepting a truncated badge.
A catalog icon match alone does not establish quantity coverage.

Keep calibration separate from evaluation. Test unseen currencies, changed
numbers, cursor coverage, tooltips, repeated frames, multiple positions and
returns after long gaps. Score rejected panels separately from unreadable
fields. Native 1440p captures and real multi-order cases remain necessary
before relying on this reader for live evidence.
