# Passive area attribution · evidence handoff

The location estimator reads existing session states, settled movements and wallet anchors. Its inputs stay compatible with [gold reporting](GOLD.md). No recording, new startup step, service, migration or producer upgrade is required. The board and historical review both use `area_evidence.project`. The result is a projection. Reprocessing a session never writes back to the wallet.

## Boundaries

- Data Capture owns recognition, capture identity, panel visibility, slot coverage and publication. Reuse existing guarded screen grabs. Never open panels, inject inputs or prompt for a per-map check. Prioritize the last field view, the first return before interaction and the first stable view after a move. Preserve an obstructed first frame alongside the first clear one.
- Historical Analytics owns instance grouping, candidate allocations, duplicate suppression and reconciliation. Keep location, first observation, economic time and settlement time separate. An inventory observation can locate existing units. It does not book income.
- The wallet and trade ledgers remain authoritative. Use the existing [per-currency protocol](PARTIAL_WALLET.md) and [control outcomes](PARTIAL_CONSUMER.md) for paired checks. A conditional amount or unchanged balance is insufficient to prove acquisition. Never promote a partial view to a whole check.

## First pass for individual visits

- Preserve direct assignments and their existing time and value. All additional locations are inferred. The wallet and inventory ledger supply the unit count and confirmation. `observed_at` is a sighting, not a drop time.
- Start with an item-covered, empty bag split and reconcile the combined wallet change in units, including unchanged intervening checks. A clean standalone home zero can narrow an interval only before the first positive. A covered opening split can also serve alone on an uninterrupted departure. No unrelated slot has to become readable in the field.
- Two distinct exact field grabs in one focused, identified map and a reconciled check on the return can locate a gain. The closing bag may still hold some or all of it. A vendor view can contradict a previously established stack but cannot establish one. Repeated sightings never increase the booked quantity.
- When crossing another visit, retain the stronger clearance and continuity rules. A smaller complete post-stash remainder bounds subsequent quantities. A smaller partial stack may simply be one of several stacks. A disappearance before any stash access, a later conflicting increase, or a competing economic action blocks the inference. Never split a shared wallet amount by proximity.
- Before the first session check, only an already timed, settled inventory delta can qualify. Require a clean full home zero, an exact full field read at the economic timestamp, independent field sightings, a full return and clearance. Never carry the previous session's balance into this exception.
- Auditing an unresolved row should start with its signed siblings at the same check, opening and closing coverage, and possible economic actions. Then inspect the departure, field and return sequence by instance. Multiple failed conditions can describe the same money. Report a single decisive blocker per movement when totaling reasons.

## Reporting interface

- Both live and historical callers use `area_evidence.project(folder, session, start, states, moves, anchors)`. Reproject on later receipt of evidence. A past area's numerator can change while the wallet and period totals stay fixed. No additional collector, recording or startup step is required.
- For isolated replay use `area_evidence.classify(states, moves, anchors, diagnostics={})`. Without recovery this uses only recorded states and anchors. A diagnostic reason is a blocking condition for a settlement, not a complete account of all missing evidence.
- The existing classifications run first. `area_flow.reconcile` considers remaining settled increases grouped by item and wallet confirmation. It checks opening and closing coverage, net quantity, boundaries, competing economic actions and prior assignments. Partial positives can establish a lower bound. Absence in a partial reading cannot establish a decrease.
- Full views can separate visits. Across consecutive visits without a full comparison, splitting requires positive evidence of the carried balance in the next instance before a repeated increase, with matching returns. Those results are estimates. A stable seed can link repeat visits. Multiple growing peaks alone cannot resolve a route. A background interval can weaken the comparison without losing independently established quantities. Unknown continuity and sign-in boundaries block it.
- Guarded points follow [the inventory evidence contract](INVENTORY_EVIDENCE.md). Capture time determines context. Duplicate delivery, cell movement and a second channel reporting the same frame cannot add units. A vendor sighting alone cannot establish a source. Pre-vendor returns, growth after the last field observation and preceding stash access carry an estimate flag.
- A retained tab sequence can corroborate a stack if steps reconcile in order to the exact balance. Retention is bounded and optional. `area_recovery` reads metadata on demand and caches it by session and wallet horizon. Evidence can rotate away. `area_replay.replay` is an explicit offline comparison using the installed reader on eligible rejected count tiles. Keep its returned observations separate from the original readings.

## Output invariants

Each new allocation contains positive units, area code, instance seed, scene, observation time, basis, estimate flag and, when available, the matching tab time. An observation time describes the sighting, not the pickup. Treat even a strong location match as inference.

Keep one row per movement. Multiple areas on one row leave its singular area unset. Use `area_evidence.summary` for movement counts and `area_evidence.area_parts` **only** in area aggregation. The latter prorates an existing valuation by units. Missing prices stay unknown. Use the existing focused and elapsed denominators.

