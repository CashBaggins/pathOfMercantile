# Data Capture handoff · 20 December 2026

Data Capture now owns currency identification, artwork, OCR, stack counts and detection accuracy. Mercantile owns the GUI, planning, trading engine, execution workflow and valuation. Coordinate changes to item names, price keys and exchange fees. A recognized stack does not enable a trading pair.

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
