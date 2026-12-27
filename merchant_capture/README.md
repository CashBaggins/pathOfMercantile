# Passive merchant observations

The normal `python .\session.py start` workflow enables private merchant observation and the experimental [earnings consumer](../EARNINGS.md). Capture runs with the gold recorder, including when its overlay is hidden. No OBS, recording worker, new hotkey or second launch is required. This path has no authority to update the wallet, place trades or feed spendable balances.

## Live capture

The child also hosts the [passive exchange observer](../order_cards/README.md).
It reuses the guarded capture callback after the merchant probe and reports
independent counters under `exchange` in `health.json`.

`campaign_gold.py --watch` starts a below-normal-priority child via `bridge.Bridge`. On each tick the recorder offers window, process, visibility, panel and monotonic time to a one-slot queue. A separate sender writes to the child's stdin. The child rejects stale ticks and rechecks foreground, process, title, 2560 × 1440 client and obstruction before capture. Unsupported or inactive time is a gap. All image processing, storage and reporting run outside the gold process. The injected `live.companion` context remains available for offline testing.

Two reference strips (39 × 548 and 31 × 548), scaled to native resolution, trigger a second check of the notification buttons within the text crop. The right strip uses the inner 16 columns of the control at its calibrated position. This avoids the adjacent display's resize border while preserving the full text crop. A failed strip creates a gap. The other strip and the balance check can still contribute positive evidence. Quiet intervals require both strips.

The idle target is two checks per second. Detection temporarily increases the requested cadence. The recorder's actual tick and the game determine the effective rate. A merchant page landmark gates a single desktop copy containing both grids. Only the two panel crops enter the queue. The paired crop ends at native x=2550 exclusive. Its last ten unused columns in the lower panel are padded to keep the archived shape stable (`right_padding`). All inventory cells and the native bag reader's entire input remain inside the captured area. A worker saves lossless pixels and a separate local worker recognizes them. Tesseract runs with one OpenMP thread and lower priority on Windows. Its English TSV output supplies lines with positions. A missing OCR engine produces a gap.

On a new desktop, provision the reviewed private control pack at `<league>/live/merchant/refs.npz` using `vision.calibrate`. It must contain the six English UI landmarks checked by `Session.start`. The worker uses the same Python, MSS, OpenCV, NumPy and Windows bindings as the recorder, plus local Tesseract 5 and English language data. It reuses the installed Tesseract DLL on its recognition thread when available, falling back to the command-line engine. No downloads occur during startup. The shared currency reader also accepts an optional checksum-verified `<league>/live/bag-controls.npz` for two reviewed bag icon variants. Keep cropped images, packs, exports and recordings outside source control. Crops may include unrelated private text.

The queue holds at most 12 work items. The pixel allowance is 64 MiB per live session, excluding facts, indexes and database overhead. Paired native images use lossless differences against a full reference for up to 15 seconds. Overflow, unsupported foreground, recognition errors and exhausted pixel allowance are evidence gaps. Inputs committed before shutdown remain eligible on startup. An abrupt stop can lose pending in-memory work and the last unflushed quiet interval. The allowance does not delete prior sessions.

## Lifecycle and diagnostics

The child owns a single-writer lock under `<league>/live/merchant/`. The SQLite `producer` table maps a stream to its gold session. A recorder reload or disconnect leaves a paused stream. Resuming the same session appends a gap and continues it. A new session recovers prior unclean writers under the lock. A confirmed game exit requests finalization. If a previously ended stream is explicitly resumed, a suffixed stream keeps the same gold session without modifying prior inputs.

The writer drains before the producer can enter `drained`. Committed inputs awaiting recognition survive in `pending` and are retried on startup. Only a drained stream with every fact present can become `closed`. The consumer starts after producer registration and receives its completion signal after the final check. A timeout leaves work for recovery. A closed stream can still contain unreadable evidence or require financial review.

Each input and its pending marker commit together. Each fact and removal of its pending marker also commit together. The two background workers serialize these short writes. Image packing and recognition happen outside the write gate. Under SQLite BUSY or LOCKED, workers retain the same prepared work, release the gate and retry with backoff capped at 250 ms. They stop retrying at the shared shutdown deadline. Idle recognition does not claim a write transaction to check an open stream. The companion bounds producer registration at startup separately. A lock lasting past shutdown can still cost uncommitted memory. An interrupted producer stays open for recovery with an explicit interruption gap.

The optional `persistence` section in `health.json` reports worker names, the in-memory input queue, an in-flight save, retry counts, last SQLite codes, blocked-since UTC Unix times by stage and writer drain. `recognized_this_run` includes recovery of earlier streams. Use the database to verify pending IDs for one session. A producer drain does not imply recognition completion. Snapshot publication failures are separate from SQLite contention.

Inspect `health.json` for the session, producer state, calibration fingerprint, OCR mode, recent timings, queue high-water mark, drops, pixel usage, omitted images, worker errors and earnings status. It refreshes on startup, roughly every 15 seconds during polling and on exit. Check the rotating `capture.log` for startup or shutdown failures. A report is provisional until the [earnings runtime](../EARNINGS.md) finishes its own checks.

Read `state` for the process lifecycle and `capture.status` for coverage. Counters cover the current worker run, including when resuming a session.

- `waiting` or `inactive` means no eligible probe has run. `gaps_only` means eligible probes failed without producing useful observations. `degraded` indicates recent failed or partial polls. `observing` means the last eligible check completed. Inspect `inactive_since`, `attempts`, `complete`, `consecutive_failures`, `last_success` and `last_failure` alongside it.
- `capture.failures` counts individual failures by stage and reason. The first failure is saved immediately. Consecutive repeats share a gap interval with `through` and `samples`, flushed approximately every 15 seconds or on recovery or shutdown.
- `stored` counts committed inputs by type. `evidence` distinguishes `waiting`, `gaps_only`, `quiet_only` and `pixels`. Successful quiet checks can produce zero image bytes. Saved pixels still require recognition and reconciliation. Check `recognition_errors`, `over_budget`, `drops` and `fault` separately.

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

Run `python -B -m unittest test_merchant_capture test_merchant_runtime -q` for isolated checks. Validate private pixels separately. Tests must use disposable profiles and must never operate game windows or use a real wallet.
