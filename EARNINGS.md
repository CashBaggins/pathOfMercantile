# Experimental earnings attribution

The normal input is a private stream of small observations during play. The financial reader needs no video, OBS process, transcription, OCR model or screen access. Optional recording recovery runs separately. Keep evidence, decisions, locks and reports outside Git. This experiment has no live startup hook, writes no official balances and deploys no jobs.

## Integration after validation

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
