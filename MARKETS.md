# Exchange market research

The hourly data help decide which markets to inspect. They cannot establish an executable price, depth, funding or successful fill. [Discovery and focused verification](ASCAN.md) stay manual. Market data never write wallet rates, trades, alerts or planner settings.

## Choosing the next scan

Run from the desktop checkout. The first command saves a dated research snapshot. The others inspect or test alternatives without recording a recommendation.

~~~powershell
python .\market_discovery.py
python .\market_discovery.py --dry-run --pin "Orb of Alchemy" --exclude "Vaal Orb"
python .\market_discovery.py --dry-run --pin-pair "Orb of Alchemy" "Orb of Annulment" --json
python .\market_discovery.py --selectors
python .\market_validation.py
~~~

The [recommender](market_discovery.py) returns editable physical book sets. The GUI can call `market_discovery.suggest(profile=profile)` on a background thread. Each suggestion has a title, reason, pairs, estimated seconds and incremental seconds. An optional evidence block exposes the factors. Show notices and refresh after another scan completes. Apply a draft through the ordinary desk checks. Accepting a suggestion does not authorize a scan. Use focused verification before considering an order.

- Use repeated **--pin**, **--pin-pair**, **--exclude** and **--exclude-pair** flags for one question. Their Python counterparts are **pinned**, **pin_pairs**, **excluded** and **exclude_pairs**. A pinned currency adds its anchor books. A pair adds that market and required Divine marks. Contradictory requirements fail explicitly. Use the desk editor for an arbitrary book set.
- Use **--watch "Currency A" "Currency B" "Currency C" --note "Reason"** to remember a hypothesis, even without selectors. List each currency once. A single item also works. **--forget ID** hides a watch. **--dry-run** makes no changes. Dated recommendations and manually or automatically watched ideas stay in the private league folder under **live/discovery**. They reserve no scan ID and cannot modify the desk request.
- The recommended basket considers persistent dislocations, common-hour flow, changes in turnover share, verified trade outcomes, portfolio exposure, fees per marked Divine and recent book evidence per additional second. An indirect path can move up after a direct quote deteriorates. A second material can test a strong four-leg path for three extra books. Alternatives include a shorter scan, less-visited material, direct material cross, watch, Vaal comparison and core when distinct and supported. Weights are exploratory. Time estimates use [desk timing](scan_planner.py) and exclude OCR fallback.
- [Recent evidence](market_evidence.py) checks original captures, sessions and accepted results for up to four recent scans. A bounded integer probe distinguishes a quote gap from an example size. It can miss sizes. Promising examples and expensive persistent triangles stay on watch across rotations. A watch identifies the earlier stake and fee, potential shortfalls and later contradictions. The current wallet uses existing marks after holding out uncertain quantities and pending orders. Gold uses the desk's active-session check with its confirmation time and age. Unknown gold stays unknown. Funding conversions and fresh depth must still be checked by the trading engine.
- A missing, stale or mismatched hourly feed leaves controls and eligible watches available with a warning. The first request can take several seconds over the network. The process caches immutable summaries. Old forecasts remain intact. For an older forecast the desktop can reconstruct the extra relationships from its completed hours and labels the result **derived** at request time.

### Which selectors to add

**--selectors --json** returns the [independent catalog audit](market_coverage.py), including inactive variants, one-sided activity, unrecognized market IDs and items missing fees. It scores activity, joint anchor flow, persistence, partner opportunities, historical turnover share, verified usage, documented crafting sinks, unit costs and confirmed portfolio exposure before annotating missing capabilities. An absent quantity is unknown. A file and fee establish draft eligibility only. Verify exact identities and both selector directions independently. Never merge named variants or substitute a related tier.

