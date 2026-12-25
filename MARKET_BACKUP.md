# Optional discovery backup

This standalone helper is for GUI & Scans integration. No caller is installed. The three normal quotes, engine ranking and selected refresh remain unchanged.

## Producer

```python
sidecar = market_backup.retain(request, record, ranked, market, evidence)
```

Use one discovery calculation. Pass the existing request, stamped discovery result, already ranked and coverage-filtered rows, the same PostedExchange and the exact discovery_coverage evidence that verified those rows. Only the engine has the ranked pool. Arrange a per-call handoff while that pool is in scope. Do not reconstruct it from three displayed quotes, persist the whole pool, rerun search or reuse a pool from a previous step.

- Bind the result's session, scan_id and UTC timestamp to this calculation. Keep plan, execution_model, rates and gold_cap. Include matching coverage on partial records. The existing producer still owns pixel and depth verification, immutable wallet, fee and capture inputs, and freshness checks before publication. The helper checks their joins. It cannot independently date an unlabelled pool.
- For progressive results use only the current verified prefix and a real observation timestamp, with no terminal OCR receipt. Replace the previous advisory when the snapshot changes. The normal preview generation and supersession checks still apply.
- For a terminal result call with the final verified evidence and original saved timestamp. Store the detached payload separately as `record["market_backup"]`. No new entry in plan.candidates, plan.previews or preview items. An optional failure must leave the official result intact.
- An intentional early end can use the partial discovery contract with the original ordered request and lot ordinals. Unvisited entries carry a non-verified status. A terminal complete or incomplete receipt must pass the normal service checks. If GUI adds a different receipt type, coordinate that mapping first. Never promote an in-flight preview or infer a negative observation from an unvisited book.

## Interpretation

Every result is advisory. `unavailable` carries a reason and clears any previous backup. `preview` is temporary. Only `retained` identifies a saved option for manual review.

The helper looks for a physical order book used by every displayed choice, including funding. Among measurable shared orders it picks the biggest proportional fall from best to next distinct rate in the leader's direction. Repeated use of the same directed pool and missing second prices are left unmeasured. `avoided` gives the source book, roles in displayed order, zero-based leader leg, rates and the modeled shortfall in requested units after removing the best price. A drop can leave enough depth. It predicts neither a fill nor an expiry time.

A backup must have a different directed circuit from every choice, including rotations. It cannot require the avoided market for any role. Among eligible routes prefer the fewest physical order books shared with the leader, including funding, then preserve engine efficiency order and size. This can favor a longer refresh. Show the fresh book count alongside the quote.

- `candidate` preserves the full planner summary and comparisons. `terms` are the original sized discovery orders. `capital` is the required inventory under those terms.
- `required` contains all canonical fresh pairs. Each entry in `books` keeps the captured orientation, lot, time and depth fingerprint. `roles` lists order, funding, valuation or extra direct-sale comparison uses. `shared_with[i]` gives the roles for original choice i, empty if absent.
- `source` holds the original session, scan ID and timestamp. `revision` detects changes to the saved inputs and sidecar. Use the existing `scan_preview.choice_key` for ordered route, legs, funding count and objective. Match the full saved candidate before a request.

## Later manual review

```python
candidate = market_backup.original_choice(original_request, saved_record, saved_evidence)
```

Load the original saved discovery packet independently of the displayed selection. None means unavailable. The helper returns a detached candidate only. GUI & Scans still needs to validate the original source, revision, current session, live state and intervening refresh chain at staging and binding. The existing shortlist index addresses only real members of the three choices. Do not fabricate an index or bypass membership checks.

On explicit user selection, a future request must obtain every `scan_planner.dependencies(candidate)` book again, including shared marks. Recheck using current balances, fees, gold and the unchanged focused route rules. A missing book leaves the backup unchecked. Historical terms, preview data and the sidecar cannot issue a scan or authorize orders.

Run the synthetic tests with `python -B -m unittest test_market_backup`.
