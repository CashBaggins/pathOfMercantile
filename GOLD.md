# Campaign gold and the private archive

## Desktop

See [recorder persistence and recovery](GOLD_PERSISTENCE.md) for contention handling, delayed checkpoints and supervisor signals.

For ordinary play, run [`python .\session.py start`](ASCAN.md#desktop-sessions) from the desktop checkout. It waits for the game, starts both trackers and closes them when that game process exits. The next ordinary launch starts fresh. The [restart guide](ASCAN.md#what-to-restart) distinguishes the display, ascan, recorder and laptop. The archive task runs independently.

**Atlas copies.** With the Atlas open and the game focused, copy the Waystone you plan to use from inventory or the map device. The last saved Waystone supersedes the previous selection. Copy each active tablet once to initialize its uses, and again on replacement or to correct its count. The prompter confirms saved copies on its normal refresh. Copies outside the Atlas and the separate Collect Maps workflow do not declare a setup.

The next distinct ordinary map entry consumes the pending selection for tracking. Each such entry deducts one estimated use from each declared tablet even if the next stone was not copied. Returning to the same layout costs nothing. At zero the tablet is marked expired. This assumes participation and ordinary consumption. There is no slot detection or automatic game input. Recopy after untracked play, swaps or saved uses. Identical tablet profiles refresh a single count. Up to three recent profiles are tracked. Tablet estimates follow the watched player across sessions in the league. A pending stone does not carry to a new session. This display estimate is separate from historical proof of actual installation or consumption.

**Gold alone.** Standalone `python .\campaign_gold.py --watch` starts a recorder and seven widgets immediately, even while waiting for the game. Use `--no-overlay` to omit the widgets. A standalone launch by itself supplies no ascan bag feed. Ctrl+C in that terminal, `python .\campaign_gold.py --stop` or exit of the attached game ends observation. A standalone display follows its recorder.

**Combined session.** The display follows the supervisor and can continue showing independent currency updates during a recorder failure. Stopping gold alone keeps the display and ascan running. Use [single-component recovery](ASCAN.md#recover-one-component-during-play) while the same game is running. The recorder confirms its ID after taking its exclusive lock and opening the session. The supervisor can then use `--recover-interrupted` with that exact ID if the latest record was left open by a crash. A superseding session or a checkpoint ahead of the requested start prevents resume. Routine `--resume-session` still requires a stopped record.

**Wallet and character scope.** A recording assumes one wallet and one league. Stop and start fresh before switching to an unrelated wallet. Gold, bag and area history have no automatic character identifier. `POM_CHARACTER` selects only the XP log messages for the display. Set it before launching for another character. A session ID alone cannot prove who played. A normal focus change clears incomplete samples but keeps the last confirmed balance, as do menus and zoning. The first confirmed reading in a new session sets its baseline.

For a standalone recorder upgrade during play, stop it and use `python .\campaign_gold.py --watch --resume-session ID` with the latest stopped gold session ID and the same wallet. The opening and last confirmed balance survive. Downtime counts as unobserved and the first confirmed difference spans an interruption. For a combined launcher use [its resume command](ASCAN.md#what-to-restart).

The reader expects the English inventory at 2560 × 1440 on Windows. The unobstructed 150 × 60 inventory wallet region supplies the gold ledger. While the game has focus the observer also checks a heading region in towns and hideouts or the small gold counter on an Act screen. No other app names, screen images, chat, audio or keystrokes are saved. The client log provides area codes, levels and scene names. Use `POM_CLIENT_LOG` to override the default Steam path. The local database is `leagues/conquerors-of-wraeclast/observations.sqlite3`. The [ascan wallet estimate](ASCAN.md#wallet-estimate) reads the latest saved gold balance from this same database. It labels a manual fallback when the observation is unavailable. Gold stays separate from the currency estimate.

### Reading speed

The loop normally waits 250 ms between checks while the wallet is hidden or PoE is in the background. It waits 80 ms after a readable sample. Three matches on balance and location confirm a reading, so the theoretical minimum from the first match is 160 ms. Opening inventory between polls can add up to about 250 ms plus scheduling and capture time. Keep it visible for a second for a deliberate test.

Town and hideout headings require two strong, unambiguous matches at least 550 ms apart. The recognized panels are vendor, market, merchant, exchange and stash. On an Act screen the observer checks a separate 136 × 40 map crop about every 150 ms. Two brightness thresholds must agree on a unique number with correct separators, and three samples must agree before a counter is saved. The calibration uses 1080p recordings of 1440p play. Validate coverage against new live sessions. Covered or short visits may have no evidence. A focus loss or a missed counter breaks the comparison. The inventory reader remains independent if the optional probes fail.

**Unreadable** means the gold icon matched but the amount did not. This keeps the last confirmed amount and timestamp intact. **Watching** means the focused reader is waiting for a fresh confirmation. The fixed 1440p font sometimes places characters in consecutive columns with no empty space, as in the 7 and comma in 187,276. The reader checks for a unique sequence of exact glyphs before applying the ordinary single-character tolerance. It still checks comma placement and rejects partial numbers at the edges.

### Gold observations before confirmation

The guarded inventory footer supplies wallet evidence wherever it is visible, including alongside the exchange or stash. The inventory coin selects the inventory layout even if its digits flash white. Panel classification, order recognition and the merchant worker are independent. An exchange fee preview and the map counter cannot establish a wallet change. Seven-digit amounts can change font scale as glyph widths change. Compact reads require a unique full match including alignment, both commas and gold ink.

A rejected number gets two quick retries at the ordinary 80 ms visible cadence. During an exchange candidate or confirmed exchange the normal wait is capped at 100 ms even if merchant evidence is unavailable. The existing bounded diagnostic ring can resample an identical rejection after a break or once a minute when continuously visible. No additional window, recording or capture loop is required.

The optional `gold_states.trace.gold_v1` JSON member preserves source facts. Older states can lack it. Group within a gameplay session by `first` (UTC ISO timestamp). Deduplicate identical records across state updates. Do not count each state row or use its stop time as a fresh sample.

- `seen` holds one or two exact samples. `confirmed` means the existing three-sample ledger check succeeded. `at` is the sample timestamp and `n` saturates at three. Stable repeats leave this object unchanged. `value` is absolute gold.
- `unreadable` has a null value and a diagnostic `print` for the rejected digit region. This coarse fingerprint can help locate a saved crop. It cannot establish a balance.
- At a change, optional `previous` is the preceding contiguous sample time, which can itself be unreadable. A `lost` edge carries the preceding `last` sample time and visibility `reason`. Reopening, a context revision, an interruption or recorder recovery starts a new run. Check coverage and gap states separately.
- Only the existing wallet ledger confirms changes. A short sighting may bracket a change for review. It cannot independently establish a fee, order identity or settlement. Neither a missing observation nor silence proves a zero change.

A recorder checkpoint can also carry `gold_window_v1`. Its `run` is the recorder owner for that process lifetime. `last` is the latest actual crop UTC including identical repeats. `receipt` is Unix time at the corresponding recorder update. `reason` describes the closing edge (shutdown, tick gap, queue overflow, visibility, loss of focus or next observation). A null reason is an open checkpoint. An abrupt kill can lose uncommitted repeats. Never extend a reading to the next checkpoint, game exit or nominal session boundary.

Use `capture_history.gold_runs(session, states)` on ordered raw `gold_states` rows including `session, focus, trace`, even if `start == stop`. The replay key combines session, recorder run when present and first UTC. Each result preserves the original confirmation state and explicit bounds. `received` is the first available checkpoint receipt and `receipt` the last. Old rows may only have an explicit `previous` or `lost.last` edge. Some saved reports omit gold source traces altogether. Read the original state payload for those. Stable observations add no polling or heartbeat rows. A resumed recorder retains the gameplay ID and uses a new owner.

Run `python -m unittest test_gold_sightings test_capture_history` offline. An optional private `PRIVATE_GOLD_CASES` directory supplies hash-checked native crops via `cases.json` and an ordered `sequence.json` for the simulated recorder. The replay uses repeated native pixels with synthetic timing. It does not require the game or update the real wallet.

### Teleprompter

The default view shows area efficiency and five short periods. Gold and currency stay on the current session when you change views. The seven panels fit the 1024 × 560 working area on the 1024 × 600 display. Drag a panel to move it, double-click to reset all positions or right-click any panel for options.

| Shortcut | Effect |
| --- | --- |
| **Ctrl+Shift+F10** | Switch between Session, 15 min, 30 min, 1 hour, 2 hours and the longer set of Today, 24 hours, 3 days, 7 days, League. Today begins at local midnight. |
| **Ctrl+Shift+F11** | Switch the middle table between areas and the last seven consecutive intervals. The default is 10 minutes. The menu also offers 5 and 15. |

The teleprompter registers Ctrl+Shift+F10 and Ctrl+Shift+F11 globally while open. The menu still works if Windows reserves a shortcut. [ascan's Ctrl+Shift+F5 through F9](ASCAN.md#run-a-scan) require the game or ascan to have focus. The previous display is preserved at Git tag `previous-ui-v1`.

**Display-only reload.** Choose **Close overlays** on the teleprompter. The recorder stays running. In a combined session use [recover display](ASCAN.md#recover-one-component-during-play). For a standalone recorder only, find its PID from desktop PowerShell with this read-only check.

```powershell
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'campaign_gold\.py.*--watch' } |
    Select-Object ProcessId, CommandLine
```

Confirm the recorder process and substitute its numeric PID for `PID_NUMBER` in `pythonw .\gold_monitor.py --owner PID_NUMBER`. Run this from the same desktop checkout and Python environment. Use the recorder PID, never the game PID or the gold session ID. This reloads the display only.

#### Reading the numbers

- **Time** uses minutes in the middle and decimal hours below. UP is foreground time divided by elapsed tracked time, including background and unobserved time. WALL switches the rate denominator to elapsed time within the tracked windows. Time between sessions stays out. The statement rounds disjoint components together so displayed totals add up. Field is focus less town, hideout, other hubs and unclassified time. It can include idle time. The current zone comes from the game log.
- **Units and rates** depend on the heading. The reserve and its session net use individual gold. GOLD (K) and GPH (K) use thousands, DIV and DPH use Divine Orbs, XP (M) and XPH (M) use millions. Parentheses around earnings indicate losses. Totals can appear immediately. Rates require at least 60 seconds in the relevant denominator and default to foreground hours. Totals pool the displayed rows before rounding. A missing component can leave its total blank. Periods overlap and must never be added together.
- **Area gross** pairs positive observed gains with their hourly rates, before spending or observed losses. A dash means insufficient evidence. The same focus or elapsed time applies across the three pairs. The seven most recently visited distinct area IDs appear newest first, grouping revisits. The active area has a filled dot and a ring marks visits under two focused minutes. A hideout stop of up to 60 elapsed seconds counts only on a direct return to the same area. HIDEOUT shows focused minutes there. Background seconds affect elapsed rates and uptime only. Town time stays in the session and interval tables. Both hubs’ earnings, unknown areas, interrupted gold changes, panel transactions and mixed-area gold changes receive no field credit. A directly observed gain needs comparable readings within the same area. These amounts can differ from the net session and period figures.
- **Intervals** show up to seven adjacent windows ending at the latest refresh, clipped at session start. A boundary event belongs to the newer interval once. Gold counts at confirmation. A change across an unobserved span of at least a second stays in net gold and elapsed rates but is excluded from focused GPH. Intervals can include hub transactions that cannot be credited to a zone. For currency, an unchanged paired check can support a measured zero. Without movements or a check the interval shows a dash.
- **Currency** follows the [wallet measurement rules](ASCAN.md#wallet-estimate) for the session and all periods. An unchanged check establishes a baseline for the balances it covers. The first check excludes unobserved opening differences and newly covered stock. Earlier supported bag movements retain their sighting time. Pending estimates expire on session close. Current prices apply to all counted quantities. The overlay reads a private SQLite snapshot and the wallet files without writing history or starting a second reader.
- **XP** uses the selected character's level-up messages in Client.txt. The default is FlashBaggins. Set `POM_CHARACTER` for another character. The recorder samples the narrow XP strip during focused 2560 × 1440 play. Two matching reads or the middle of three increasing reads confirm progress. Session traces retain the timestamp and percentage to tenths, with occasional unchanged readings and no XP screenshots. No hover is needed. On focus loss, a recorder gap or 30 seconds without confirmation, the strip retains the last known percentage and its age instead of an ETA. A fresh focused sample restores the live reading. Login and level boundaries retire the earlier percentage. When an older recorder is still running, the display measures progress in memory from its own launch until it closes. The next ordinary session enables persistent sampling.
- **Estimated XP** carries ≈. A comparison needs a known level and two confirmed readings in the same focused visit at most 12 seconds apart. A zone change, login, focus break or recording gap breaks the comparison. Unseen gains and penalties can be missed. Consecutive logged thresholds in one uninterrupted session replace overlapping estimates once. Period XPH uses the time covered by those levels and partial readings. The ETA uses focused session pace. Area XPH uses the whole row's time, so partial coverage can understate it.
- **Grind and session** share the XP strip. GRIND shows counted minutes (hours for long sessions), share of elapsed time and rates during counted play. SESSION includes background and unobserved time. Both use observed gross gold and signed XP. Spending can make the reserve net negative while strip GPH stays positive. Each rate needs its own 60 seconds and evidence. Unmeasured XP intervals stay in the denominator. A mixed XP block counts once toward grind if it overlaps counted play and adds ≈ to grind XPH. The focus/wall toggle leaves these clocks unchanged.
- **Activity** sits between SESSION and MINS. Mint counts field play, mapping and routine vendor, stash or route work. Muted indicates a pause, trading, the skill tree or time away. Amber means uncertain or missing evidence. A later sale or return to the field can revise a town stop. A stale or stopped recorder retains totals without a live dot. The display reads `Board.pace` from the same board snapshot. The [recorder](campaign_gold.py) supplies the optional play signals and [measurement rules](grind.py) supply the classification. No extra launch or recording software is required.

Click the currency panel or the bottom of Area gross to inspect the evidence. Click again to return. Area amounts distinguish measured zero, missing evidence (—), estimates (≈) and positive lower bounds (≥). Unassigned gross counts increases separately from reductions. Session net still includes both. The evidence view identifies the largest unassigned priced gain and lists missing prices.

**Area evidence.** The board and the exit review's Currency timing table use the same item-by-item projection. The counted time and the wallet confirmation stay on the economic timeline. The review shows a separate evidence time when available.

- A direct change needs comparable complete inventories in the same uninterrupted area instance.
- An inferred gain (≈) needs a settled increase and one eligible visit before the evidence. A full bag, repeated partial stack or timestamped positive cell can establish presence before a later vendor visit. A cell can arrive after the inventory closes. Its capture time must fall inside continuous foreground coverage. The stack must match the increase and the starting bag must contain none of that currency. No cell supplies a zero or changes a balance. A deposit never adds a second gain.
- For an in-area stash the narrower comparison starts with a complete field bag without the item. It requires repeated, distinct positive captures and an exact deposit in that same instance. A known background pause before the sightings can be compatible. Losing focus between sightings and deposit, a different instance, or a conflicting count blocks the estimate.
- Several trips can share a wallet check. Evaluate each item separately. A complete empty reading for that item at home can narrow the interval. Match a field stack to a return observation, then require stash access, a verified clear and the exact combined wallet increase. With only return evidence, require a full bag and repeated grabs before any interaction, with uninterrupted focus. A hub focus break requires stronger evidence on both sides of the return. Unobserved gaps, login, conflicting stacks and reappearance after clearance block this reconstruction.
- A gain may already be timed in part to an inventory reading. Preserve those rows and require support for each cumulative quantity before assigning the group. A shared stack from multiple instances stays unresolved. The area is an estimate of where currency appeared. It does not establish a ground drop or create a second transaction.
- Hub-only gains seen in an exchange inventory are listed separately as **Exchange interval**. This describes where the change was observed and makes no claim about fills or trade profit. Unassigned gross includes the remaining unresolved increases. Reductions stay separate and session net includes both signs.

Older sessions without persisted cell sightings may still have matching native currency diagnostics. Recovery requires an accepted in-map stack and a later synchronized stash increase and vacancy of that same bag slot, corroborated by the paired wallet checks. The diagnostic files rotate. Rebuilding after those files expire can leave older gains unassigned. The saved review preserves the projection at generation time. No OBS footage, manual marking or ledger corrections are required.

The currency footer shows ages for **Bag** (confirmed inventory), **Stash** (currency page), **Scan** (oldest captured book) and **Feed** (reference snapshot). The evidence view separates dedicated pages. Missing capture times stay unknown, including historical replays. Amber age cues start at 5 minutes for inventory, 15 minutes for the currency tab, 120 seconds for scans and 90 minutes for the reference feed. They are display hints only. An unsuccessful read does not advance a clock. **Last full** retains the previous complete session valuation when pricing becomes incomplete. **Partial value** means no such full estimate was available.

The inward-facing status lights show reader health. Gold **Reading** means the counter is visible with a confirmation less than two seconds old. **Watching** includes a hidden counter or a visible one awaiting confirmation. **Away** means the game is in the background. **No signal** means the gold heartbeat is over four seconds old. The currency feed marks ascan offline after five seconds. **Updated** shows observation time, independent of the last amount change. A dot on a period's HRS value marks at least one second of unobserved time. The 50 gold segments scale in whole millions.

The small gold icon comes from the inventory in the Dec 18 screenshot. The [transparent Divine Orb PNG](https://web.poecdn.com/gen/image/WzI1LDE0LHsiZiI6IjJESXRlbXMvQ3VycmVuY3kvQ3VycmVuY3lNb2RWYWx1ZXMiLCJzY2FsZSI6MSwicmVhbG0iOiJwb2UyIn1d/2986e220b3/CurrencyModValues.png) comes from the Path of Exile 2 CDN. Both icons load locally from `monitor_icons`.

### Reports

Ending a session saves the final recorder checkpoint and starts a hidden, low-priority worker. The recorder exits without waiting for the worker to finish. The worker writes a self-contained HTML review to `leagues/<league>/live/reviews/<id>.html` without opening a browser. Rebuild it at any time with `python campaign_gold.py --review` for the latest eligible session or `python campaign_gold.py --review ID` for an earlier one. During play this produces a snapshot. Closing the observer after a resume updates the same file. These private reports include times, locations and financial history. Keep them within the private desktop and NAS archive.

While reports are building, the launcher can still show the last available review. The worker reads a detached snapshot. If a recorder starts or resumes during processing, the worker checks for the change between stages and again before replacing a file. It leaves unfinished work for the next successful close. An explicit review command waits its turn and finishes synchronously.

Check `live/report-jobs/worker.log` inside the league folder for results and errors. A `.pending` file registers a session for review, including the current open session. Only the recorder's committed end proves completion. A `performance.due` file means the index still needs refreshing. Overlapping workers serialize and recheck pending work. The next successful close retries pending reports, or you can use the review command above.

Each group of closed reviews also refreshes `leagues/<league>/live/performance.html`. It lists completed activity, links to individual reviews and keeps **Excluded sessions** available with IDs and reasons. The current session can contribute to rolling windows as soon as there is evidence. It enters completed averages at close.

Use `session_eligibility.assess(db, folder)` for comparisons, session lists and trends. Select rows whose decision has `included=True` before counting or summing time. For completed comparisons also require `ended`. The same reader handles resumed IDs, recovered wallet links and late evidence. Keep recorder, archive and recovery queries unfiltered. Rebuild an excluded review with its ID.

- One confirmed wallet observation, valid XP sample, currency check, recorded gameplay, panel or merchant activity can qualify even the shortest session. Focus alone and automatic price updates cannot. A closed, functioning observer with no activity is empty. Missing or failed capture without independent activity is unknown. Both remain in diagnostics. A session with activity and partial capture stays in the cohort.
- Net gold requires a measured interval. An opening balance alone leaves the change unavailable. Two equal readings measure zero. Gold rates use time from sessions with measured intervals in that period. Missing measures do not supply zeroes to averages.
- Select a time in the ledger to zoom in. Compare gold, focus, location, wallet visibility, recognized screens and scans. Use **Chart range only** to narrow the rows or select **Full session** to zoom out.
- **Gold changes** reconciles the signed inventory readings once. Filter by evidence to inspect fee matches or possible sales. Recorded trade evidence must match session, timestamps, amounts, closing balances and both charge and refund totals. Review cases remain separate. An Act scene indicates map exposure. Counter changes within a continuous visit are supporting evidence only. The remaining difference stays unresolved.
- **Focus & zones** splits on focus or area changes. Quiet hideout stretches have no confirmed gold change. They can still contain shopping, stash checks or a visible wallet. The observer cannot determine physical movement or attention. **Screen evidence** shows each underlying interval.
- **Bag changes** compares carried stacks between confirmed inventory views in this session. The first view sets the baseline, including a clear empty bag. The table shows the area and panel where a difference was observed. The Interval column flags interruptions, mixed areas and panel activity between observations.
- **Currency timing** shows the movements counted in performance. A comparable bag increase can count before the first paired check, even if earlier unobserved spending offsets it. Only an uninterrupted comparison within one known area earns direct area credit. Later checks retain supported earlier observations and count any remaining change at confirmation. Unsupported reversals and manual corrections discard uncertain estimates.
- **Currency** preserves adjacent wallet records and identifies unobserved opening differences in native units. The headline compares the first Inventory row with the last valuation at closing prices where reproducible. It can differ from performance because holdings can include newly visible stock and the first row can already contain pickups. Price refreshes alone do not reset the observation interval.

An optional private `live/reviews/<id>.evidence.json` can hold reviewed recording observations. Each entry in the JSON array needs `item`, positive integer `count`, `scene`, `source`, and offset-aware ISO timestamps `drop` and `in_bag`. Record both times against the session clock. A link requires a unique sighting inside a bounded inventory interval with matching item, net quantity and focused scene at both times. The recording evidence annotates the existing change. Other items and price movement remain separate. Without evidence the report lists possible contexts and does not assign gains to the next stash. See [Archived reviews](#archived-reviews) for recovery and auditing.

The recorder maintains nullable `panel`, `map_gold` and `bag` columns in `gold_states`. Older sessions may lack these observations. The archive stores them in the existing `state` payload when present. Read `payload->>'panel'` and `(payload->>'map_gold')::bigint` for `source='state'` using the latest-checkpoint rule in the [history views](nas/002_history.sql). Extra payload fields alone require no NAS reinstall.

- `python campaign_gold.py` prints the latest 20 observations including gaps.
- `python campaign_gold.py --summary` shows the most recent session, rolling 15 and 30 minutes, one hour, two hours, local today, rolling 24 hours, three days and seven days, current league and lifetime. Lifetime adds tracked leagues with the session schema, without subtracting balances across leagues.
- `python campaign_gold.py --activities` groups nonzero changes by location. It never identifies a sale or pickup from a balance change alone.

Gold enters a period at confirmation. Opening is the balance before the first included interval. Latest is the last reading. Net sums individual differences and can differ from the change between endpoints across sessions. **Up** and **Down** sum positive and negative observed differences. Several purchases and pickups between reads can offset each other. These figures cannot establish gross proceeds or spending by source.

Time intervals are clipped to each window. Foreground includes idle time while PoE has focus. Location times count foreground seconds only. A sampling interruption over three seconds is marked unobserved. Focused gold rates omit changes across unobserved stretches of at least a second. Mixed-area and interrupted subtotals can overlap. The terminal summary shows seconds and unscaled gold per hour. Its rate calculation accepts a positive duration with sufficient evidence, including windows shorter than the teleprompter's one-minute minimum.

The original `wallet` rows remain the raw archive source. Local `gold_sessions` and `gold_states` hold session checkpoints and independent focus, visibility and location histories. The `gold_events` view also includes corrections from `gold_links` for individually verified legacy sessions. The history export includes the raw wallet, verified links, session checkpoints and focus intervals. Use the PostgreSQL gold_events view to apply the links once. The first live upgrade linked readings from one verified running watcher. Its earlier time remains explicitly unobserved.

## Activity reporting

Keep the inventory visible briefly before and after a vendor batch if convenient. Missing endpoints stay unknown. The zone log is polled in the background as well as the foreground. Up to 64 area entries between readings are attached to each new wallet row. Older rows keep their original evidence.

Keep four separate answers for any observation.

| Question | Examples | Evidence |
| --- | --- | --- |
| Where and at what level? | Campaign act and zone, map level, town, hideout | Area generation and scene lines |
| What content? | Conquerors encounter, regular map, unique map, tower, Expedition logbook, Abyss depths, trial area, temple, Breach domain, Ritual boss, Delirium area | Dedicated area IDs where present. A map name alone cannot establish encounters inside the map. |
| What was the player doing? | Quest progression, repeat farming, boss attempts, trading, crafting, stash management, waiting | Proposed labels. Need additional evidence before assigning intent or active time. |
| Why did gold change? | Pickup, sale of dropped gear, sale of purchased materials, purchase, fee, gamble, respec, refund or unresolved | A confirmed action or linked evidence. A wallet difference alone only establishes net. |

Early, mid and late are provisional map content bands of area level 65–69, 70–79 and 80+. These are reporting choices. Retain the raw level so the cutoffs can change. A character can revisit lower maps. Town, hideout and standalone encounters do not reset progression. Unrecognized zones stay unclassified. For a sale in town, retain the town transaction and link the source run separately if known. Credit the gold once. A mixed interval has no assigned destination income.

## Comparing vendor methods

Distinguish ordinary loot liquidation, self-found Expedition stock and deliberately acquired stock. Within each, separate plain, confirmed Omen of Bartering, and unknown Omen use. Keep historical strategies by league and patch. Legacy Expedition artifacts and Exotic Coinage require fresh evidence of availability before counting the tactic as repeatable this league. An Expedition logbook records the area only.

The `VendorBatch` and `compare_bartering` helpers in [gold_activities.py](gold_activities.py) accept matched, confirmed lots. This is an analysis tool. The passive reader cannot identify items or Omen consumption. Match item, quantity, acquisition source, patch and league. Keep the proceeds of each attempt, including bad rolls. Use actual fills for purchased inputs and forgone sale proceeds for tradable owned inputs, without charging both for the same unit. Keep exchange fees in gold. Compare totals over repeated matched lots, recording sample count and the distribution of results.

- Net gold is vendor proceeds less all gold spent acquiring and processing the batch.
- Use Divine per million gold on both sides. For acquisition, multiply total Ex cost by the matching Divine-per-Exalted benchmark and by 1,000,000, then divide by usable gold generated. Lower is better. Nonpositive net gold has no valid cost rate. Use the matching scan's Exalted Orb benchmark for live comparisons. The helpers require an explicit rate.
- For arbitrage, ascan ranks Divine profit per million gold spent. Higher is better. Compare the return and acquisition cost only on gold that can actually be deployed at the modeled depth. A historical maximum is no guarantee of future returns.
- For the Omen decision, value the extra net gold at a realistic Divine return per million gold. Optionally deduct the gold that could have been earned in the extra time. Subtract any extra non-Omen input cost. Convert the remaining Divine budget to Exalts and divide by Omens consumed for the break-even Ex price per Omen. A nonpositive budget supports no positive price. Compare repeated matched lots before drawing conclusions.
- `python ascan.py --backfill` tracks Omen of Bartering separately from balances. Use `python ascan.py --history "Omen of Bartering"` for daily references. Confirm actual prices before buying. No automatic purchase or live pair was added.

## Native OCR diagnostics

The desktop gold recorder and ascan sample native-resolution PNGs in the league’s private `live/capture-evidence` directory during ordinary foreground checks. The recorder keeps only the 150 × 60 inventory gold counter or 136 × 40 campaign counter when the coin matches. Ascan keeps individual 68 × 68 stash or inventory tiles after the panel checks. No full screen, panel headings, order books or recording media enter this buffer. These files stay local and rotate independently of the NAS history.

**Currency panel changes.** Start normally, open the currency tab and inventory together, and leave the pointer in the space between them for five seconds. Keep the game focused at 2560 × 1440. The reader checks the original artwork or all four edges of each of the 51 wells and the central crafting slot. It still requires the headings, inventory grid, verified numbers, icons, tier marks, positive evidence of empty slots and three matching paired reads. Unverified views cannot update the wallet.

The optional `currency-layout` ring captures masked slot pixels and narrow reference strips even when panel recognition fails. If only the inventory title matches, a four-line probe of the flexible slots can trigger a guarded diagnostic check. This cannot authorize a balance. PNG metadata records the capture reason, both artwork differences and how many of the 208 edge segments passed the shape and native contrast checks. Use the native samples for offline review. No automatic calibration occurs. The collector needs a visible inventory title and grid and evidence of currency layout or fixed icons. A covered window, cursor, changed resolution or missing inventory may prevent collection.

The sample includes first values, changes, recognition failures and occasional unchanged controls. Repeated identical failures are suppressed. PNG metadata under `observation` carries UTC, a monotonic clock reading, source, client coordinates, reader version, result and rejection reason when available. Currency crops include an icon match score when measured. A crop records one recognition attempt. Consult the wallet ledger or paired check for confirmation. An absent crop never proves that a transaction did not happen.

Desktop PowerShell from the checkout can show sizes and the ten newest entries per writer with `python .\capture_evidence.py`. Preserve any needed examples privately before rotation. Set `$env:POM_CAPTURE_EVIDENCE = '0'` before starting the two desktop readers to disable new samples. Existing samples remain. Remove that variable to restore the default.

Each writer refills at one crop per second, allowing bursts of 40 currency tiles or 12 gold counters. Each has a nonblocking 48-entry queue. A busy or unavailable writer can lose samples while measurement continues. The currency ring holds 1,024 files of at most 16 KiB and the gold ring 512 files of at most 32 KiB. The separate layout ring shares the currency writer and adds up to eight files of 1.5 MiB each, limited to two samples per reason per launch. Together the rings retain at most 44 MiB per league plus temporary writes and filesystem overhead.

## What counts as evidence

**In-area deposits** can support an estimated location for a confirmed increase. The item must be absent from a complete field inventory, appear in repeated independent stack observations and reconcile exactly at a stash in that same instance. A background interval with continuous area tracking can be crossed. A missing interval, changed instance, interfering transaction or conflicting amount blocks the estimate. Only the location changes. The receipt amount and time remain intact.

- The first reading in each new session establishes its baseline. Resuming an existing session retains its prior balance. A later focus break marks the next difference as interrupted. No wallet means no reading. A short opening or fast intermediate purchase can be missed.
- `net` is the balance difference since the previous confirmed sample. `previous_utc` is the prior confirmation time, including unchanged samples. A `gap` can simply mean the wallet was hidden or unreadable. An `interrupted` read follows a break such as a focus loss. Neither flag alone establishes an unobserved gap in the session clock.
- The observer reads area codes and scene labels from the client log. Town, hideout, campaign area and Conquerors describe location. A transition between readings marks the interval mixed. Location alone cannot resolve a sale, exchange fee, purchase or pickup. Do not treat a whole zone visit as active combat time.
- Keep later event annotations separate from observations. For example, the dated R10 ledger in the Campaign Gold handoff found 1,372 in sales, 231 in pickups and 1,296 in spending. Net was +307. Never add its B+C subtotal to B and C. The older recording analysis stays on BagginsCache.

The desktop calibration includes inventory examples at 187,276 and 188,943. A market screenshot produced no balance. The latter inventory reading supplied the true wallet shape for 4. The regression test covers 1,420 joined pairs and triples built from digits 0–9 and at most one comma. The gold reader requires a complete calibrated signature, plausible spacing and a right-aligned amount. Validate new balances, trade panels, brief openings, activity changes and actual resource usage before relying on totals. Net rates use observed wallet changes. Gross income and active combat time remain unresolved.

## NAS setup

The desktop continues to record gold, currency checks and price history in SQLite. Wallet changes and valuations stay in the existing wealth ledger. The private PostgreSQL 16 archive imports those sources, including the older price revisions, exact reference snapshots, scan and replay rates, available book rows, forecasts and recorded trade results. No raw screenshot or recording is staged. Restrict access to the share because it contains quantities, orders and backups.

Bag counts use the existing ascan reader and shared currency feed. The gold recorder accepts fresh samples only while the inventory gold counter is visible in the focused game. Closing inventory, losing focus or changing zones requires fresh data. The optional `bag` field in SQLite `gold_states` contains carried quantities and whether the stash was open. The scheduled archive includes this field in the existing state payload. Older packets stay unchanged. Use the combined desktop launcher to run both sides of the feed. No additional service or laptop processing is needed.

**Start in Windows desktop PowerShell**

**Existing installation.** Check `python .\automation.py status` first. The Dec 19 deployment already had the database, the price and archive workers and the desktop task. Routine play requires no staging, installation or manual sync.

**Market intelligence upgrade.** For an existing archive, run `python .\automation.py markets` once on the desktop to add hourly exchange research and update maintenance. See [backfill, verification and the prediction study](MARKETS.md).

**Initial setup only.** Follow the desktop deployment workflow in the private CashBaggins handbook (`docs/web-services.md` in the sibling `cashbaggins-dev` checkout). Use desktop PowerShell. The launcher handles NAS commands over SSH. This setup is independent of the game, gold recorder and laptop watchdog.

```powershell
Set-Location -LiteralPath D:\github\pathOfMercantile
python .\archive_export.py --stage
python .\archive_export.py --nas setup
```

**Already staged?** Start with `python .\archive_export.py --nas setup`. It checks the five staged files against this checkout and uses the existing packet. Enter SSH and sudo credentials privately in the terminal when prompted. Setup creates a private password once, starts PostgreSQL in a named volume with no host port, applies the migrations, imports pending packets, reports counts and verifies a backup by restoring it to a temporary database. Wait for `Restore verified against the current archive.` A checksum failure or a conflicting record blocks the affected packet.

To inspect a known point in history from desktop PowerShell, run

```powershell
python .\archive_export.py --nas at '2026-12-19T00:31:30-06:00'
```

The December 19 snapshot for that instant had 31 holdings, 261 Verisium, 2.6536864862 Div and 191,651 gold.

## Scheduled archive

**Collector upgrade on an existing installation.** From desktop PowerShell in the checkout run `python .\automation.py prices`. Enter SSH and sudo passwords only in that terminal. This verifies the league and release, rebuilds and replaces only the NAS collector, and leaves the archive worker, database and desktop task running. Changing the categories or watch list triggers fresh pricing and backfills newly available histories even on an already completed UTC day. Existing per-item receipts still apply. Allow for the next archive and desktop sync cycles before checking the wallet. The December 20 upgrade expanded the collector from five to 13 categories.

**First install.** Once database setup has printed its successful restore check, run this in desktop PowerShell under the Windows account that can access the shares.

~~~powershell
Set-Location -LiteralPath D:\github\pathOfMercantile
python .\automation.py install
~~~

Enter the NAS SSH and sudo passwords privately when prompted. Leave the terminal open through the first Docker build. The launcher verifies the existing five bootstrap files, stages a versioned release on SMB, verifies the release manifest and starts the three workers over SSH. It adds the reference, review and market research schema to the existing database. Then it registers the Windows task and runs one sync. The database, game, capture processes and gold session stay running.

**Routine check.** Run `python .\automation.py status` from the desktop checkout, allowing about ten minutes after a new install. Check Wallet for priced holdings and excluded names, Prices for category coverage and outstanding histories, and Archive for the published timestamp. Unlisted watch items can include currencies you do not own. **Ready** describes the Windows task only. Pending rows can be normal until a later import and receipt. Times shown are local except for the UTC day used in daily progress and dump names.

| Job | Timing | What it does |
| --- | --- | --- |
| NAS market research | Polls every minute, collects completed UTC hours | Backfills the league from launch and freezes a dated cross-market screen. Maintenance imports up to 32 research records per cycle. Market research never enters wallet valuation. |
| NAS price collector | Checks on startup, then collects about every 30 minutes when due | Collects one complete poe.ninja reference across the [installed wallet categories](ASCAN.md). A failed category leaves the previous complete reference in place. Restarts honor the last successful collection time. |
| NAS history | On startup if due, then each UTC day | Requests available daily buckets for the tracked catalog, including revisions. Resumes incomplete items and honors rate limits. History cannot reconstruct missed half-hour samples or exchange depth. |
| Desktop sync | At sign-in and every five minutes while signed in and awake | Queues new archive records, imports the latest committed reference and daily history, and copies backups. The existing wallet records a price refresh at sync time. Quantities, trade matching, and the last successful scan retain their existing rules. |
| NAS import | Every five minutes | Checks the packet digest, validates the data and wallet totals, commits each batch, then acknowledges it. A failed batch stays queued for review. |
| NAS recovery | Startup and daily UTC, with a restore at least every seven days while healthy | Creates a PostgreSQL custom dump, checks its catalog and saves its checksum and counts. Restores to a fresh scratch database, compares counts and removes the scratch database. A successful drill allows pruning automatic dumps over 30 days old. Manual dumps are separate. |

The NAS uses the separate Compose project **mercantile-jobs**. Its two public workers have separate writable directories. The market worker receives no PostgreSQL credentials. The private worker uses the existing database container's loopback and has no published ports. No worker mounts the Docker socket. All have restart policies. The installer requires Docker Compose v2 with build and wait support, Bash, flock, sha256sum and access to the upstream container and package registries. Use the existing desktop Python 3.11 environment. The Windows task **PathOfMercantile-ArchiveSync** runs pythonw with the current user's interactive token and the checkout as its working directory. Scheduled transfers use SMB without prompts or SSH keys.

**Operations and recovery**

- If the NAS is unavailable, local rows accumulate in `nas/inbox/automation/queue.sqlite3`. Keep this file until PostgreSQL has acknowledged all batches. An offline laptop delays book collection. The archive still accepts local history. Reconnect the laptop share to pick up saved books.
- Use `python .\automation.py sync` for an immediate pass. If **CHECK** or **STALE** persists, inspect the reported step and the age of the pending batch. Preserve a damaged packet and the previous good data for investigation. Run `python .\automation.py reconcile` after a database recovery to re-offer all records still available on the desktop. PostgreSQL rejects conflicting revisions under an existing key.
- The NAS keeps automatic backups under `automation/backups`. The desktop keeps a checksum-checked copy of the newest dump and the latest restore-tested dump under `nas/inbox/automation/recovery`. Check `index.json` there for the two filenames and checksums. They may point to the same dump. Preserve the original league folders, raw laptop captures and the original export as well. Database dumps contain archived observations. Keep a protected offline copy for disaster recovery.
- Review [the catalog](ASCAN.md#price-history) if a newly tracked item is absent. Use `prices` for a watch list or collector upgrade. Repeat the full install for changes across all workers or after replacing the database container. Ordinary balance or exchange preset changes require no installation. `python .\automation.py disable` stops all NAS jobs and disables the desktop task, retaining the database, queues and backups.

### Archived reviews

Existing installations can run `python .\automation.py reviews` once from desktop PowerShell to enable review imports. New installations include the migration. Until PostgreSQL accepts this source, reviews stay queued and ordinary observations continue to sync. Check `python .\automation.py status` for committed receipts. The NAS view `session_review_revisions` lists fragment counts and completeness. A new commit enters the next daily dump.

The scheduled sync checks closed sessions for changes to the review page or its optional `.history.json`, `.evidence.json` and `.enrichment.json` files. It saves an immutable revision with the original notes, the data used to render the report at sync time, and checksums. The archive excludes executable HTML and recording media. A revised interpretation never posts a second wallet movement. Intermediate edits between syncs collapse into one version. Run `python .\automation.py sync` between edits to keep both. For changes to prices or trade evidence, rebuild the report before syncing. The manual observation export alone omits reviews.

Snapshots use the committed `HEAD:session_review.html`. During template edits the sync preserves changed data with the last committed layout and checks again after commit. A draft layout itself is disposable. Commit and push layout changes to preserve them alongside the code. A Git read error leaves changed reviews eligible for the next sync and appears in desktop status.

| Desktop PowerShell | Result |
| --- | --- |
| `python .\review_archive.py` | Verify the locally retained revisions and list their IDs. Keep the queue database even after acknowledgment for reconciliation. |
| `python .\review_archive.py --dump latest` | Check the newest desktop backup and rebuild each revision in memory. A specific dump path also works. |
| `python .\review_archive.py --dump latest --revision PREFIX --out .\nas\inbox\restored` | Replace PREFIX with a unique ID prefix. Recover one page and its original notes into a fresh directory. Omit the dump option for the desktop queue. |
| `python .\review_audit.py` | Refresh the private `nas/inbox/automation/audit.md` on demand. Use `--dump latest` for a separate backup audit. |

Recovery uses PostgreSQL 16 client tools for dumps and a trusted checkout. Preserve the checkout history along with backups. Desktop sync verifies each new daily dump by reconstructing the archived pages and checking their hashes. Status shows the verified count and any receipts newer than the backup. If an earlier confirmed revision is still missing after the next daily dump, investigate the backup and the queue before reconciliation.

If a template is missing, restore its Git history first. For a historical layout that never reached Git, independently reconstruct and review its source, verify the full SHA-256 of its UTF-8 text with LF line endings, and commit it as `review_templates/<sha256>.html`. Never install HTML from a backup. Verify every affected rendered hash with `python .\review_archive.py --dump latest`. This manual check bypasses the scheduled retry delay and leaves the queue unchanged.

Failed replay stays visible in status and the task exit code. The same failing dump waits six hours between attempts while ordinary syncing continues. A new dump or the return of the missing local template permits immediate rechecking. Desktop verification of the review pages is separate from the NAS database restore test.

The desktop automatically refreshes the audit after review or inference changes. It runs current gold classification against each session's latest saved observations with retrospective labels withheld. Estimates and shared evidence limit what agreement can prove. For a separate check, sample continuous unseen video windows, including quiet periods, mixed transactions and unreadable counters. Record visible starting, intermediate and ending balances in a gold annotation's optional `balance_path` with the recording and seek time. Every path must match both wallet endpoints. Compare money, visible steps, source and timing independently. Leave obscured causes unresolved.

### Manual sync and recovery

| Desktop PowerShell | Effect |
| --- | --- |
| `python .\archive_export.py` | Write a local export only. |
| `python .\archive_export.py --nas sync` | Export, upload with readback verification, then import over interactive SSH. |
| `python .\archive_export.py --nas status` | Inspect the latest imports and wallet valuations. |
| `python .\archive_export.py --sync` | Export locally and upload to the manual inbox over SMB. |
| `python .\archive_export.py --nas import` | Import already uploaded packets, including after an interrupted SSH session. |
| `python .\archive_export.py --nas backup` | Make a PostgreSQL dump and print its relative path. |
| `python .\archive_export.py --nas verify 'backups/mercantile-20261219T071719Z-77.dump'` | Substitute the actual path from backup. Run before the next import to compare the restore with the same data. |

Of the `archive_export.py` commands, only `--nas` invokes interactive SSH. Plain export stays local. `--sync` exports and stages over SMB without requesting an import. Use `--nas import` for those packets. The scheduled workers use separate queues and the same PostgreSQL import transaction. Preserve both league folders and `nas/inbox/observations.csv` for earlier revisions.

**Deployment details**

The SMB directory `\\DXP4800PLUS-BAG\python_projects\path-of-mercantile-archive` maps to `/volume1/python_projects/path-of-mercantile-archive`. The launcher uses the SSH destination and host-key alias in [archive_export.py](archive_export.py). The remote script requires Bash, Docker Compose v2, OpenSSL, gzip and sha256sum. Initial staging transfers five bootstrap files and a checksummed packet. Review differing deployment files before replacing them. `POM_ARCHIVE_SHARE` changes the desktop transfer path only. For `--nas` the share must point at that same dedicated NAS directory.

**Historical queries**

`wallet_at(league, timestamp)` returns the latest recorded valuation and independently observed gold at or before that time. Supply a UTC offset. Later corrections and standalone replay events stay out of earlier views. Missing observations are gaps. An unpriced position has no value assigned. Inspect `wealth_events` and `wealth_positions` for the exact prices and sources. Use `currency_checks` for clear visits, `gold_sessions`, `gold_states` and `gold_events` for play history, and `trade_history` for the latest predicted and actual fills. The underlying archive retains revisions present at export time. Prices are available through `price_observations` and `scan_benchmarks`. Raw book rows in `archive` carry their live or replay origin. Treat unverified historic OCR as source evidence only.