Qualitative uses are dated hypotheses. Examples include [Battle](https://poe2db.tw/us/Perfect_Essence_of_Battle), [Opulence](https://poe2db.tw/us/Greater_Essence_of_Opulence), [Hysteria](https://poe2db.tw/us/Essence_of_Hysteria), [Ferocity](https://poe2db.tw/us/Potent_Liquid_Ferocity), the [Suffering reforge chain](https://poe2db.tw/us/Concentrated_Liquid_Suffering), [attack catalysts](https://www.poe2wiki.net/wiki/Reaver_Catalyst), [Forgemarks](https://vaalcore.com/reference/items/sanguine-iron) and [Abyss crafting](https://www.youtube.com/watch?v=GZzCBMEJWRY). Review these annotations after [mechanic changes](https://poe2db.tw/us/Version_1.0.0). Retire obsolete uses and rotate out weak activity. A bench recipe does not imply a fill.

### Measuring discovery

[Prospective validation](market_validation.py) uses the last intact same-league recommendation generated before the next plan and its first capture, within two hours of the data boundary. It only scores portfolio-policy discoveries with saved inputs. It separately replays the captured markets, controls and each fully observed suggestion with just that subset's funding books. It uses the saved wallet, exclusions, outstanding commitments, fees and gold. Missing books stay unobserved. A measured zero is a distinct result.

Use **--json** for modeled opportunity counts, stake and funding orders, best Divine surplus and efficiency, incremental value per estimated second and linked refresh and trade-journal outcomes. The engine timestamp measures arrival at analysis. Plan-to-result time also includes sizing and depends on original filesystem timestamps. Disregard that duration on restored copies. A surviving refresh still requires execution evidence. Search bounds and different funding options can change the winner. These conditional comparisons cannot establish the value of never-scanned markets. Deliberately rotate controls and exploration before making claims about performance.

## Desktop PowerShell

For an existing [NAS archive](GOLD.md#scheduled-archive), run this once from the desktop checkout to install or update the market worker. The next new forecast includes the v2 relationships in the existing JSON payload. No historical forecasts need replacing.

```powershell
python .\automation.py markets
```

Enter SSH and sudo credentials privately in the terminal. This verifies the profile, stages a checksummed release, builds the research and maintenance images, adds the PostgreSQL table and views, then starts those two containers. It leaves the database, scheduled desktop job, wallet collector, laptop and gameplay session alone. Full `install` includes these components on a new deployment. `prices` updates only the wallet collector.

```powershell
python .\automation.py market-report
python .\automation.py status
python .\market_study.py
python .\market_study.py --retrospective
```

- **market-report** shows completed hours and PostgreSQL receipts. Allow a maintenance cycle every five minutes for each 32 queued files. Hours reflect downloaded digests, including quiet hours. A forecast appears after 24 consecutive complete hours with sufficient anchor activity. Only the current hour boundary is displayed. A heartbeat older than 15 minutes suppresses the screen. UTC timestamps include offsets.
- **status** also checks the wallet, desktop queue, prices and backups. A missing market installation is informational for the other jobs. Inspect missing hours, retry times, stale status or archive errors before relying on research.
- **market_study** reads saved exchange books on the laptop share and desktop scan records. By default it uses only forecasts recorded before the scan, allowing a 60-second navigation buffer and at most one previous hour boundary. No eligible comparisons is normal at first.
- **--retrospective** reconstructs the prior 24 completed hours using downloaded data, ignoring when those files first arrived. This is a sensitivity study. It cannot prove that an input was available at the original decision time. It never writes historical forecasts.

## Reading the screen

D, E and C stand for Divine, Exalted and Chaos. For item X and anchors A/B, the signed gap is the ratio of A per B implied via X to the direct A per B ratio, less one. Positive favors B → X → A over the direct conversion in the aggregate. Negative favors the other direction. Each observation uses the two actual traded unit totals in the same hour. Neither side of the live order book can be inferred from that average.

The [signal calculation](market_signals.py) requires both legs and the direct comparison to trade at least 5 Divine-equivalent in that hour. It converts the anchor side once using that hour’s traded ratio against Divine. The screen compares six- and 24-hour median log gaps. It requires at least four and 18 qualifying hours respectively, including the latest, with matching signs. Priority is the smaller absolute gap less the 24-hour median absolute deviation, floored at zero. The report converts gaps to percentages and displays one relationship per item with median weakest flow of at least 50 D/hour. These are exploration thresholds. A large gap can reflect a costly spread, unusual lot sizes or dissimilar times of trading. The screen does not check affordability. A template file is not proof of a working selector.

The stored research also includes less active observations and, where a full week exists, the item’s latest share of total non-anchor turnover through D, E and C divided by its median share on days one through five. Missing or zero baseline share has no ratio. [RePoE](https://repoe-fork.github.io/poe2/) supplies display names. All identities and orientation come from the [GGG exchange feed](https://www.pathofexile.com/developer/docs/reference#currencyexchange). A catalog failure leaves the last good names available and unknown IDs intact.

The v2 forecast also compares B → X → A → Y → B using just the common hours of four anchor legs, and A → X → Y → A when a material cross trades. For a direct cross use the lower of its two same-hour marks in the chosen anchor. Both screens use the same persistence rules. The archive keeps the underlying hourly paths, leading partners and material crosses independently of desktop selectors.

## Earlier fixed-budget study

[Study code](market_study.py) compares the first observation of a triangle per digest hour. It excludes refreshes from the first-choice comparison. Eligible labels need a normal scan wallet entry, complete validated sides, rates for every leg, and a result within 120 seconds of the first book. It keeps missing observations out of the denominator. Only captured markets can be evaluated.

- Compare direction at the best quotes, then use up to five levels with the same integer simulation, competing stock interpretation, sizing grid and held balances as the engine. All three legs must complete with the initial quantity restored. Direct Divine marks value residual units. For comparability, this experiment caps owned D at one and fees at 50,000 gold. It models no funding conversions. It does not alter trading limits.
- For the first multi-triangle scan per hour, compare the most active triangle, the most persistent gap, a gap adjusted for prior execution friction and an Alchemy–Exalted–Chaos control where present. All use the same direction rule. Friction is the difference between the absolute hourly log gap and the log product of the three available directional rates at capture. Subtract the median from earlier hours on that directed route. With no history assign zero adjusted score. Break ties by flow.
- Each selection tests the best gold efficiency among its simulated sizes and rotations. Zero outcomes contribute zero modeled surplus and no assumed order fees. Sum modeled gains and fees separately. Median Divine per million gold includes misses. No statistic here represents actual profit. One held-out refresh or a journal entry is a different observation. Look for repeated lift across independent sessions and compare realized fills before considering integration.

## Storage and recovery

The NAS market worker polls every minute. It requests at most twelve missing hours per pass, newest first, with a two-second gap between requests. It keeps cooldowns across restarts and honors Retry-After. An unchanged cursor waits until the next boundary. Unavailable hours are recorded and retried later. It ignores the current incomplete hour and bounds history by the league profile. No interpolation occurs. A nonempty realm page with no entries for the league is a valid empty hour.

Within the archive share, `automation/markets/<series>/` contains immutable compressed `hours` and `forecasts`, plus the name catalog and worker status. The series key includes realm, league and start. A forecast records when it was generated, even after backfill. Storage is independent of the daily reference snapshots.

Maintenance reads these files through a read-only mount into `market_research`. PostgreSQL checks the series, kind and slot identity. `exchange_pair_hours` exposes both traded volumes and the stock and ratio extrema in the original orientation. `market_forecasts` exposes forecast publication time and hypothesis rows. Limit a query by league, league start and UTC window. Use `fetched_at` or `published_at` for as-of work. Never combine independent extrema into a synthetic executable book.

The existing daily PostgreSQL backup includes the new table. The restore drill checks its row count for new dumps. Previously completed dumps are left intact. Retain the research files. After a database restoration, maintenance automatically discovers missing slots and resubmits them. Preserve any conflicting file for investigation. No scheduled desktop task or manual daily backfill is required.
