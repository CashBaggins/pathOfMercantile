# Campaign gold and the private archive

## Desktop

Use [`python .\session.py start`](ASCAN.md#desktop-sessions) to launch both desktop trackers in one terminal. Exiting or crashing PoE 2 closes both and saves the session. The next launch starts fresh.

For gold alone, run `python campaign_gold.py --watch` in the project. It starts the wallet observer and five independent widgets. Use Ctrl+C in that terminal to end the session and close its widgets. Exiting the attached game process also ends the session. Run again to begin a new one. No startup task is installed for gold tracking.

Each launch assumes one wallet and one league. Stop and restart before switching to an unrelated wallet, even within the same game process. No character identification is attempted. The observer keeps the last confirmed balance through alt-tabs, menus, hidden inventory and zone changes, even for long interruptions. A new session starts from its own opening reading. An ordinary focus change discards incomplete samples and leaves the previous balance intact.

Use `python campaign_gold.py --stop` to end a background watcher and its attached widgets. For a reader upgrade during play, stop the watcher and use `python campaign_gold.py --watch --resume-session ID` with the latest stopped gold session ID and the same wallet. This preserves the opening and last confirmed balance. Downtime counts as unobserved, and the first confirmed difference spans an interruption. Restarting only the widgets does not reload the reader.

The reader expects the English inventory at 2560 × 1440 on Windows. The unobstructed 150 × 60 inventory wallet region supplies the gold ledger. While the game has focus the observer also checks a heading region in towns and hideouts or the small gold counter on an Act screen. No other app names, screen images, chat, audio or keystrokes are saved. The client log provides area codes, levels and scene names. Use `POM_CLIENT_LOG` to override the default Steam path. The local database is `leagues/conquerors-of-wraeclast/observations.sqlite3`. The [ascan wallet estimate](ASCAN.md#wallet-estimate) reads the latest saved gold balance from this same database. It labels a manual fallback when the observation is unavailable. Gold stays separate from the currency estimate.

### Reading speed

The loop normally waits 250 ms between checks while the wallet is hidden or PoE is in the background. It waits 80 ms after a readable sample. Three matches on balance and location confirm a reading, so the theoretical minimum from the first match is 160 ms. Opening inventory between polls can add up to about 250 ms plus scheduling and capture time. Keep it visible for a second for a deliberate test.

Town and hideout headings require two strong, unambiguous matches at least 550 ms apart. The recognized panels are vendor, market, merchant, exchange and stash. On an Act screen the observer checks a separate 136 × 40 map crop about every 150 ms. Two brightness thresholds must agree on a unique number with correct separators, and three samples must agree before a counter is saved. The calibration uses 1080p recordings of 1440p play. Validate coverage against new live sessions. Covered or short visits may have no evidence. A focus loss or a missed counter breaks the comparison. The inventory reader remains independent if the optional probes fail.

**Unreadable** means the gold icon matched but the amount did not. This keeps the last confirmed amount and timestamp intact. **Watching** means the game is in focus but the reader cannot see its expected wallet icon. The fixed 1440p font sometimes places characters in consecutive columns with no empty space, as in the 7 and comma in 187,276. The reader checks for a unique sequence of exact glyphs before applying the ordinary single-character tolerance. It still checks comma placement and rejects partial numbers at the edges.

### Teleprompter

Gold Reserve and Currency Tab share the top of the 1024 × 600 teleprompter. Gold Reserve includes net gold and gold per hour. Session spans the middle. Performance and Gold Readings share the bottom. Drag independently, double-click to reset positions and right-click for options. Gold Readings shows four recent observations. Scroll for the previous two. A dot marks a change across an observation gap. Switch between foreground and elapsed time in the menu. Close overlays leaves the watcher running. Run `pythonw gold_monitor.py` to reopen them separately, or `python campaign_gold.py --watch --no-overlay` to start with no widgets.

Currency Tab displays the [ascan wallet](ASCAN.md#wallet-estimate) to two decimals in Div. Its Ex equivalent, session net and latest change keep small gains and losses visible. Both currency comparisons always use the current wallet rates. The gold period and hourly-rate controls only change gold statistics. Desktop ascan publishes its existing estimate, coverage, last clear currency reading and status through a small Windows shared memory mapping. The display reads that mapping without running another reader or writing a second history. It marks the feed offline after five seconds without a heartbeat. The gold observer runs independently of ascan. To reload only the display during an active session, close the overlays from their menu and start `pythonw gold_monitor.py --owner <watcher-pid>` with the running campaign_gold.py process ID.

**Net Ex** on Performance uses the [same wallet and prices](ASCAN.md#wallet-estimate). It compares quantities before each period with the latest estimate, valuing both at current rates. The earliest recorded wallet is the baseline for longer periods. A pickup seen at 12:25 and confirmed at 12:40 counts once at 12:25 when the combined balance supports it. A period beginning at 12:30 excludes that pickup. Edits, purchases and sales can affect net holdings. A dash means no recent observation or a changed item without a price. Lifetime is blank because separate league wallets have different economies.

The paired 500 × 221 reserve panels put their status lights together in the middle and last-read times on the outer edges. Gold Readings uses its own observation clock. The currency clock advances only on a clear, stable read. The small gold icon comes from the inventory in the Dec 18 screenshot. The [transparent Divine Orb PNG](https://web.poecdn.com/gen/image/WzI1LDE0LHsiZiI6IjJESXRlbXMvQ3VycmVuY3kvQ3VycmVuY3lNb2RWYWx1ZXMiLCJzY2FsZSI6MSwicmVhbG0iOiJwb2UyIn1d/2986e220b3/CurrencyModValues.png) comes from the Path of Exile 2 CDN. Both icons load locally from `monitor_icons`.

Press **Ctrl+Shift+F10** or click **Short** or **Long** on Performance. The Windows shortcut works in the background while the widgets are open. ascan uses Ctrl+Shift+F5 through F9. If Windows reports F10 is already reserved with these modifiers, use the buttons or right-click menu. Session shows the recognized panel beside the location. Maps / other covers all focused time outside campaign areas, towns and hideouts, including Conquerors, Abyss and unknown zones.

| View | Gold Reserve net and hourly rate | Performance rows |
| --- | --- | --- |
| Short (default) | Current session | 30 minutes, 1 hour, 2 hours, today |
| Long | Today since local midnight | 24 hours, 7 days, league, lifetime |

Green shows a gain, red a loss, 0 a confirmed flat balance and a dash no readings in the period. Net includes observed changes across interruptions. Switching the time basis changes the rate calculation and time column while keeping the same net. Neither switch resets the session.

The status light and clock show watcher health and the age of the last confirmed read. Reading means a recent wallet confirmation, Watching means the game has focus, and Away means it is in the background. No signal means the last heartbeat is over four seconds old. The watcher saves a checkpoint roughly every second and on state changes. A steadily visible balance refreshes its confirmation time without creating more ledger entries. At a one-million scale each of the 50 bars represents 20,000 gold. The scale expands in whole millions.

The ledger keeps the latest reading if unchanged, the latest opening and recent changes within six slots. A dot marks a change spanning a gap or interruption. Mixed areas means an interval crossed contexts. The daily increase and decrease totals are sums of observed differences. They can conceal offsetting transactions.

### Reports

Ending a session writes a self-contained HTML review to `leagues/<league>/live/reviews/<id>.html` without opening a browser. Rebuild it at any time with `python campaign_gold.py --review` for the latest session or `python campaign_gold.py --review ID` for an earlier one. During play this produces a snapshot. Closing the observer after a resume updates the same file. These private reports include times, locations and financial history. Keep them local.

- Select a time in the ledger to zoom in. Compare gold, focus, location, wallet visibility, recognized screens and scans. Use **Chart range only** to narrow the rows or select **Full session** to zoom out.
- **Gold changes** reconciles the signed inventory readings once. Filter by evidence to inspect fee matches or possible sales. Recorded trade evidence must match session, timestamps, amounts, closing balances and both charge and refund totals. Review cases remain separate. An Act scene indicates map exposure. Counter changes within a continuous visit are supporting evidence only. The remaining difference stays unresolved.
- **Focus & zones** splits on focus or area changes. Quiet hideout stretches have no confirmed gold change. They can still contain shopping, stash checks or a visible wallet. The observer cannot determine physical movement or attention. **Screen evidence** shows each underlying interval.
- **Bag changes** compares carried stacks between confirmed inventory views in this session. The first view sets the baseline, including a clear empty bag. The table shows the area and panel where a difference was observed. The Interval column flags interruptions, mixed areas and panel activity between observations.
- **Currency timing** separates first sight from area credit. Only an uninterrupted comparison in one known area earns that area credit. Seeing an item after a transition leaves the earning area unassigned. For each currency, a full check retains earlier movements when they explain the nonzero change or a smaller amount in the same direction. Any remainder stays at the check. Contradictions, unsupported reversals and manual corrections discard uncertain estimates. Closing prices apply throughout the review where available. Estimates expire on session close. The original combined wallet and price records stay in **Currency**.
- **Currency** compares adjacent records and revalues quantities at the final in-session prices if those prices can be reproduced. The headline change starts with the first inventory record of this session and includes newly tracked materials. A price refresh does not reset the period during which holdings could have changed. A currency check records a confirmed view and never adds a second inventory change.

An optional private `live/reviews/<id>.evidence.json` can hold reviewed recording observations. Each entry in the JSON array needs `item`, positive integer `count`, `scene`, `source`, and offset-aware ISO timestamps `drop` and `in_bag`. Record both times against the session clock. A link requires a unique sighting inside a bounded inventory interval with matching item, net quantity and focused scene at both times. The recording evidence annotates the existing change. Other items and price movement remain separate. Without evidence the report lists possible contexts and does not assign gains to the next stash. These optional notes and generated HTML stay outside the scheduled archive.

The next normal observer startup adds nullable `panel` and `map_gold` columns to the existing state table. Historical sessions remain readable before migration. Both fields travel inside the existing PostgreSQL `archive` state payload when present. They can be read as `payload->>'panel'` and `(payload->>'map_gold')::bigint` for `source='state'` using the same latest-checkpoint rule as the `gold_states` view. No NAS reinstall is needed.

- `python campaign_gold.py` prints the latest 20 observations including gaps.
- `python campaign_gold.py --summary` shows the most recent session, rolling 30 minutes, one hour, two hours, local today, rolling 24 hours and seven days, current league and lifetime. Lifetime adds tracked leagues with the session schema, without subtracting balances across leagues.
- `python campaign_gold.py --activities` groups nonzero changes by location. It never identifies a sale or pickup from a balance change alone.

Amounts enter a period at confirmation time. The opening figure is the balance before its first interval and the latest is its last reading. Net sums individual differences, so it can differ from the endpoints across sessions. Time intervals are clipped to each window. Elapsed time sums watched sessions, including background and unobserved time. Foreground time includes idle time while PoE is focused. Location times count foreground seconds only. A sampling interruption over three seconds is marked unobserved. Foreground rates omit changes across unobserved stretches of at least a second. A dash means there is insufficient data for a rate. The mixed and interrupted subtotals can overlap.

The original `wallet` rows remain the raw archive source. Local `gold_sessions` and `gold_states` hold session checkpoints and independent focus, visibility and location histories. The `gold_events` view also includes corrections from `gold_links` for individually verified legacy sessions. The history export includes the raw wallet, verified links, session checkpoints and focus intervals. Use the PostgreSQL gold_events view to apply the links once. The first live upgrade linked readings from one verified running watcher. Its earlier time is explicitly unobserved, and its read age reflects saved rows until the first normal restart.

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

## What counts as evidence

- The first reading in each session establishes its baseline. A later focus break marks the next difference as interrupted. No wallet means no reading. A short opening or fast intermediate purchase can be missed.
- `net` is the balance difference since the previous confirmed sample. `gap` indicates intervening unreadable samples. The interval may contain several actions. `previous_utc` is the last confirmation time, including unchanged samples.
- The observer reads area codes and scene labels from the client log. Town, hideout, campaign area and Conquerors describe location. A transition between readings marks the interval mixed. Location alone cannot resolve a sale, exchange fee, purchase or pickup. Do not treat a whole zone visit as active combat time.
- Keep later event annotations separate from observations. For example, the dated R10 ledger in the Campaign Gold handoff found 1,372 in sales, 231 in pickups and 1,296 in spending. Net was +307. Never add its B+C subtotal to B and C. The older recording analysis stays on BagginsCache.

The desktop calibration includes inventory examples at 187,276 and 188,943. A market screenshot produced no balance. The latter inventory reading supplied the true wallet shape for 4. The regression test covers 1,420 joined pairs and triples built from digits 0–9 and at most one comma. The gold reader requires a complete calibrated signature, plausible spacing and a right-aligned amount. Validate new balances, trade panels, brief openings, activity changes and actual resource usage before relying on totals. Net rates use observed wallet changes. Gross income and active combat time remain unresolved.

## NAS setup

The desktop continues to record gold, currency checks and price history in SQLite. Wallet changes and valuations stay in the existing wealth ledger. The private PostgreSQL 16 archive imports those sources, including the older price revisions, exact reference snapshots, scan and replay rates, available book rows, forecasts and recorded trade results. No raw screenshot or recording is staged. Restrict access to the share because it contains quantities, orders and backups.

Bag counts use the existing ascan reader and shared currency feed. The gold recorder accepts fresh samples only while the inventory gold counter is visible in the focused game. Closing inventory, losing focus or changing zones requires fresh data. The optional `bag` field in SQLite `gold_states` contains carried quantities and whether the stash was open. The scheduled archive includes this field in the existing state payload. Older packets stay unchanged. Use the combined desktop launcher to run both sides of the feed. No additional service or laptop processing is needed.

**Start in Windows desktop PowerShell**

Follow the [CashBaggins desktop deployment workflow](../cashbaggins-dev/docs/web-services.md#where-deployment-runs). Run every command below in the same desktop terminal. The launcher handles the NAS command over SSH. Keep the game, gold recorder and laptop watchdog running.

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

Once the initial setup has printed its successful restore check, run this once in **desktop PowerShell** under the Windows account that can access the shares.

~~~powershell
Set-Location -LiteralPath D:\github\pathOfMercantile
python .\automation.py install
~~~

Enter the NAS SSH and sudo passwords privately when prompted. Leave the terminal open through the first Docker build. The launcher verifies the existing five bootstrap files, stages a versioned release on SMB, verifies the release manifest and starts the two workers over SSH. It adds the SQL view `reference_prices` to the existing database. Then it registers the Windows task and runs one sync. The database, game, capture processes and gold session stay running.

After about ten minutes, run `python .\automation.py status` from the same desktop checkout. Look for **Desktop OK**, **Prices OK** and **Archive OK**. The task's first scheduled run follows the immediate sync. A nonzero pending count is normal until the next import and receipt. Times are local except for the UTC day in a dump filename or the daily history count.

| Job | Timing | What it does |
| --- | --- | --- |
| NAS price collector | Starts immediately, then about every 30 minutes | Collects one complete poe.ninja reference across Currency, Abyss, Forgemarks, Ritual and Verisium. A failed category leaves the previous complete reference in place. |
| NAS history | On startup if due, then each UTC day | Requests available daily buckets for the tracked catalog, including revisions. Resumes incomplete items and honors rate limits. History cannot reconstruct missed half-hour samples or exchange depth. |
| Desktop sync | At sign-in and every five minutes while signed in and awake | Queues new archive records, imports the latest committed reference and daily history, and copies backups. The existing wallet records a price refresh at sync time. Quantities, trade matching, and the last successful scan retain their existing rules. |
| NAS import | Every five minutes | Checks the packet digest, validates the data and wallet totals, commits each batch, then acknowledges it. A failed batch stays queued for review. |
| NAS recovery | Startup and daily UTC, with a restore at least every seven days while healthy | Creates a PostgreSQL custom dump, checks its catalog and saves its checksum and counts. Restores to a fresh scratch database, compares counts and removes the scratch database. A successful drill allows pruning automatic dumps over 30 days old. Manual dumps are separate. |

The NAS uses the separate Compose project **mercantile-jobs**. Its public worker sees the item catalog and its own queue. The private worker uses the existing database container's loopback and has no published ports. Neither worker mounts the Docker socket. Both have restart policies. The installer requires Docker Compose v2 with build and wait support, Bash, flock, sha256sum and access to the upstream container and package registries. Use the existing desktop Python 3.11 environment. The Windows task **PathOfMercantile-ArchiveSync** runs pythonw with the current user's interactive token and the checkout as its working directory. Scheduled transfers use SMB without prompts or SSH keys.

**Operations and recovery**

- If the NAS is unavailable, local rows accumulate in `nas/inbox/automation/queue.sqlite3`. Keep this file until PostgreSQL has acknowledged all batches. An offline laptop delays book collection. The archive still accepts local history. Reconnect the laptop share to pick up saved books.
- Use `python .\automation.py sync` for an immediate pass. If **CHECK** or **STALE** persists, inspect the reported step and the age of the pending batch. Preserve a damaged packet and the previous good data for investigation. Run `python .\automation.py reconcile` after a database recovery to re-offer all records still available on the desktop. PostgreSQL rejects conflicting revisions under an existing key.
- The NAS keeps automatic backups under `automation/backups`. The desktop keeps a checksum-checked copy of the newest dump and the latest restore-tested dump under `nas/inbox/automation/recovery`. Check `index.json` there for the two filenames and checksums. They may point to the same dump. Preserve the original league folders, raw laptop captures and the original export as well. Database dumps contain archived observations. Keep a protected offline copy for disaster recovery.
- Rerun install after worker changes or replacement of the database container. The launcher replaces only the job containers and refreshes the task. `python .\automation.py disable` stops both NAS jobs and disables the desktop task, retaining the database, queues and backups.

### Manual sync and recovery

| Desktop PowerShell | Effect |
| --- | --- |
| `python .\archive_export.py` | Write a local export only. |
| `python .\archive_export.py --nas sync` | Export, upload with readback verification, then import over interactive SSH. |
| `python .\archive_export.py --nas status` | Inspect the latest imports and wallet valuations. |
| `python .\archive_export.py --sync` | Upload data only. This step can run under a Windows account with share access. |
| `python .\archive_export.py --nas import` | Import already uploaded packets, including after an interrupted SSH session. |
| `python .\archive_export.py --nas backup` | Make a PostgreSQL dump and print its relative path. |
| `python .\archive_export.py --nas verify 'backups/mercantile-20261219T071719Z-77.dump'` | Substitute the actual path from backup. Run before the next import to compare the restore with the same data. |

The manual commands above use the original inbox and require an interactive terminal for SSH. The scheduled workers use their own queues and the same PostgreSQL import transaction. Preserve both league folders and `nas/inbox/observations.csv` for earlier revisions.

**Deployment details**

The SMB directory `\\DXP4800PLUS-BAG\python_projects\path-of-mercantile-archive` maps to `/volume1/python_projects/path-of-mercantile-archive`. The launcher uses the [documented NAS address and host-key alias](../cashbaggins-dev/docs/environment.md#connecting-to-the-nas). Its remote script requires Bash, Docker Compose v2, OpenSSL, gzip and sha256sum. The first transfer stages five files and a checksummed packet. Review differing deployment files before replacing them. `POM_ARCHIVE_SHARE` only changes the desktop transfer path. Use `--nas` with a path to the same dedicated NAS directory.

**Historical queries**

`wallet_at(league, timestamp)` returns the latest recorded valuation and independently observed gold at or before that time. Supply a UTC offset. Later corrections and standalone replay events stay out of earlier views. Missing observations are gaps. An unpriced position has no value assigned. Inspect `wealth_events` and `wealth_positions` for the exact prices and sources. Use `currency_checks` for clear visits, `gold_sessions`, `gold_states` and `gold_events` for play history, and `trade_history` for the latest predicted and actual fills. The underlying archive retains revisions present at export time. Prices are available through `price_observations` and `scan_benchmarks`. Raw book rows in `archive` carry their live or replay origin. Treat unverified historic OCR as source evidence only.
