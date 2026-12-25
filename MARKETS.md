# Exchange market research

The hourly data help decide which markets to inspect. They cannot establish an executable price, depth, funding or successful fill. [Discovery and focused verification](ASCAN.md) stay manual. Market data never write wallet rates, trades, alerts or planner settings.

## What to scan next

[Arbitrage Alert](ASCAN.md#active-checklist-and-available-presets) uses [sequencing](market_sequence.py) for read-only discovery advice. The [desktop worker](desk_sequence.py) requests an initial recommendation and updates it after accepted results, editor changes, new hours and resource changes. The [comparison panel](sequence_panel.py) stages only editable searches. With no explicit preference, Intelligent takes the first entry from `recommendations` once on an untouched startup with current hourly data. Broad takes only the provider's pooled expansion. Open catalog can lead Intelligent independently. Either can be unavailable. The legacy ten books are an explicit desk preset only. A later response never replaces an existing selection. Ranking remains experimental. The CLI preview below shows three leading searches, a broader mix and a repeat when available. JSON includes all alternatives. Keep the output private.

~~~powershell
python .\market_sequence.py
python .\market_sequence.py --theme essences --theme emotions
python .\market_sequence.py --prefer "Omen of Light" --json
~~~

Start with the previous **accepted discovery**. A same-session candidate can warrant a focused refresh first. A failed or absent capture provides no evidence against a market. A failed refresh counts only for an exact selection from the preceding discovery in the same session. Survival means the engine still found a solution, possibly at revised terms. Only verified journal results contribute a small separate signed outcome signal. Missing executions, balances and liquidity stay unknown.

Under the classic CLI policy, for recent productive searches, try retaining the books behind the candidates and standalone size examples, including required marks and comparison books. Drop failed hypotheses from that carry-forward step and try a new material. This preference lasts one hour after analysis, an experimental research horizon. **Every proposed book is captured again.** A focused refresh and manual execution remain separate decisions. If the session is unknown, session counts and the candidate review prompt are unavailable.

For fresh themes, rank eligible materials using current activity, turnover share when available, weaker-leg flow, persistent differences, exposure, saved interests, previous tests and outcomes. Recent individual captures and repeated session visits reduce priority, especially after unproductive searches. Gold and capital checks flag expensive cases at observed sizes or unit prices. They do not size or fund an order. Unknown gold is never approval to trade.

Compare prefixes at every breadth using the total score divided by grouped capture seconds. This score is a research heuristic. It has no currency units and does not estimate profit or fill probability. The unrestricted mix competes separately because it can pick the leading materials across categories. Divine valuation books and eligible Exalted and Chaos comparisons are included. Vaal competes like any other material. The full theme editor remains available at any breadth.

### Adaptive selection

Run `python .\market_sequence.py --policy adaptive` for a private comparison. The desktop requests adaptive recommendations and checks the response policy. The standalone CLI keeps classic as its default for historical comparisons. Both use the same hourly research, accepted books, selector and fee checks, and draft validation. Neither command initiates a scan.

The [adaptive policy](market_policy.py) separates three decisions.

| Decision | Evidence and scope |
| --- | --- |
| Regular discovery | The unrestricted catalog competes directly with named themes on grouped capture time. Each material earns credit for its strongest eligible comparison. No material is mandatory beyond available core and valuation dependencies. |
| Optional exploration | Inspect an untested or growing comparison, extend a recent candidate with a new market, or revisit a previously verified route. A newer failure on the same directed circuit retires that revisit. A failure on one candidate does not label unrelated leads as failed. |
| Background research | The common hourly screen includes uninstalled markets. Rising turnover share with a recent gap above dispersion and at least four qualifying recent hours can surface in research before the gap is persistent. Eligibility and a research signal alone never establish a trade. |

**How ranking works.** Compare turnover and persistent discrepancies with the medians of positive hourly screens using the same two anchors. This includes uniquely identified markets without selectors. Keep flow, persistence, coverage and cost on one path. The inherited hourly filter requires at least 5 Div equivalent on each side, 18 qualifying hours in 24, four in the last six, current participation and agreement in direction after discounting dispersion. Regular suggestions also require typical or stronger flow for those anchors, or rising turnover share. Missing weekly history is neutral. Old theme recipes still define manual groups. Named crafting notes, raw example counts and legacy control baskets get no ranking bonus.

Relative evidence uses `x / (x + reference)` so equal values score one half and outliers saturate. Multiply the path factors and history discounts before comparing search prefixes per estimated second. Fee intensity sums receipt fees divided by marked unit prices around the comparison, relative to the core circuit. Gold constrains approximate turnover and an expensive single unit reduces room for other orders. These are continuous screening proxies. Unknown balances remove that adjustment and remain unknown. Actual integer quantities, funding, residuals, depth and gold require the engine and new books.

Count at most one standalone trial per material per complete discovery. A discovery hit remains a hit when its selected opportunity disappears. A completed negative check still shows zero in `refresh_retention`, but does not enter the material-wide verification multiplier. Comparable surviving revisions and verified journal outcomes retain at most the smaller fraction of quoted surplus and gold efficiency, capped at one. Extra postings discount settlement evidence by planned over actual order count. Preserve partial and cancelled counts separately. Missing receipts and time away from the game have no penalty. A multi-material outcome describes the joint route. Never sum material totals across a portfolio.

**Failed checks.** For the matching hourly triangle only, `comparison.factors.miss` reduces research priority by at most 1%. The sign of the hourly gap identifies the direction. Starting rotations match, reversed routes, other anchors and material crosses do not. Only the latest usable direct check of a directed circuit counts. A later successful check clears the adjustment. This does not remove a market, change trade rankings or replace focused verification.

The reduction is `0.01 × capacity/(capacity + stake) × pass/(pass + delay) / (1 + age in days)`. Stake is the selected starting quantity marked in Div. Capacity is current marked capital limited by estimated turnover affordable with gold when known. Discovery has no new order size, so a large old size relative to current resources carries less weight. Pass is estimated grouped seconds for the required books. Delay is the longest same-book recapture gap across those dependencies. Age runs from the completed check. These are deliberately conservative advisory weights, not fitted probabilities or expiry rules.

Missing clocks, unresolved results, budget conflicts, extra funding legs and larger circuits supply no miss adjustment. Only a complete direct refresh of the immediately preceding discovery with matching session and selection can supply a negative label. Tracker and saved-choice rechecks (`recheck` and `discovery_ref`) are separate observations. Never infer their origin from matching terms or the last scan number.

The history discounts use one neutral observation and weight each dated trial by `1 / (1 + age in days)`. Recent book overlap fades on the hourly research clock. These horizons, peer comparisons and the multiplicative weights are hypotheses. Without current research, only prior evidence or explicit requests can produce an exploratory draft. Recheck all books. No fixed lifetime turns an old price into executable depth.

**Integration.** Pass `policy="adaptive"` to `recommend` or offline `sequence`. Keep the contract below. For offline outcomes pass `inputs["settlements"] = market_policy.journal(rows, now)` with records available at that decision. The returned `market-sequence/1` adds `policy`, `role` on ranked choices and additions, and nullable `lean`, `exploration`, `related` and `revisit` choices. Validate them like other drafts. The shorter choice lists `omitted` secondary comparisons. The broader `pooled` choice combines the leading two distinct alternatives and the probe, sharing dependencies. Explicit theme, mix and priority requests stay separate from these automatic alternatives. Saved interests break ties. Pins, exclusions, repeat and keep retain their existing meanings.

In adaptive mode label kind `explore` as the open catalog when it competes for first place. Reserve Broad for the wider search where available. Show the full `materials[item].comparison`, `comparisons` and `policy_history` for diagnostics. The keys inside `factors` are policy-specific. `background.unsupported` and `background.rising` are informational only. The desktop lists the optional drafts under Alternatives, with diagnostics below the market changes.

### GUI & Scans sequencing contract

1. After an accepted result, call `market_sequence.recommend(session=desk_id, base=editor_doc, policy="adaptive")` off the UI thread. Supply the actual desk session, including after a refresh. Pass the complete editor document with its pins and exclusions. Without a base the most recent compatible discovery is the reference. Use `keep=True` to retain all editor books. Optional `include` lists theme IDs, `mix` supplies a custom pool and `prefer` prioritizes named materials in order. Preferences never override exclusions. Saved searches and visible manual watches give a small preference without pinning their contents.
2. Match `schema == "market-sequence/1"`, league, session, `previous` scan index and editor revision before showing or applying the result. Discard superseded responses. Show `notices`, `data_through`, `missing_hours`, `resources`, `unavailable` and `skipped`. Recompute after a new result, research hour or resource change. Age values are relative to `generated`. Do not label an old answer current during a refresh.
3. If present, `review` identifies a discovery for the existing candidate viewer. It is never an order or a refresh request. Show `recommendations[0]` when available, **Repeat** from `repeat`, other ranked themes, `pooled` and `saved`. Each choice has an editable `draft`, estimated `seconds`, `added` and `removed` pairs. Present the draft reason, any `pressure` and the proposed changes before replacing an editor copy. Empty lists and null choices are valid.
4. For an incremental edit, show `additions` for whole materials or `markets` for a targeted comparison. Show all `add` pairs, including missing marks, and `extra_seconds`. Use `market_sequence.extend(result, row["add"])` to get the edited copy. Recompute group timing after combining offers. `materials` and `book_history` explain the evidence. Compare scores only within the same list. The user controls edits, saves, repeats, scan initiation, verification and trading.
5. For offline comparisons use `sequence(inputs=..., now=..., session=...)` with only observations available at that decision. Record alternatives offered, actual selections and overrides, captured scope, duration and missing observations. Compare matched route coverage and standalone size examples separately from funded previews, surviving refreshes and verified settlements. Replaying manually chosen books cannot reveal the return of unobserved alternatives.

## Themed searches for review

[Market themes](market_themes.py) prints private JSON without starting a scan, editing a preset, reserving an ID or writing a watch. The live desk keeps its current behavior. Run from the desktop checkout.

~~~powershell
python .\market_themes.py rare --pair "Orb of Annulment" "Perfect Exalted Orb"
python .\market_themes.py craft --pair "Orb of Annulment" "Perfect Exalted Orb"
python .\market_themes.py mixed --strategy revisit
python .\market_themes.py craft --prefer "Perfect Exalted Orb"
python .\market_themes.py omens perfect --style lean
python .\market_themes.py emotions --extra "Orb of Annulment"
python .\market_themes.py essences
python .\market_themes.py explore --strategy explore
~~~

The first two examples test a narrow and a wider crafting question with the same explicit cross. `rare` adds Annulment, Perfect Exalted and Perfect Chaos. Use `--pair` to retain a specific market or `--extra` for a material against the selected anchors. Exclusions still apply. These examples require the corresponding selectors and fees.

Combine themes by listing them together. `mixed` combines Perfect Exalted, Perfect Chaos, Annulment, Light and Whittling. `craft` keeps the two Perfect orbs, Annulment and Whittling and adds Perfect Augmentation and Abyssal Echoes. Other choices include `greater`, `removal`, `desecration`, `reforge`, `finishing`, `forgemarks`, `catalysts` and `alloys`. The `explore` theme spans the eligible catalog, including little-used items. Use its ranked steps to pick a subset. Selector availability changes with the checkout. Inspect `research_only` for missing fees, selectors and ambiguous identities. No automatic substitutions.

**Anchor policy.** Core connects Divine, Exalted and Chaos. Each addition includes its Divine valuation book. The default `full` adds both Exalted and Chaos crosses where allowed. `lean` chooses one using incremental evidence. `ex` and `chaos` specify which one. Two materials sharing two anchors already admit a four-leg path. Direct material crosses are optional, priced individually against the whole draft. Each needs observed hourly support or earlier sized evidence. Custom markets remain editable. Times include grouping and pins under the existing desk estimator, excluding fallback OCR and variable solver time. They impose no cutoff.

**How to interpret the order.** Repeated `--prefer` names lead the expansion order. Pins control actual desk priority. `balanced` compares existing catalog scores, common-hour activity and persistent discrepancies, breadth of newly visible paths, earlier size examples, novelty and resource warnings per incremental estimated second. The network bonus saturates because paths share legs. `active_paths` counts distinct physical hypotheses with qualifying hourly evidence, even if the gap has since disappeared. `paths_per_minute` is incremental coverage. Neither measure predicts fills. Cross scores compare crosses with each other. An experiment counts as tested if at least one new cross and its marks were observed together. An example must use an added book and have every mark in that scan. Earlier fees and the cost of receiving one unit can flag gold pressure. An expensive unit stays in the theme. Unknown resources remain unknown.

The `explore` strategy prioritizes fewer overlapping tests. Both it and `balanced` inspect up to four recent accepted observations. `revisit` reads available accepted desk history in the current league and prioritizes the number of scans with a standalone sized example for that material, then appearances. It favors repeatedly sampled markets. Treat all three as experiments. A missing current forecast leaves a dated-data warning and removes hourly signals. The research CLI never fills gaps with older forecasts.

### GUI & Scans handoff

1. Call `market_themes.suggest(["omens", "perfect"], base=doc, style="full", strategy="balanced")` off the UI thread after a user request. Pass the editor document or load a copy via `--saved "Name"`. Keep results tied to the same league, scan index and editor revision. Discard superseded responses. Show notices, data cutoff, resource ages, skipped items and research-only markets.
2. Offer the full `draft` or `market_themes.prefix(result, n)` for any number of material steps. Show additional and cumulative seconds. For an individually accepted cross, pass `crosses=[row["pair"]]` to `prefix` and recompute the final grouped time. If `draft` is null there is no addition to offer. Keep the complete document, including pins and exclusions. Converting through `from_suggestion` would lose those fields. Leave edits, saving and starting the scan to the player.
3. The desk pre-reads arriving discovery images. Candidate review starts after the terminal OCR result. Progressive candidate presentation remains a proposal. Only consider validated same-session, same-scan books, with route, funding, direct alternatives and valuation inputs present. Recompute on the prefix with then-known resources. Report pending books and age by leg. A player may prefer to finish or explicitly request a separate focused check. Never stop early on the first gap, publish partial results as executable, or reuse broad quotes for orders.
4. Compare policies on identical observed books and elapsed capture time. Record scope offered, edits, accepted scope, observation failures, skipped alternatives, first eligible candidate, later improvements, verification losses and eventual outcomes. A missing book or an unattempted order has unknown outcome. Keep the separate controlled exploration sample and respect manual choices.

## Choosing the next scan

Run from the desktop checkout. The first command saves a dated research snapshot. The others inspect or test alternatives without recording a recommendation.

~~~powershell
python .\market_discovery.py
python .\market_discovery.py --dry-run --pin "Orb of Alchemy" --exclude "Vaal Orb"
python .\market_discovery.py --dry-run --pin-pair "Orb of Alchemy" "Orb of Annulment" --json
python .\market_discovery.py --selectors
python .\market_validation.py
~~~

The earlier [recommender](market_discovery.py) returns editable physical book sets through `market_discovery.suggest(profile=profile)`. Each suggestion has a title, reason, pairs, estimated seconds and incremental seconds. An optional evidence block exposes the factors. The desk now uses the sequencing contract above. Accepting a suggestion does not authorize a scan. Use focused verification before considering an order.

- Use repeated **--pin**, **--pin-pair**, **--exclude** and **--exclude-pair** flags for one question. Their Python counterparts are **pinned**, **pin_pairs**, **excluded** and **exclude_pairs**. A pinned currency adds its anchor books. A pair adds that market and required Divine marks. Contradictory requirements fail explicitly. Use the desk editor for an arbitrary book set.
- Use **--watch "Currency A" "Currency B" "Currency C" --note "Reason"** to remember a hypothesis, even without selectors. List each currency once. A single item also works. **--forget ID** hides a watch. **--dry-run** makes no changes. Dated recommendations and manually or automatically watched ideas stay in the private league folder under **live/discovery**. They reserve no scan ID and cannot modify the desk request.
- The recommended basket considers persistent dislocations, common-hour flow, changes in turnover share, verified trade outcomes, portfolio exposure, fees per marked Divine and recent book evidence per additional second. An indirect path can move up after a direct quote deteriorates. A second material can test a strong four-leg path for three extra books. Alternatives include a shorter scan, less-visited material, direct material cross, watch, Vaal comparison and core when distinct and supported. Weights are exploratory. Time estimates use [desk timing](scan_planner.py) and exclude OCR fallback.
- [Recent evidence](market_evidence.py) checks original captures, sessions and accepted results for up to four recent scans. A bounded integer probe distinguishes a quote gap from an example size. It can miss sizes. Promising examples and expensive persistent triangles stay on watch across rotations. A watch identifies the earlier stake and fee, potential shortfalls and later contradictions. The current wallet uses existing marks after holding out uncertain quantities and pending orders. Gold uses the desk's active-session check with its confirmation time and age. Unknown gold stays unknown. Funding conversions and fresh depth must still be checked by the trading engine.
- A missing, stale or mismatched hourly feed leaves controls and eligible watches available with a warning. The first request can take several seconds over the network. The process caches immutable summaries. Old forecasts remain intact. For an older forecast the desktop can reconstruct the extra relationships from its completed hours and labels the result **derived** at request time.

### Which selectors to add

**--selectors --json** returns the [independent catalog audit](market_coverage.py), including inactive variants, one-sided activity, unrecognized market IDs and items missing fees. It scores activity, joint anchor flow, persistence, partner opportunities, historical turnover share, verified usage, documented crafting sinks, unit costs and confirmed portfolio exposure before annotating missing capabilities. An absent quantity is unknown. A file and fee establish draft eligibility only. Verify exact identities and both selector directions independently. Never merge named variants or substitute a related tier.

Qualitative uses are dated hypotheses. Examples include [Battle](https://poe2db.tw/us/Perfect_Essence_of_Battle), [Opulence](https://poe2db.tw/us/Greater_Essence_of_Opulence), [Hysteria](https://poe2db.tw/us/Essence_of_Hysteria), [Ferocity](https://poe2db.tw/us/Potent_Liquid_Ferocity), the [Suffering reforge chain](https://poe2db.tw/us/Concentrated_Liquid_Suffering), [attack catalysts](https://www.poe2wiki.net/wiki/Reaver_Catalyst), [Forgemarks](https://vaalcore.com/reference/items/sanguine-iron) and [Abyss crafting](https://www.youtube.com/watch?v=GZzCBMEJWRY). Review these annotations after [mechanic changes](https://poe2db.tw/us/Version_1.0.0). Retire obsolete uses and rotate out weak activity. A bench recipe does not imply a fill.

### Measuring discovery

Two optional research commands print JSON to the console. Both leave the saved search, watch list, live scanner and ledger alone. Keep exported results private.

~~~powershell
python .\market_validation.py --rotate "Vaal Orb"
python .\market_validation.py --audit
~~~

**Measure discovery depth on demand.** Run `python .\market_validation.py --audit` after a completed discovery and again after any focused checks. This reads the retained desk plans, accepted exchange captures and journal. No recording, running game, new collection service or manual trade entry is required. Keep exports private. For a prospective comparison, save the first output before seeing the next decision and retain the same rule across later sessions.

Each complete discovery has a `depth_sensitivity` list in original candidate order, including unchecked rows. For each directed cycle, `top_margin` is the product of the best output rates minus one. Replace each leg separately with its next distinct worse price, removing all tied best levels. Record the lowest margin, the sensitive leg and whether the positive edge disappears (`loses_edge`). Missing depth stays unknown. This measures marginal price exposure only. It excludes size, funding and fees, and never changes suggestions, alerts or order eligibility.

Match by league, session, discovery scan, result time and exact saved choice (one-based audit rank). Group duplicate rotations of one directed circuit when counting exposures. Keep partial and unobserved scans separate. Compare like execution models, delay, size and available depth. Report discoveries, linked fresh checks, retained absolute Div and Div per million gold, then verified settlements separately. An unchecked candidate has no confirmation label. A chained recheck retains its saved reference in the audit, with the original zero-based index, outside adjacent comparisons.

**Rotate a material.** Choose a supported currency outside Divine, Exalted and Chaos as a control. Keep the six books among those four currencies. Compare adding one material against Divine and Exalted. Each supported alternative has an editable eight-book draft, estimated additional seconds and the cost of including its Chaos book too. The player decides what to keep and when to scan. Use the existing editor for other crosses, pins or substitutions.

The comparison requires a current hourly board. It lists single-identity materials with a qualifying Divine/Exalted signal record, including rows with zero persistence. Unsupported rows stay visible without drafts. Use the independent selector audit for other anchor combinations and inactive items. Fewer recent observations come first for exploration, then more sized examples, more common hours, higher weaker-market flow and name. Recent evidence covers at most four accepted desk results. An empty observation list means untested in that window. Unit marks and sized examples do not establish available capital, gold, a live price or profit.

**Partial discoveries.** The [desk](ASCAN.md#repairing-a-discovery) records verification separately from the requested basket. The audit retains verified, usable and requested counts, gaps and independent candidates. Partial coverage stays outside complete observations and prospective scores. It cannot count as a failed trade or a zero-return comparison. A repair is a separate observation. A complete focused check can retain its link to the earlier discovery.

**Audit decision history.** This view includes manual plans and pending or incomplete decisions, even outside the prospective forecast cohort below. It checks accepted captures and retains candidates, missing draft books, exact skip evidence and matching journal statuses. A draft preceding a scan does not establish that it caused the choice. No journal match leaves execution unknown. Plans without saved previews cannot be tested at their original quantities. A uniquely selected preview from the immediately preceding discovery in the same desk session can be compared to the refresh using unchanged quantities in `original_at_refresh`. Inspect revised orders separately. A profitable revised route can have different terms on every leg.

The [quote check](market_reliability.py) reports each book's age at the saved result timestamp. Add the observed interval to posting separately. Levels are normalized to take units per give unit. `qualifying_shown` brackets displayed stock in take units at the requested limit, allowing half a display tick on the larger ratio before inversion. `cheaper_shown` counts strictly better competing supply in give units. `sweep` reuses the portfolio fill model. `sweep_without_best` removes every tie at the best price. These are independent leg diagnostics. Repeated uses of one direction remain unknown. The execution engine owns whole-route feasibility, shared depth and funding.

`inspect_first` contains zero-based leg indices. It prioritizes missing evidence, short sweeps, dependence on prices below the requested limit, then reliance on the best level. Within each group the smallest stock cushion and oldest observation come first. Treat this as a hypothesis for manual review. It provides neither a probability of filling nor an expiry time. Preserve the focused refresh and all required comparisons.

For prospective comparisons retain the considered alternatives, their observation coverage and the reason for selection, including overrides. Measure discoveries per additional capture second, unchanged terms versus revised surplus, and actual attempts separately. Use [execution evidence](EXECUTION_EVIDENCE.md) for matching delay, unresolved bounds, terminal status, pickup lag, replacements, credits and settlement. A completed listing may return unsold input. Count each actual conversion once. Keep collection delay out of liquidity estimates and classify missing follow-up separately from a measured zero.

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

- **market-report** shows completed hours and PostgreSQL receipts. Allow a maintenance cycle every five minutes for each 32 queued files. Hours reflect downloaded digests, including quiet hours. A full forecast needs 24 consecutive complete hours with sufficient anchor activity. The report shows the last full cutoff and flags any separate partial discovery screen. It lists signals only for a current full forecast. A heartbeat older than 15 minutes suppresses the screen. UTC timestamps include offsets.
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

The NAS market worker polls every minute. It requests at most twelve missing hours per pass, newest first, with a two-second gap between requests. It keeps cooldowns across restarts and honors Retry-After. An unchanged cursor waits until the next boundary. The worker records the HTTP status, attempt count and timestamps for missing pages. For a 404 on a slot less than a day old, it waits five minutes, then fifteen, then an hour between attempts. Older 404s and 410s retry daily. Externally restored slots clear from the deferred list on reconciliation. It ignores the current incomplete hour and bounds history by the league profile. No interpolation occurs. A nonempty realm page with no entries for the league is a valid empty hour.

**Degraded discovery.** A fresh worker can publish a separate `partial` screen for exactly one missing, nonlatest slot in the trailing 24 hours. Current anchor data and the usual signal thresholds are still required. The gap retains its position even in the six-hour window. Weekly turnover-share comparisons are disabled. Only discovery callers displaying the 23/24 notice and missing UTC hour may use it. A missing latest hour, multiple gaps, a stale worker or the wrong cutoff disables hourly guidance. Manual editing and accepted scan evidence remain available.

`market-report` keeps the coverage warning visible. The last complete forecast stays dated. Recovery can publish a separate full forecast for the current boundary at the actual publication time. It never substitutes a later observation for a missing hour or backdates missed forecasts. Partial files stay outside the strict archive import and prospective comparisons. Retain them on the share for audit. The worker and maintenance upgrade uses the desktop command above and requires private NAS authorization.

Within the archive share, `automation/markets/<series>/` contains immutable compressed `hours` and `forecasts`, plus the name catalog and worker status. The series key includes realm, league and start. A forecast records when it was generated, even after backfill. Storage is independent of the daily reference snapshots.

Maintenance reads these files through a read-only mount into `market_research`. PostgreSQL checks the series, kind and slot identity. `exchange_pair_hours` exposes both traded volumes and the stock and ratio extrema in the original orientation. `market_forecasts` exposes forecast publication time and hypothesis rows. Limit a query by league, league start and UTC window. Use `fetched_at` or `published_at` for as-of work. Never combine independent extrema into a synthetic executable book.

The existing daily PostgreSQL backup includes the new table. The restore drill checks its row count for new dumps. Previously completed dumps are left intact. Retain the research files. After a database restoration, maintenance automatically discovers missing slots and resubmits them. Preserve any conflicting file for investigation. No scheduled desktop task or manual daily backfill is required.
