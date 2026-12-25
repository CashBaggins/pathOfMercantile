# Optional discovery backup

The desktop calls this helper once when settling a verified discovery. See [optional choices](ASCAN.md#optional-choices-after-a-result) for the controls. The three normal quotes, engine ranking and selected refresh remain unchanged.

## Producer

```python
sidecar = market_backup.retain(request, record, ranked, market, evidence)
```

Use one discovery calculation. Pass the existing request, stamped discovery result, already ranked and coverage-filtered rows, the same PostedExchange and the exact discovery_coverage evidence that verified those rows. Only the engine has the ranked pool. The local pool in `live_portfolio` passes these rows to `desk_choices.attach` and is released after use. Do not reconstruct it from three displayed quotes, persist the whole pool, rerun search or reuse a pool from a previous step.

- Bind the result's session, scan_id and UTC timestamp to this calculation. Keep plan, execution_model, rates and gold_cap. Include matching coverage on partial records. The existing producer still owns pixel and depth verification, immutable wallet, fee and capture inputs, and freshness checks before publication. The helper checks their joins. It cannot independently date an unlabelled pool.
- The desktop leaves progressive results alone. A temporary preview cannot supply the saved backup.
- For a terminal result call with the final verified evidence and original saved timestamp. Store the detached payload separately as `record["market_backup"]`. No new entry in plan.candidates, plan.previews or preview items. An optional failure must leave the official result intact.
- The desktop archives an intentional early end and starts the requested focused check separately. Unvisited books provide no negative evidence. Ordinary partial discoveries require an independent route and its full supporting coverage.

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

Load the original saved discovery packet independently of the displayed selection. None means unavailable. The helper returns a detached candidate only. The desk follows the saved chain of refresh requests to the original discovery. Binding checks the current run, saved result, revision, exact terms and candidate. Resolution repeats the source and dependency checks against the saved receipts. The existing shortlist index addresses only real members of the three choices. Do not fabricate an index or bypass membership checks.

On explicit user selection, the focused request must obtain every `scan_planner.dependencies(candidate)` book again, including shared marks. Recheck using current balances, fees, gold and the unchanged focused route rules. A missing book leaves the backup unchecked. Historical terms, preview data and the sidecar cannot issue a scan or authorize orders.

The backup lives in `record.market_backup`. The separate same-route comparisons live in `record.route_options`. An explicit choice carries `request.option` with its kind, source, revision and ordered terms, plus the candidate in `request.selected`. A failed exact check sets `plan.option_change` and cannot issue an order recommendation. Neither option adds a ranked row.

Run the synthetic tests with `python -B -m unittest test_market_backup test_route_alternative test_desk_choices`.
