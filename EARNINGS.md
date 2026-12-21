# Experimental earnings attribution

The normal input is a private stream of small observations during play. The financial reader needs no video, OBS process, transcription, OCR model or screen access. Optional recording recovery runs separately. Keep evidence, decisions, locks and reports outside Git. This consumer writes only private shadow data. Data Capture owns the startup hook.

## Runtime interface for Data Capture

```python
import earnings_runtime

# Inside the capture owner, after producer.begin under exclusive ownership.
# owner.path is the merchant SQLite file. PROFILE is the league folder.
runtime = earnings_runtime.start(owner.path, owner.sid, PROFILE, exclusive=True)
# No poll callback needed. Optional runtime.wake() just signals the worker.
# At shutdown, stop the producer first and finish the gold session.
# True only when the capture writer has stopped and its input queue drained.
# OCR may still be pending. A join timeout by itself is insufficient.
closed = owner.close(final=final)
runtime.close(producer_closed=closed, timeout=5.0)
```

Exact signature is `start(archive, session, league_folder, *, account="desktop", output=None, exclusive=False, closed_sessions=())`. Use the same wallet and archive on every launch, including resume. The SQLite file can appear after startup. Default private output is `~/Documents/FlashBaggins/History/Earnings/<league-folder-name>/index.html`. An explicit output selects a different per-wallet directory. Isolate test fixtures and independent wallets in their own directories.

**With merchant_capture.producer** call start after `producer.begin`, passing the returned producer ID (including any suffix). Call close after the final `producer.complete` or pause. The producer table is authoritative when present. Only `state='closed'` permits sealing, even with `exclusive=True` or a close signal. Open, paused and drained streams stay provisional. The consumer automatically follows the table and joins each stream to its `gold_session` for reporting. No additional callbacks required.

`exclusive=True` attests that no **other** session's input writer for this archive can still append. It lets the consumer recover earlier streams after crashes under the existing single-recorder mutex. Without exclusivity, pass only producer-confirmed prior IDs in `closed_sessions` or signal `runtime.producer_closed(session_id)`. The active ID always starts open, including a resume. The consumer independently checks every pending fact. It never stops, polls or joins the producer.

`runtime.close(*, producer_closed=False, timeout=5.0)` signals shutdown and returns whether the background worker stopped within the timeout. It does not certify a finalized report. If called before the writer drains or before the gold session ends, the report can remain provisional until catch-up. Prefer calling after both. The worker owns all database connections. No foreground callbacks, second launch, manual exports, or changes to balances are needed.

## Reading and validating the private report