Session reviews expose allocations in `area_reconstruction` separately from the checksum-bound `locations` input. Keep an enriched review and its original evidence envelope together. If diagnostic crops have rotated, only missing original locations that restore the exact input digest are eligible for recovery. The full historical validation still runs. Neither archived templates nor saved totals supply new calculations.

## Optional capture stream and remaining needs

`inventory_value.add_context` passes `gold_states.trace.inventory_v1` to the location reader only. The producer contract is documented in `INVENTORY_EVIDENCE.md` when installed. The legacy `bag_cells` feed remains supported. Both feeds can describe the same poll. Never combine their vote counts.

- Use the original UTC and unique producer ID within a session. Require two separate frame times within the same uninterrupted evidence run for the new stream. Preserve the bracketed area code and seed, delivery time, panel and foreground continuity. Unbracketed samples remain in raw history. A gap ends a run. Skipped sequence numbers alone do not imply loss.
- Only a guarded single `+` for a name can supply an exact point. An unknown quantity for that name or a second stack cannot prove the match. Other unreadable slots do not veto it. The 60-slot mask alone cannot certify a wallet or pickup. Keep publishing unchanged paired splits with item-level scope, including when only the bag side changes.
- Highest priority for portal ambiguity is a final certified item balance **after** stash interaction or synchronized stash and bag deltas up to departure. A zero while the stash is still open leaves room for withdrawal. Preserve the first same-seed return, the first bag **before** vendor interaction, then the earliest stable post-action sample. If only a vendor frame exists, retain its original capture time and separately bracket the vendor opening.
- For consecutive maps, emit stable capture IDs on paired checks and panel transitions so a quantity can be reconciled through partial deposits, crafting and collection. Preserve negative evidence and any unobserved interval. For split receipts we need supported per-visit units and a way to show those allocations without duplicating one financial row. Matched sale, purchase, exchange and consumption records should veto competing interpretations.

Link existing records by ID instead of copying whole panels or creating a second wallet. A bag-only observation must remain distinguishable from a `paired-cells/v1` poll.

| Evidence | Required meaning |
|---|---|
| Capture identity | League, gameplay session, character or explicitly unknown, scanner run, calibration, revision, sequence and capture ID. Reuse the existing scanner/sequence key within that scope. Deduplicate retries and repeated ticks of one grab. |
| Time | Source UTC milliseconds and monotonic milliseconds at grab, plus delivery or recorder tick separately. Include first and last actual grabs for a coalesced interval, with distinct IDs or one observation only. Preserve producer gaps and dropped sequences. |
| Location | Area code, instance seed, visit or entry revision, entry and exit times, foreground state, resolution and reliability. Keep the source context or link to the matching state interval. Withhold the location if timing uncertainty straddles a transition. |
| Panel | Bag only, stash page and layout, vendor, buyback, merchant, exchange, crafting or unknown. Record open, change and close boundaries with first and last source times. Distinguish an ordinary stash tab from a paired currency check. |
| Coverage | For each bag position, one decision using the existing Cell kinds. Exact item and tier, accepted count or null, position, score, reason, optional private evidence reference. Preserve missing positions, blocked cells, unknown quantity, multi-cell footprints, ambiguous identities, cache source and pointer exclusions. Log failed full reads and their reasons. |
| Check | Attach the authoritative check or audit ID, guard result, whole-check status and page scope if available. Link simultaneous tab and bag cells by the same capture ID. Preserve before and after splits, unchanged checks, held, deferred, manual, overlapping and uncovered items. |
| Economic action | Link an available order, trade, collection, purchase, sale, craft, transfer or return ID. Preserve action phase, item and quantity on each side, observed gold charge and refund separately, or explicit unknowns. Keep quoted, posted, filled, cancelled, returned and collected distinct. A panel opening alone proves none of these. |

### Rules for negative evidence

1. A positive stack is a lower bound. Sum disjoint stacks within a single capture only. Repeated frames, changed slots and stack splits are not additive.
2. To establish a bag zero for an item, every potential position must be clear, occupied by a recognized incompatible object or excluded by an independently exhaustive candidate set. An obscured slot, rejected glyph, unresolved object or unsupported layout leaves that item unknown. A complete bag does not certify an unseen stash page.
3. A transfer needs evidence for both sides or a later compatible combined check. Keep unmatched disappearances pending. Stash and vendor presence cannot supply zeros. Identify changes while a currency is on the cursor as in transit until the action resolves.
4. Break the evidence chain at a login, character change, ambiguous seed change, session boundary, unobserved interval or scanner discontinuity. Preserve known focus breaks separately. Never assign the previous instance from a matching area name alone.

## Recorder supplement

