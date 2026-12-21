# Passive currency exchange cards

Passive reader for the English personal order grid. The merchant child supplies
the existing guarded pixels. Capture has no game inputs, OBS dependency,
order identity, financial claims or wallet authority.

## Trade Tracking handoff

Use this read-only API from the journal consumer. No exchange folder or
database is needed on the consumer side until the first producer startup.

```python
from order_cards.archive import spool_path, read_events, read_pixels
path = spool_path(profile)  # profile is the league directory
if path.is_file():
    rows = read_events(path, after=last_committed_seq, limit=256)
```

The live path on the checkout drive is
`Mercantile-private/<league>/exchange/observations.sqlite3`. Alternate
test profiles resolve to their own `live/exchange-capture` folder. The
spool is SQLite WAL. Read with the API, never copy the main file alone.
An absent or starting producer may have no table yet. Retry a busy reader.

Each row has `seq`, `session` (gold recorder ID), `at` (UTC ISO text),
`kind` and `packet`. For kind `panel`, pass the entire packet unchanged to
`execution_sources.import_panel(journal, attempt_ids, packet)`, including
empty, partial and repeated observations. For kind `gap`, the packet itself
is a standalone gap with `start`, `stop`, `reason` and optional diagnostics.
Preserve these separately, alongside any gaps inside a panel packet.
The stable sequence increases across restarts and recorder sessions.
Persist a per-spool cursor only after durable import or private staging
of unlinked evidence. Start at 0. A jump past the next sequence means
expired coverage. Reading stops at a pending decode until it is recovered.
Keep pending attempts across sessions. A new observer run breaks continuity.

`read_pixels(path, digest)` returns verified native BGR pixels or None
after expiry. Use packet `digest` for a panel or `card_digest` for a
changed card. Archive proofs needed for longer investigations independently.
There is no implied lifecycle event on a missing image, gap or empty panel.

## Worker boundary

The normal `python .\session.py start` launch starts the below-normal-priority
[merchant child](../merchant_capture/runtime.py). It runs the merchant probe
first. A confirmed or tentative exchange heading permits the [observer](capture.py)
to call the existing [sampler](../execution_capture.py) with that same guarded
capture callback. Every capture must pass process, focus, client geometry,
origin and coverage checks. Both layouts require the title in the same pixels
as the order grid. A rejected capture cannot authorize a guessed crop.

The target is 2 Hz, briefly up to 4 Hz for one second after the reader sees
a change in terms, label, position or counters. Bursts start at most once
per two seconds. Actual cadence depends on recorder ticks and capture latency.
No exchange pixels are requested during ordinary play. Unavailable views,
missed intervals, queue pressure and recognition failures are gaps.

One background consumer takes at most three queued panels in FIFO order.
It commits native pixels before decoding, preserves the original readings
and records the final pending gap on shutdown. A later launch recovers
committed pending frames before appending the new session. Changed calibration
or damaged pixels cause an explicit gap. An abrupt exit can lose uncommitted
work. Every restart marks discontinuity even for a resumed gold session.

The private database keeps the most recent 60,000 events. Compressed image
budgets are 512 MiB for panels and 128 MiB for changed card proofs. SQLite
pages, event JSON, indexes and WAL are additional. Identical crops share
storage. Lossless differences reference one protected base, never a chain.
Zstandard is preferred. New captures can use zlib if unavailable. Keep
Zstandard installed to reopen earlier Zstandard proofs. Crop expiry does
not erase a reading. The observer never requires an alert or journal.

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

Use an access-restricted private folder. Provision reviewed `controls.npz`
beside the exchange database before starting a session. Keep the original
control manifest and calibration fingerprints with private regression data.
The glyph bank can include multiple examples per digit on different currency
backgrounds. Add reviewed examples to the manifest and rebuild. Keep alternate
timestamps and independent recordings for validation. Do not fill missing
digits from the editor, forecast or adjacent cards.

Check `exchange` in the merchant [health report](../merchant_capture/README.md).
After opening the exchange, `accepted`, `saved`, `decoded` and `last_decode`
should advance. A verified empty view counts separately from `unresolved`.
`partial` includes terminal ambiguity. `gaps_only`, `degraded`, `unresolved`,
`stalled` or `failed` warrant checking `last_failure`, `fault`, queue
high-water mark, drops and decode errors. `waiting_for_exchange` before
opening and `away` after leaving are normal. Check the enclosing session
and timestamp to rule out a stale report.

Run `python -B -m unittest test_order_cards test_order_capture` for offline
tests. To include a private reviewed case, set `ORDER_CARD_REGRESSION` to
the absolute recognition JSON path and `ORDER_CARD_CONTROLS` to the pack.
Treat calibration-neighbor tests as regression checks only.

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
fields. Verify native 1440p captures and independent multi-order cases
before treating replay performance as representative of live play.
