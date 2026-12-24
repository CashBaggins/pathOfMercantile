# Data Capture handoff · 21 December 2026

Data Capture now owns currency identification, artwork, OCR, stack counts and detection accuracy. Mercantile owns the GUI, planning, trading engine, execution workflow and valuation. Coordinate changes to item names, price keys and exchange fees. A recognized stack does not enable a trading pair.

## Inventory point observations

For area research prefer [inventory_v1](INVENTORY_EVIDENCE.md) when present. It includes guarded first views, held pairs, per-cell coverage and explicit gaps. The original positive-only path below is still available. Both can describe the same frame.

The normal session starts the currency publisher, recorder and display together. All three use the v3 Windows currency mapping. Reload them together at a session boundary. No recording or separate worker is required.

The [standalone bag reader](currency_tab.py) emits individually readable stacks even when the complete bag fails. The [feed](currency_status.py) carries up to four recent changes for 1.25 seconds. The [recorder](campaign_gold.py) appends them to the existing JSON in `gold_states.trace` as optional `bag_cells`. Each entry contains the following fields.

| Field | Meaning |
| --- | --- |
| `utc` | Time of the grid capture in UTC. The enclosing state may already show a closed bag. |
| `cursor_filtered` | The pointer touched the bag. Cells near the pointer path were excluded and the frame could supply only point evidence. |
| `items[]` | One positive stack per readable position. `row` and `column` are one-based. `item` is the catalog name and `quantity` is the count in this cell alone. `icon_score` measures artwork similarity only. |

Use the capture timestamp for corroboration. An item can appear again in another frame, a different slot, a confirmed bag and a stash receipt. Never sum across observations or treat an absent stack as zero. One sighting alone establishes neither acquisition nor a spendable balance. There is no change to the three-sample `trace.bag_items` lower bounds, confirmed `bag`, paired wallet checks or trade evidence.

Unchanged consecutive views are coalesced. The recorder rejects stale data and fences delivery on loss of focus, unsupported layout, observation interruptions and area changes. An empty or missing field gives no evidence. The reader cannot see items between polls, under the cursor or behind a failed panel check. Reproduce these boundaries with `python -B -m unittest test_capture_reliability test_currency_tab`.

## Dedicated stash evidence

Essence layout 1 has 86 sockets. Layout 2 has 88. Each requires the native rim, bevel and seam at all four edges of every socket. Use the per-crop `layout` when replaying special crystals because the same coordinate now represents a different item. Crops without the field use layout 1. Two new bottom positions have vacancy proofs only. The four auxiliary slots use a full catalog comparison at both sizes. Compact variants needing a separate Roman badge remain unverified.

The private `live/capture-evidence/dedicated-layout` ring retains masked socket grids and panel controls for likely dedicated pages with unconfirmed structure or held reads. The limit is eight files of at most 1.5 MiB each, two per page and reason per launch. The existing evidence opt-out applies. A diagnostic hint cannot authorize a balance. Ritual and the first Augments page still require their independent landmarks in addition to socket geometry.

The existing coverage receipt carries the Essence view layout and an optional `portable` list for non-Essence items observed in auxiliary cells. Membership means the item can move between pages. It is never an extra quantity. The last confirmed wallet can be a lower bound during a split. Use the same `held`, `overlap`, `confirmed` and `opening` fields as before.

The [reader](dedicated_tabs.py) uses panel landmarks, slot geometry, shape and colour, then the existing native count decoder. It ignores tab names, positions in the tab list and affinity settings. Keep the native proofs of vacancy in [dedicated_layout.json](dedicated_layout.json) separate from compressed video. A missing, dim or unfamiliar slot has no inferred zero. There are native empty references for 73 of 82 Essence positions and four auxiliary cells. Ritual and the first Augments page have positive-only support. The bounded currency evidence ring and [validation tool](currency_validation.py) accept all three sources. Collect independent native positives and vacancies before extending coverage.

