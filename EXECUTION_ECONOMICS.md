# Comparing execution policies

[execution_economics.py](execution_economics.py) is an offline companion to [execution options](EXECUTION_OPTIONS.md). Nothing here changes live ranking, manual execution, refresh checks or what can be funded.

## What should win?

Compare **total realized trading gains over the same set of opportunities and time horizon**, subject to free units, gross gold and the player's available attention. Count recovered proceeds and losses, including awkward residuals. Value both sides at the same decision-time marks. Keep a separate liquidation scenario for residuals that require another sale. Report total profit, Div per million net gold, downside, turnover, capital-hours and interventions together. Show trade-offs when they point to different choices.

* A **quote** assumes every intended order fills and is collected at those terms. Separate preparation costs, inventory conversion gains and trading surplus. Keep the full unit vector.
* **Visible support** checks whether the plan fits the wallet and displayed book right now. Quotes are asynchronous. Even full visible support cannot establish immediate execution.
* An **expectation** needs defensible joint frequencies of fills, recovery and favorable surprises. Until those exist, compare conditional outcomes and the break-even mix. A deeper book or a smaller ratio denominator supplies no probability.
* A **realization** requires reconciled wallet and gold movements. Marking retained items in Divine units is a valuation convention. Record which assets actually changed hands. Keep partial, uncollected, abandoned and unresolved attempts visible separately and include them in sensitivity ranges.

## Replay a decision

1. Freeze the alert's terms, books, fees, rates, quote times, free wallet and gold at the decision. Keep every alternative under one decision ID. Use the [portfolio planner](portfolio.py) and its existing funding and sizing bounds. Run `execution_options.frontier` over a `LimitExchange` for different gold allocations. Preparation can combine owned currencies. Do not require a return to the original holdings.
2. Call `neighbors(market, forecast, index, offers=..., requests=...)` on a zero-based cycle leg. It tries the original offered size and any supplied whole sizes, each visible price boundary and the original price rounded down with a one-unit neighborhood, plus the highest request at or below that price for each possible equal split of the input. This is a local comparison with fixed preparation and exit quantities. It can require additional float. Replan and refresh before considering any changed terms.
3. Compare `trading_div` with `visible_trading_div`. The latter is null unless free units, gross gold, displayed single-limit stock and whole-input sweep all suffice across the route. Each prior request consumes stock on its edge. Inspect `all_legs` for the stock interval from [display precision](market_reliability.py), margin and support after removing the best price. The interval models rounding only. Inspect `delta`, `funding_div`, `portfolio_div` and `capacity` before comparing profits. A negative or unsupported row is a stress case.
4. Freeze alternatives before inspecting later prices. Test each leg against time-matched independent observations. Missing books are unknown. A later quote cannot label a fill. Only use observed cumulative fills as hypothetical common stress inputs for unchosen terms. `execution_costs.lot_probe` tests a hard output cap and an even stricter exact-lot continuation. Better-price fills can violate the latter.
5. On recovery, compare waiting against the incremental proceeds and charges of other exits. Use [exit_options](EXECUTION_OPTIONS.md#manual-recovery) after confirmed collection. Charge earlier fees once in the lifetime result. Ignore future credits for feasibility. Include mistakes in observed totals and attribute them separately.

## Compare repeated attempts

Use `Outcome` with a consistent profit basis in Div, gross fee, observed credits and any measured effort or exposure. `series` computes totals, downside and ratios of totals. Missing active time stays unknown. `paired_cases` accepts explicit counts or weights for joint outcomes. Include scenarios where both orders miss and where the richer order benefits from favorable recovery. Never count unchosen orders as observations.

```python
from execution_economics import Outcome, break_even, paired_cases

rich = Outcome(0.05, 10_000, postings=3)
clean = Outcome(0.04, 9_000, postings=3)
repost = Outcome(0.01, 17_000, postings=4)
thresholds = break_even(rich, repost, clean)
stress = paired_cases([(8, rich, clean), (1, repost, clean), (1, repost, repost)])
```

`break_even` holds the comparator fixed. Solve separately for positive profit difference and for positive difference in profit per gold. For the second, compare mixed profit times comparator gold with comparator profit times mixed gold. Results give the strict winning side of a crossing, every mix, no mix, or a tie. A zero gold denominator leaves efficiency undefined. Stress counts are assumptions.

`schedule` compares chronologically supplied independent opportunities under the same starting resources. Each `Trial` reserves its outside units until release and spends gross fees. The caller supplies a feasible path, its full wallet delta including conversions, and a unique key. Model each competing policy in a separate run. Never share the same depth across overlapping trials. Totals here describe **portfolio** returns. Attribute trading income separately when preparation is present. Turnover is cumulative starting capital deployed divided by initial wallet value, unknown for incompletely priced wallets. Compare blocked units and gold before assigning a missed opportunity. This conservative simulation supplies no future drops, credits, early pickups or availability of the player.

For a corroborated [execution replay](EXECUTION_EVIDENCE.md), `resource_history` uses actual timestamped debits, credits and pickups through the final movement. It integrates the positive shortfall in each opening asset at frozen rates in Div-hours. This measures loss of access to the original units, including composition changes. Newly collected currencies can be used independently. Neither exposure measure is active work.

## Evidence for a future ranking review

* Join Trade Tracking by `attempt_id`, stable order and replacement IDs, decision UTC and forecast version. Keep the original recommendation, alternatives, choice or skip, editor revisions, verified partials, charge and terminal bounds, collection, balances and timed credits. Keep proof references and uncertainty. Only reconciled settlements provide realized labels. Preserve review status and count missing outcomes by reason.
* Align with the execution performance record's decision, commitments and effort. Keep extra postings, cancellations, relists, pickup events and measured active seconds separate. An open window, focus, a terminal wait or a delayed pickup cannot establish attention. Union overlapping active intervals before aggregation.
* Join Market Intelligence by directed pair, capture time and decision time. Preserve level quantities in output units, precision, competing stock units, age at editor and debit, later observations and missing intervals. Retain unchosen and declined opportunities, free resources, other commitments and any evidence of simultaneous play. Repeated frames from one attempt are correlated.
* Compare paired policies on later independent samples with matching market exposure and fixed horizons. Account for selection bias and censored results. Favor a lower quote when its advantage survives credible joint recovery, opportunity and cost scenarios within the available resources. If the conclusion reverses, show the crossing. Review any proposed change before touching live priorities.

Run `python -B -m unittest test_execution_economics test_execution_options test_portfolio test_execution_replay` offline.
