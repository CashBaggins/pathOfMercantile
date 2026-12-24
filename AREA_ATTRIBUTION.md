# Passive area attribution · evidence handoff

The approved location estimator reads existing session states, settled movements and wallet anchors. Its inputs stay compatible with [gold reporting](GOLD.md). There is no recording, new startup step, service, migration or producer dependency. This document describes the next evidence to collect. None of the proposed extensions is required or consumed by the approved estimator.

## Boundaries

- Data Capture owns recognition, capture identity, panel visibility, slot coverage and publication. Reuse existing guarded screen grabs. Never open panels, inject inputs or prompt for a per-map check. Prioritize the last field view, the first return before interaction and the first stable view after a move. Preserve an obstructed first frame alongside the first clear one.
- Historical Analytics owns instance grouping, candidate allocations, duplicate suppression and reconciliation. Keep location, first observation, economic time and settlement time separate. An inventory observation can locate existing units. It does not book income.
- The wallet and trade ledgers remain authoritative. Use the existing [per-currency protocol](PARTIAL_WALLET.md) and [control outcomes](PARTIAL_CONSUMER.md) for paired checks. A conditional amount or unchanged balance is insufficient to prove acquisition. Never promote a partial view to a whole check.

## Minimum observations for the next reader

Keep the current `bag_cells` feed compatible. Extend a versioned private evidence stream for the additional fields. Link existing records by ID instead of copying whole panels or creating a second wallet. A bag-only observation must remain distinguishable from a `paired-cells/v1` poll.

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

## Reconciliation and validation

Group by item and confirmation interval. Subtract already timed quantities exactly once, retain their original valuation and timestamps, and reconcile only the residual. For a shared check, require mutually exclusive visit subtotals with supported intervening clearances. A net change can hide spending. Show a separate gross bridge only with independent action evidence. Internal moves cancel, returned principal is not loot, and fees and refunds stay separate. Do not turn an arithmetic remainder into a drop.

| Scenario | Acceptance criterion |
|---|---|
| Same seed revisited, then another map using the same area name | Group compatible portal returns while retaining distinct seeds. Do not assign a combined receipt to the newest visit. |
| Vendor appears before first clear frame | Keep vendor-adjacent origin open unless an earlier stack or independently identified transaction resolves it. |
| Partial deposit, split stack, moved stack or repeated grab | One conserved amount. Reappearance after a complete clear needs a new source. Replaying the same evidence is idempotent. |
| Crafting between wallet checks | Keep the signed receipt unchanged. A larger gross requires supported consumption and distinct replenishment. |
| No subsequent wallet confirmation | Preserve sightings and unresolved candidates. Add no settled gain. |
| Unknown, interrupted or background-covered return | Never use silence as zero. Report evidence gaps separately from economic differences. |

Run `python -B -m unittest test_area_attribution test_gui_evidence test_inventory_value test_monitor_data` offline. Validate new evidence on held-out ordinary gameplay by locking candidate quantities and instance IDs before reviewing frames. Count false credits, missed and duplicate units, unresolved value, coverage by reason and time to settlement. Require identical movement identities, quantities, valuation, economic times, session totals and interval rows. Keep provided recordings optional and private.