- **Balances and history.** Keep the existing flat wallet keys, including the full tier name. A changed inventory receipt includes the confirmed subset in `BalanceRead.stash` and `bag`, the actual sparse bag in `carried`, and the page evidence in `coverage`. The Currency page retains its legacy source format. A dedicated page sets `source` so it cannot stand in for exchange reconciliation. The existing archive exports both that receipt and the JSON text in `currency_checks.coverage`, including unchanged visits. Legacy null scopes retain their prior behavior.
- **Scope.** Use [stash_coverage.latest(folder)](stash_coverage.py) for the last evidence including unchanged checks. `observed(coverage["views"], panel, name)` returns a directly supported stash quantity, zero for a confirmed vacancy and `None` for unknown. Each view has its own UTC time. Currency view detail here covers items with possible alternate storage. `held` retains uncertain saved quantities and `overlap` marks possible split storage. Never sum these views. A different snapshot may show the same stack.
- **Attribution.** The first sight of additional stored units is recorded in `opening`. [Inventory replay](inventory_value.py) carries unrelated provisional sightings to their own check. Session net and the historical breakdown subtract the newly discovered starting stock after allowing for matched pickups. Historical video stays outside the live ledger.
- **Portfolio desk.** [Portfolio sizing](arbitrage_opportunity.py) uses `funding_counts(wallet, coverage)` before pending orders, saves exclusions as `held` in the scan inputs and checks for changes before publishing. Replays use those frozen exclusions. Older input files default to no exclusions. No new price source, currency alias, automatic sale or market pair is implied.
- **Regression.** Run `python -m unittest test_dedicated_tabs` and `python currency_validation.py --check-reviewed`. The first exercises synthetic stacks, transfers, restart, archive export, income and funding. Private reviewed crops retain the distinction between calibration and independent regression.

## Starting point

- `82d0c49` expands the wallet from 107 to 577 labels and the reference collector from five to 13 categories. Extra 9 and 11 had readable digits and missing artwork. The native crops now read **11 Breach Splinters** and **1 Cat Idol**. The matcher filters candidates by an upper bound on correlation, then checks the original pixels. Close Essence matches also need an independent color lead. Keep the native score and separation checks.
- `a7877dc` covers Abyss bones including Preserved Jawbone, wide bag cells and reflections. `bcb1d13` and `c6c4dda` verify joined or clipped suffixes against panel-specific artwork. `09f8fec` checks tiers, per-square limits and abbreviations. `e8108e7` adds transfer checks and bounded private diagnostics. For exchange OCR, `f68831a` retries Windows sharing violations. Preserve the separate exchange calibration and independent desktop verification.

## Reproduce and extend

1. Inspect the league's local `live/currency_holds.log` and rotating `live/capture-evidence/currency` crops. Match the embedded `observation` time, source and origin. Slots 0674/0675 contained this report and can rotate. Keep native captures private. Replay the original with [Reader](currency_tab.py) and distinguish an icon failure from a count or limit failure.
2. Run `python -B currency_catalog.py --online` for read-only comparison to PoE2DB and poe.ninja. Omit `--online` for offline checks. Review the [exceptions](currency_catalog_exceptions.json), [art sources](currency_extras.json), [limits](currency_stack_limits.json) and [calibration instructions](ASCAN.md). Recognition stays offline. Validate competing matches, stash and bag alignments, clipped counts, over-limit stacks, transfers and the last good balance.
3. Run `python -B -m unittest -b -q test_currency_tab test_capture_evidence test_exchange_ocr test_wealth test_automation`. Five exchange tests require local historical captures. The December 20 replay matched all 498 previously accepted nonzero item/count pairs and resolved 24 prior holds. These are comparisons to prior reads, not independent labels. Two earlier full views yielded 23 and 24 holdings without warnings.

## Limits

The 2560 × 1440 reader sees the currency tab and bag only. Separate tabs, gems, ten multi-cell items and Expedition Logbook are outside this grid. Twenty-two names share four unpriced labels. Exact digits are still required, including on items with a conservative bag limit of one. Validate native one-count, dim, occluded and wide-slot examples before changing that rule. Never turn a failed read into zero. Inventory alone is provisional. Three matching paired views can commit a balance.

All 289 local tests passed, including the private cases. At 04:57 Central the live reader saved both reported stacks from the stash with no warnings. The desktop reference refresh brought the active wallet from 36/38 to 38/38 priced. The online check found 530 priced labels across the catalog. Availability varies. Scheduled collection uses the deployed release until the desktop [catalog upgrade](GOLD.md#scheduled-archive). The legacy exclusion file is historical. No laptop OCR change is needed for this catalog.
