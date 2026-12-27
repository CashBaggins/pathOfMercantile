# Target balance comparison

Use this for a specific purchase or reserve goal. The existing single-holding sale and arbitrage ranking are unchanged. The comparison reads a local profile and writes JSON to stdout. It cannot scan, authorize a trade, submit an order or record a fill.

## Run a comparison

Save a private JSON file outside the checkout. This example aims to have four free Divine Orbs before buying something for three.

```json
{
  "currency": "Divine Orb",
  "amount": 4,
  "spend": 3,
  "rules": {
    "Exalted Orb": {"mode": "exclude"},
    "Chaos Orb": {"mode": "allow", "floor": 10},
    "Orb of Alchemy": {"mode": "if_needed"}
  },
  "fallback": false
}
```

```powershell
python -B .\target_snapshot.py --profile $leagueDirectory --goal $privateGoalFile
```

The league directory contains `my_currency.json` and `live`. The default book is the last processed scan. Adding `--scan N` uses one specific saved scan with **today's saved balances**. A historical replay also needs the opening balances, holds, pending orders, fees and gold from that decision. Use `target_balance.compare` with those inputs for a replay.

- Use full currency names. The target can be Divine, Chaos or Exalted. `need` is the gap after free units already owned. `spend` defaults to zero. A target floor applies after the purchase.
- Unspecified holdings allow funding. A floor protects units of that holding. Exclude protects every opening unit, even during bridge funding. A route can still **buy** that currency and use only its new units. Set `direct_only` to true to compare routes without bridges. Optional `gold_floor` protects a specified balance. Neither applies outside this comparison.
- Use `if_needed` for a secondary source. Only explicit `fallback: true` checks these funds if no complete protected plan was found. Improvements appear separately in `fallback`. Floors and exclusions always apply.
- Verify the exchange for open orders and uncollected output. A blank journal cannot establish that the exchange is clear. Pending attempts reserve their external inputs. Use `committed` for additional units still included in the wallet, e.g. `{"Chaos Orb": 5}`. Avoid double subtraction for escrow. Resolve overlapping commitments first. `uncertain` is an optional list of holdings to withhold.
- Set `awaiting_collection` to true while an unlogged order may fund the gap. It blocks another funding comparison, as does a logged pending receipt of the target. After a partial or changed order, check the remaining listing and refresh the paired wallet and gold. Recalculate from collected units only. Optional `sunk_gold` records what was spent earlier and never reduces current gold again. Retire or update the goal once the purchase is made.

## Read the result

`target_snapshot.review(profile, goal, *, scan_id=None, previous=None)` is the read-only worker entry. Handle unavailable inputs (`OSError` or `ValueError`), ignore superseded responses and require a new review after changes. The loader checks paired wallet history, holds, gold session and changes during calculation. It validates a single desk, request, result and coverage record, including two-sided books, timestamps, depth fingerprints and current fees. Partial coverage contributes only verified markets. The scan ID, session, capture ID, observation times and snapshot ID travel with the result.

| Status | Meaning |
|---|---|
| met | Enough free units were recorded. No conversion modeled. |
| review | At least one protected option covered the gap on saved books. |
| shortfall | Best protected amount found leaves a gap. Partial plans have no post-purchase balances. |
| unknown | Resolve missing evidence or unsettled proceeds before funding. |

Every result requires a manual check. Start with `pairs` for the baseline. A specific alternative has its own `pairs` for a focused market comparison. `missing` lists uncovered direct markets. `extensions` suggests optional extra comparisons. Use the editable market draft for required Divine marks. Manually refresh all relevant markets together and review exact amounts, stock, gold and listings before each decision. Passing `previous` compares exact posted terms with the new shortlist. Even a match carries no selection or guarantee of unchanged depth.

- Read alternatives separately. Each models successive collection. `consumed` counts outside inputs once. `cost_div` marks those inputs at the saved rates. `material_sales` shows separate possible sales with fees, never additional receipts. `after` is the modeled free wallet after spending. `liquid_div` marks the remaining three anchor balances, including protected units. Missing marks yield null. Marks are estimates.
- `gold` on each plan is gross posting cost, `after_gold` is remaining gold and `gold_delta` is extra gold versus a complete one-post direct alternative in that group, or null without one. Future credits are never spendable.
- Each order reports eligible output stock at the posted limit, spread, best-price cushion and sensitivity to losing the entire best level. Extra input after losing that level can be unknown. Neither visible stock nor an exact ratio proves a fill.

## Search limits

The search checks a direct exit or one bridge per path. It can top up owned units, combine two sources at their capacity boundaries into one exit, and combine two distinct exits. Repeated or opposing edges are rejected. Orders must pass the existing whole-unit per-level and single-limit checks. Terminal offers that could buy extra whole target units for the same input are omitted. Extra potential bridge output is flagged and receives no credit.

Target splits through 48 units are enumerated. Larger gaps use size, stock and affordability samples. Each pass checks up to 6,000 candidate lines, retains up to 12 per size for combinations and tests up to 5,000 merges. `limited` flags truncation or sampling. Up to five alternatives for the best covered quantity are shown, starting with a simple path. This bounded comparison cannot establish wallet-wide optimality, real-time liquidity or future fees after recovery.

Run the synthetic tests with `python -B -m unittest test_target_balance`.