The board and session review pass the optional `inventory_probe_v1` list to
the same projection. See [the producer contract](INVENTORY_EVIDENCE.md#recorder-supplement).
`area_probe.index` reads original capture UTC within the session, even for
frames delivered after a close or an already published final heartbeat of
zero duration. No time is added. It requires agreement with the source
span, foreground continuity and the producer's area and instance hints.
A lost or unbracketed frame cannot be recovered from the receipt context.

- Compare each signed movement against the prior wallet comparison covering
  that item. A price refresh or confirmation of an unrelated tab does not
  reset inventory. Never extend a search behind a conflicting item check.
- A probe supplies positive stack evidence only. Ignore ground labels,
  near-pointer candidates and omitted cells. Hold an ambiguous same-item
  count. Preserve exact readings of unrelated items.
- Keep a continuous opening separate from other openings and disrupted
  runs. Do not pool repeat votes across sources. Check for contradictions
  before choosing the strongest series. A decline and rebound before transfer
  can indicate consumption or rearrangement. A later opening at home can
  contain salvage. Neither establishes field earnings.
- A wallet-confirmed increase may receive an inferred location or a
  documented split across visits. A return without a field sighting needs
  pre-interaction evidence and remains an estimate. Keep unresolved units
  unplaced. Use the existing focused-time denominators and original economic
  timestamps. No probe authorizes a wallet, journal or pricing update.

Compare projections on the same held-out trace with and without the optional
list. Keep the original trace intact. Check the first naturally occurring
returns, queue gaps and the time from capture to attribution. Sessions
without probe events use the existing evidence. Never synthesize historical
events from saved images.

## Reconciliation and validation

Group by item and confirmation interval. Subtract already timed quantities exactly once, retain their original valuation and timestamps, and reconcile only the residual. For a shared check, require mutually exclusive visit subtotals with supported intervening clearances or a corroborated carry and increase. A net change can hide spending. Show a separate gross bridge only with independent action evidence. Internal moves cancel, returned principal is not loot, and fees and refunds stay separate. Do not turn an arithmetic remainder into a drop.

| Scenario | Acceptance criterion |
|---|---|
| Same seed revisited, then another map using the same area name | Group compatible portal returns while retaining distinct seeds. Do not assign a combined receipt to the newest visit. |
| Vendor appears before first clear frame | Keep vendor-adjacent origin open unless an earlier stack or independently identified transaction resolves it. |
| Partial deposit, split stack, moved stack or repeated grab | One conserved amount. Reappearance after a complete clear needs a new source. Replaying the same evidence is idempotent. |
| Crafting between wallet checks | Keep the signed receipt unchanged. A larger gross requires supported consumption and distinct replenishment. |
| No subsequent wallet confirmation | Preserve sightings and unresolved candidates. Add no settled gain. |
| Unknown, interrupted or background-covered return | Never use silence as zero. Report evidence gaps separately from economic differences. |

Run `python -B -m unittest test_area_probe test_inventory_probe test_area_flow test_area_attribution test_gui_evidence test_inventory_value test_monitor_data test_history_replay` offline. Validate new evidence on held-out ordinary gameplay by locking candidate quantities and instance IDs before reviewing frames. Count false credits, missed and duplicate units, unresolved value, coverage by reason and time to settlement. Require identical movement identities, quantities, valuation, economic times, session totals and interval rows. Keep provided recordings optional and private.

## Display projection after the first pass

The live board and exit review use `area_evidence.display`. It starts with the existing financial rows and returns a detached projection plus separate area-only estimates. Only area aggregations combine these lists. The wallet, trade ledger, time series and funding use the original rows.

### Reading the evidence

A covered wallet comparison bounds a change for one currency. A full bag or a known stack can establish carry. Partial reads update the relevant cells only. A missing stack in a partial inventory is unknown. A vacant cell cannot establish that every stack of the item was absent.

The first return can establish a source even if inventory was never opened in the field. Compare the first usable bag view, including the first paired stash frame, with the opening carry and the covered change. Require one plausible instance and reject conflicting tab movements or economic activity. A later covered comparison can resolve growth above known carry. A focus transition by itself does not imply an economic event. An interrupted first return needs additional corroboration. A missing observation interval cannot supply a pickup time.

For shared receipts, reserve each trip and tab increase once. Multiple captures, readers and matching feeds do not create additional units. A new reader can repeat a known level. It cannot establish a change across the restart by itself. Repeated named digit holds in a previously vacant cell can support only one independently linked single-unit deposit after wallet reconciliation. Unrecognized icons supply no item identity.

An item first seen after a nested encounter can belong to either area. Preserve a parent stack observed on both sides of the excursion, and a fresh change observed after returning. Leave other contested origins open.

### Gross versus net

Provisional area estimates can shrink, disappear or be replaced when the next observations arrive. A later tab debit may temporarily remove an estimate. Restore gross deposits only when the covered close independently balances all matched deposits less linked debits. Keep exactly one signed wallet movement. Its `area_offset` is the interval outflow in units. The associated area-only fragments are estimates with a confirmation time. The outflow quantity lives on the wallet annotation only. A decrease does not prove the purpose of spending. Withdrawals followed by returns and flat receipts do not prove loot.

The exchange interval label is a location exclusion. Executed legs, actual fees and profit require separate settlement evidence. Unresolved receipts and unpriced parts keep affected rates partial.

`test_area_state.py` and `test_area_items.py` replay synthetic inventory, tab and wallet sequences without game access. No recording, input hook or separate startup is required.
