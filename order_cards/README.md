# Passive currency exchange cards

Passive reader for the English personal order grid. The merchant child supplies
the existing guarded pixels. Capture has no game inputs, OBS dependency,
order identity, financial claims or wallet authority.

## GUI handoff for the order editor

The same guarded sample feeds the [editor reader](editor.py) in the session
worker. A separate publisher keeps only the latest pending editor view. Install the private `editor.npz` alongside
`controls.npz`. The reader only sees the visible pixels. Opportunity selection,
manual edits, comparison and presentation remain with the GUI.

On each refresh use the active league directory and the current **gold
recorder session ID**. The scanner and merchant run IDs are different.

```python
from order_cards.editor_feed import check_args
from execution_options import editor_check

args = check_args(profile, gold_session)
comparison = editor_check(expected_leg, **args) if args else None
```

Clear any previous comparison when the result is absent or the intended leg
changes. Poll off the UI thread roughly every 100–200 ms while displaying
an editor check. Expire a displayed result even if polling fails. Do not
persist this as a posting or auto-advance a trade. A comparison says what
matched at capture time. The player can change the fields at any instant.

For diagnostics, `editor_feed.latest(profile, gold_session)` reads the one
private, atomically replaced `editor-latest.json`. Missing, future, expired
(over 850 ms) and wrong-session readings return None. Each observed
`exchange-editor/1` row has UTC `at`, calculated `age_ms`, layout, source
panel box and digest, calibration fingerprint, `observed`, `fields`, `state`,
`visible`, `highlighted`, `ready` and any preceding gap. An invalidation row
has only session, schema, timestamp, age, reason in `state` and readiness
and visibility flags. Scores are template similarities. Treat null values
and the field's `reason` as unknown. Avoid displaying a partial match.

* I Have is `give` and `offered`. I Want is `take` and `requested`. The coin
  and grouped fee digits are read independently. The market line provides
  the literal `fields.market.value` in left-to-right order and the optional
  exact fraction string `displayed_rate` in requested units per offered unit.
  A missing or changing quote yields no price comparison. The center line
  between the amounts is excluded.
* Only `stable` rows with a highlighted order button and matching complete
  terms spanning at least 400 ms are eligible. Until then, expect
  `changing`. Empty, incomplete, red, inactive, covered or ambiguous
  readings never authorize a check. Hiding or losing focus, a gap, a
  layout change or an interruption breaks confirmation. Committed historical
  panels recovered after a restart never enter the live feed.
* The supported currency set is the private editor calibration. Both
  artwork and text must agree. Picker search results and wallet holdings
  cannot supply missing identities. Calibrate new identities from selected
  slots on both sides and test lookalike names and shared artwork separately.

See `exchange.editor` and `timings.exchange_editor` in merchant health.
Check frames, confirmed frames, time, errors and fault independently of
card counts. A missing editor pack disables comparison only. Run
`python -B -m unittest test_order_editor test_order_capture test_activity`.
Set `ORDER_EDITOR_REPLAY_DIR` to a local private replay set to include
reviewed fields, direction and complete terms.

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
after expiry or omission. Use packet `digest` for a panel or `card_digest` for a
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

The target is 2 Hz. A changed, freshly populated editor can start a 2.5 second
burst at up to 4 Hz before a card exists. A card change alone can start a
one second burst. These share a cooldown of three or two seconds respectively.
The observer backs off when two panels are queued. Actual cadence depends on
recorder ticks and capture latency. A fast fill may first appear as completed.
No exchange pixels are requested during ordinary play. Unavailable views,
missed intervals, queue pressure and recognition failures are gaps.

The recognizer drains the three-slot sampler independently of one ordered
SQLite writer. Recognition can overlap the writer's full-panel checkpoint.
Only the writer assigns a durable sequence and publishes a committed packet.
A pending database row always has a committed panel for recovery. A later
launch recovers these rows before appending events. Changed calibration or
damaged pixels produce an explicit gap. Every restart marks discontinuity.

The volatile FIFO holds up to 128 records, 2 MiB of encoded packet bodies
and 8 MiB of images. The sampler, active processing, metadata, delta base
and codec buffers use additional memory. When a full panel cannot fit, the
recognizer keeps individual tiles where possible. The writer commits the
reading and any retained proofs together without an intermediate pending
row. Check `image_omissions(path, seq)` for at-write exceptions. Later
retention expiry is separate. If the packet budget fills, backpressure
returns to the sampler and missed checks are marked as gaps.

In exchange health, `persistence.recognized` includes processed failures.
`pending` includes the active writer head. `volatile` counts accepted
samples with neither a raw checkpoint nor a committed result. A hard exit
can lose these, including work still queued after a shutdown timeout.
`committed_through` dates the latest committed result by original capture
time, including explicit recognition gaps. `oldest_ms` and `max_lag_ms`
measure time from admission to the writer FIFO. They exclude earlier sampler
delay. Consumers must still read the committed sequence through `read_events`
and preserve any unresolved boundary. A database reader alone cannot see
outstanding RAM work during a blocked first commit.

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
(shifted by 333 or 334 for centered), y 156–920 at 1080p. For 1440p round each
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
  With that reduced remainder and an unreadable buying badge, the status
  stays `listed`, `remaining` retains the visible amount and `collectible`
  stays null. The `buy_badge` reason marks incomplete evidence. A visible
  zero in that position keeps the `inconsistent_listing` review flag.
  A `listed` status alone cannot establish that an order is untouched.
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

### Native recognition and offline controls

The card reader uses the original BGR tile for Roman strokes and printed
digits alongside the reduced card. Keep the reduced pixels from the whole
panel when saving a test case. Resizing a detached card can shift the
badge edges. Family art alone cannot identify a tier. An impossible
same-currency pair clears both identities and retains the uncertainty reason.
The editor can verify a tier using the shared selected-field lettering and
the independent family icon. Its values never fill missing card fields.
An editor reading may change before a post or never result in a post.

The inventory gold crop has its own exact compact font check. It still
requires the coin, yellow text, a single consistent scale, correct grouping,
alignment and the existing repeated balance confirmation. Changed rejected
numbers are eligible for the bounded gold evidence ring. The shared reader
and journal schemas have not changed.

Run `python -B -m unittest test_order_cards test_order_capture test_passive_exchange` for offline
tests. To include a private reviewed case, set `ORDER_CARD_REGRESSION` to
the absolute recognition JSON path and `ORDER_CARD_CONTROLS` to the pack.
Treat calibration-neighbor tests as regression checks only.
For a native private replay, set `PRIVATE_CARD_REPLAY` to the directory
containing the card, header and wallet manifests and `ORDER_CARD_CONTROLS`
to the matching card pack with its editor pack alongside.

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