The picker follows the [shared performance policy](GOLD.md#reports). **Show excluded** reveals diagnostic records and their reasons. An explicit session link still opens its record. All records remain available to the consumer for catch-up, cross-session proceeds and recovery. A late posted transaction establishes activity even when earlier observation failed.

The worker checks the capture store every three seconds using SQLite's change counter. It reads new metadata and facts without image blobs. Wallet and gold history refresh on a changed wealth log, about once a minute during play, and on completion or shutdown. Refresh an already open local page to see new results. The worker never opens a browser.

Use the session selector for earlier statements. A complete phase describes processing. It does not guarantee that every sale was visible. Review lists ambiguous evidence and reconciliation exceptions. Sales are gross revenue. Collections are transfers into the wallet. An unlinked payout can settle an earlier sale. The outstanding list spans the account and should never be added to tracked wealth. An inferred settlement requires repeated clear empty panels, continuous notice coverage and the ledger's amount and inventory checks. A gap blocks this inference.

The worker replaces `index.html` atomically. Completion and shutdown also retain a versioned snapshot under `runs/` with a pointer in `latest.json`. A shutdown snapshot may still be provisional. On the next startup, the producer recovers interrupted streams and the consumer retries deferred evidence. The original observations and earlier generations are retained. Review conflicting inputs before making any correction.

For each fully recognized closed stream, `predictions/<digest>.json` freezes pre-review events, predicted amounts and a sample of quiet observations. Audit against independently checked evidence. Pass the parsed lock and a dictionary with `lock` (filename digest), `checked` (occurrence keys including negatives) and `truth` (rows with occurrence, currency and amount) to `earnings_summary.validate`. Include missed occurrences among checked keys. Unchecked events do not enter accuracy metrics. A wallet match alone cannot establish recognition recall.

## Cash attribution and historical reports

The [session wallet rules](ASCAN.md#wallet-estimate) also govern historical performance. Session review exposes signed `between_sessions` quantities by confirmation time separately from `earnings`. These are changes of unknown timing. They provide no evidence of a specific purchase, sale, area or date.

At each valuation, session quantities, unobserved differences, newly visible stock and repricing reconcile to the change in wealth. Historical session net values cumulative confirmed performance at that row's prices. A provisional live pickup can enter the historical valuation only after confirmation. It retains its original sighting time in the session breakdown.

Merchant reconciliation still compares the full observed interval after the existing new-stock adjustment, including intervals crossing session start. The optional signed `unobserved` amount explains the portion excluded from performance. Never subtract it again from the wallet interval, add it as a transaction or edit the recorded balances.

The gold statement starts from the session review's signed components. The history reader keeps the stable wallet ID beside the reading sequence. An accepted transaction can name a component when the wallet, session, reading ID, time interval and signed amount agree. Supply `wallet_id` when a transaction ID differs from the gold reading ID. Use `confidence="inferred"` for an estimated purpose. Amount-only matches never promote an unknown category. A reviewed split retains both its receipts and its expenses even if another source describes the net.

Each transaction should have one ID and all its currency legs. A separate fee can reference its purchase ID in `fee_for`. Stock displays that fee alongside the original cost when the fee matches a gold debit and the purchase has no gold leg. The association creates no new payment. Equal charges with distinct wallet IDs remain separate. Equivalent claims on the same gold reading count once. Conflicting claims are held. For currency-only events keep the same occurrence ID across sources and reuse evidence references to flag duplicate claims. No grouping by similar amount or proximity.

An explicitly verified buyback can reference the earlier wallet credit in `reverses`. One-to-one reversals need matching opposite amounts, chronological order and unique links. The statement shows both sides as cash movements and excludes the pair from productive receipts and costs. Existing reviewed multi-reading reversals and exchange returns retain the session review's treatment. Expand a gold category, then a reading, for the evidence and ID. Wallet shows these same gold components. Raw interval links and differences against the narrower transaction ledger remain in the private snapshot.

For an offline rebuild use `earnings_history.build(folder, account, league, events, measurement=directory)`. The optional private measurement folder can supply reviewed vendor receipt groups in `sales.csv`, inferred groups in `Auto/sales.csv`, and matched stock batches in `Auto/stones.csv` (the Tier 1 shop export). Validation copies, incomplete groups and unmatched totals cannot create income. A stock batch requires all wallet IDs, exact total costs and verified inventory growth. Existing claims take priority. The default worker checks for these optional exports in the sibling History/Measurement folder. Isolated output folders do not read them. Neither startup nor report generation requires a recording or any of these files.

## Lower-level interfaces

Use one private `earnings_shadow.Shadow(directory, account, league)` for the shared wallet. Run the following on a single background worker associated with the normal tracker session. No additional player action is intended.

1. Once the capture archive exists, call `earnings_feed.catch_up_closed(archive, shadow, closed_sessions)` for streams whose **producer** has finished. Inspect the returned deferred and conflicting sessions. A stopped game alone does not prove the writer drained. Pending recognition can finish on a later startup.
2. Open `LiveFeed(archive, session, shadow)` from `earnings_feed` for the current session. This adapter uses the capture owner's event derivation on `live/<session>` with its half-second base cadence. It queries only metadata and recognized facts from the append-only SQLite store in read-only mode. No pixel blobs. Coalesce wakeups from capture and wallet changes. Call `refresh()` to skip unchanged work and `preview(observations)` for provisional results. Preview rebuilds from the current session's recognized samples and prior financial facts, so avoid running it per frame. Supply the full non-overlapping wallet interval snapshot, including zero changes, in native units with the existing opening-stock adjustment. Intervals exclude the start and include the end.
3. When the writer has drained, call `finish(producer_closed=True)`. A deferred result (`None`) means absent or pending evidence. A zero count is possible on a successful retry. Changed finalized streams require review. Close both connections with `contextlib.closing`. For a finished immutable export, `shadow.receive(path)` and `shadow.catch_up(inbox)` provide an alternative to SQLite. Give each batch a unique filename. Never concatenate overlapping live and recovered streams or treat media as an additional income source.
4. Run `shadow.flush(folder=league_folder)` off the gameplay thread after completed sessions and retrospective corrections. This uses the existing historical readers for wallet, gold and price coverage. Use `shadow.flush(observed=snapshot)` for an interval-only view. The private output contains a local browser report, versioned JSON and an append-only evidence and decisions database. Retain these alongside historical inputs. Empty or unsupported coverage is unknown.

For an offline finalized export, a single invocation is sufficient.

```powershell
python .\earnings_shadow.py --folder $LeagueFolder --account $WalletId --league $LeagueId --output $PrivateDirectory --inbox $FinalizedExports
```

## Data Capture handoff · version 1

Please emit UTF-8 JSON Lines, one record per observed event. Batch files can arrive late or be replayed. Publish completed files atomically in a private inbox. A capture run need not decide which sale funded a collection. Use these fields consistently.

| Field | Contract |
|---|---|
| v | Integer 1 |
| account, league | Stable private scope shared by characters. Separate realms or modes with independent balances. |
| session, character | Observation context. Use a stable session identifier and optional character. Neither partitions the wallet. |
| id | Stable economic occurrence ID within the scope. Preserve on retries, overlapping clips and repeated frames. Give identical sales distinct IDs only with evidence of distinct occurrences. |
| kind, t | Type below and UTC Unix seconds including fractions. Keep earliest and latest possible time in evidence when uncertain. |
| proof | Nonempty list of stable references to a live sample, panel and row or equivalent recovered evidence. Give each transition side a unique role. Reusing a proof for multiple occurrences holds all claimants. |
| status | `clear` or `review`. Mark unreliable identity, count, overlap, occlusion, timing or coverage for review. Review records never post. |
| Evidence metadata | Provide `evidence.stream` to distinguish live and recovery sources. Include interval bounds, character, location, reason, before/after sample IDs, reader version and optional clock mapping when available. Use `evidence.last` as the end time of a gap. Keep the raw evidence immutable. |

Examples use invented values.

```json
{"v":1,"account":"a","league":"l","session":"s1","id":"x","kind":"sale","t":10,"proof":["clip:10:row1"],"status":"clear","item":"Waystone T1","units":2,"currency":"Exalted Orb","amount":18}
{"v":1,"account":"a","league":"l","session":"s2","id":"y","kind":"collection","t":50,"proof":["clip:49:tab","clip:50:bag"],"status":"clear","merchant_before":{"Exalted Orb":20},"merchant_after":{"Exalted Orb":12},"bag_before":{"Exalted Orb":3},"bag_after":{"Exalted Orb":11}}
```

- **sale** carries item, units, currency and total amount. Group rows only with independently resolved multiplicity. Provide actual sale price. No replacement values. An optional `listing` references a known listing ID.
- **collection** carries four complete currency-to-count dictionaries for the affected currencies, including explicit zeros. Read the two panels separately. A missing side, inconsistent amount or simultaneous unrelated bag change requires review. Capture existing bag balances and partial withdrawals. Mixed payouts stay in their original units. Supply `allocations` (sale ID to amount) only with direct identification. Optional `pool` lists sale IDs only when evidence independently bounds the entire eligible set of proceeds. Otherwise omit both. An unmatched receipt remains unattributed. Never infer completeness from a matching number.
- **acquisition** carries item, units and actual paid `costs` by currency. **listing** carries item and units, optional acquisition ID in `lot` and optional asking price metadata. **reprice** and **withdraw** reference `listing`, with units for a withdrawal. Listing activity never moves money.
- **spend**, **income** and **exchange** carry signed integer `flows` by asset and a `category` such as crafting or exchange fees. Use one economic ID per action. Do not emit a separate spend for a purchase or a separate income for a sale. **transfer** uses currency, positive amount, from and to for movement within the same wallet. Use `Gold` for gold, exact wallet item names for currencies.
- **merchant_empty** requires `full_tab: true` and a complete view of empty proceeds. A collection can carry `continuous_from` with that anchor ID only if observation was continuous through every sale and payout. Gaps or mismatched totals prevent automatic inference. A partial payment with multiple plausible sources remains open for review. A collection with `full_tab: true` and a verified empty after-state retires unresolved proceeds for the observed currencies. Never infer an empty tab from just a missing stack. A `proposed_only` match carries no financial allocation.
- **gap** records missing coverage and a reason. Report uncertain evidence even if no quantity can be read. Preserve time bounds of quiet spans and discontinuities, including focus changes and dropped samples. No wallet or price estimates are requested from Data Capture.

Historical Analytics derives wallet observations from the existing logs. Source records remain immutable. Reconcile in native units before valuation. A sale creates revenue and a receivable. Collection changes custody. A wallet confirmation tests the total, and a deposit within it has zero effect. Do not sum those views.

## Review and release criteria

The local Review tab separates unresolved proceeds, missing wallet checks and coverage flags. Only overlapping visibility warnings of the same kind are grouped. Inspect the underlying rows before using `shadow.decide(original, decision, reason, seconds)` with accept, reject or defer. Acceptance still runs financial validation. To replace an observation, reject its exact version and append a supported correction. Rebuild after decisions. Time spent is unknown until measured.

For each validation set, freeze the reader, predictions and evidence hashes before inspecting outcomes. Score unrevised events with `earnings.score` by occurrence, currency and amount. Count misses, false positives, duplicate credits, unresolved native increases and decreases, sampled quiet spans, review volume and time. Rechecking a known case is regression testing. A sample with zero sales cannot establish sale recall. Validate live collection and sale coverage on unseen positive examples, including stacked sales and interruptions, before considering official integration.
