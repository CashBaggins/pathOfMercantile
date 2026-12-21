# Passive merchant observations

This package stages a companion for the existing session recorder. Importing the package has no side effects. Neither startup hook is enabled by this change. The wallet, trade scanner and earnings ledger remain separate consumers or producers.

## Live capture

Enter `merchant_capture.live.companion(private_folder, session.id)` with the existing capture context. Pass the existing guarded rectangle capture function to `poll(time.time(), eligible, panel, capture)` on the recorder tick. Eligibility requires the expected foreground game and 2560 × 1440 client. Pass the recognized panel or the inventory visibility flag as `"inventory"` when the panel is unclassified. Keep polling when ineligible to record unavailable periods. No recording, microphone, keyboard, network request or second launch is involved.

Two 39 × 548 reference strips, scaled to native resolution, trigger a second check of the notification buttons within the text crop. The idle target is two checks per second. Detection temporarily increases the requested cadence. The recorder's actual tick and the game determine the effective rate. A merchant page landmark gates a single desktop copy containing both grids. Only the two panel crops enter the queue. A worker saves lossless pixels and a separate local worker recognizes them. Tesseract runs with one OpenMP thread and lower priority on Windows. Its English TSV output supplies lines with positions. A missing OCR engine produces a gap.

Provision the private control pack with `vision.calibrate` once before integration. This version assumes the tested English UI geometry. It uses the shared currency stack catalog, native glyphs and item art. Keep the pack, observations, exports and recordings outside source control. Confirm the landmarks with actual native samples before promoting a new UI scale or language. Screens can contain unrelated private text even in cropped areas.

The queue holds at most 12 work items. The pixel allowance is 64 MiB per live session, excluding facts, indexes and database overhead. Paired native images use lossless differences against a full reference for up to 15 seconds. Overflow, unsupported foreground, recognition errors and exhausted pixel allowance are evidence gaps. Inputs committed before shutdown remain eligible on startup. An abrupt stop can lose pending in-memory work and the last unflushed quiet interval. The allowance does not delete prior sessions.

## Evidence contract

Use a read-only SQLite connection to `observations.sqlite3`. Filter `input.stream` to `live/<session>` and join `fact.id = input.id`. Input includes UTC Unix seconds, role, metadata and optional image. Fact body is UTF-8 JSON. A missing fact indicates pending work. `Archive.pixels` verifies the stored bytes and restores linked crops. The primary key is immutable. Keep a separate database for replay with changed recognizers.

- `notice` includes each button, row position, pixel digest, possible sale text, parsed fields or uncertainty. Empty rows denote sampled absence. A quiet interval includes `through`. A quiet interval cannot rule out a transient event between polls.
- `balance` includes independent grid controls and identified positions, candidate counts, alternate scores and reasons. `native_bag` requires the full native reader to succeed. `positive_only` records lower bounds during incomplete reads. It never certifies a transfer, a zero or a funding balance. Projected icon matching supports the subset with both art and glyph backgrounds. Unknowns, tiers and overlapping items need review.
- `gap` records unavailable evidence. `panel` records the supplemental worker's negative panel checks.

Use `events.derive(scope, observations, cadence=.5)` on one session and source at a time. Scope carries account, league and session. For read-only previews, recompute after new facts. Only seal a batch after producer shutdown and pending work completion. `Archive.events` adds stream and reader provenance. `Archive.export` writes an immutable, atomic v1 JSONL snapshot. Treat retries of identical evidence as the same observation. Do not concatenate live and recovery streams or different remuxes of the same time period. Select one primary stream, using recovery only for reviewed gaps.

Candidates include id, kind, t, status, proof and evidence. The first proof component identifies an input row. Suffixes distinguish notification row or opening and closing uses. The timestamp is first visible evidence, with observation bounds when available. It does not establish the server transaction time. Repeated pixels at different sample times show persistence, never a second occurrence by themselves.

- A sale carries item, units, displayed total amount and currency. A missing printed quantity defaults to one and is flagged. Ordered row overlap preserves simultaneous duplicates and scrolls. A replacement with identical rows and no visible break is unobservable.
- A collection carries merchant_before, merchant_after, bag_before and bag_after for the affected currencies. Two consistent views on each side of the change are required. The native path additionally requires complete inventory agreement. Separate stable partial withdrawals can produce successive observations. Fast clicks may yield one aggregate observation. No sale allocation or revenue posting is performed.
- A review status blocks automatic use. Reasons include incomplete inventory, uncertain digits, unconfirmed changes and ambiguous notification identity. Scores are similarity measures and checks, not calibrated probabilities. A visually consistent error can repeat.

## Optional recording recovery

Use `worker.Recovery` from the existing low-priority recording worker. Call `step(media, timeline.s)` only after its regular tasks yield. Close the recovery connection during shutdown. This recovery database is independent of the live path and has a 128 MiB pixel allowance per source. The worker checks settlement twice, clock conditions and disk reserve. It accepts completed 1080p AVC MP4 remuxes matching the existing manifest. A recording with pauses or unreliable timing is held. Inspect the errors table for deferred or unsupported media.

An existing sparse index can be supplied with `indexed(stream, rows)` using relative seconds and merchant and notification flags. Otherwise read the MP4 sample table and decode at most 12 keyframes per step. A unique four-second block key combines overlapping triggers. Sample notifications at 2 Hz and paired panels at 6 Hz. Jobs and their observations commit together. A retry resumes recognition or the next missing block. The scout table preserves negative checks and media_clock describes the recording. A sparse pass may miss a short notification or a brief panel between keys.

Run `python -B -m unittest test_merchant_capture -q` for the portable checks. Validate private pixels separately. No test should operate game windows or use a real wallet.
