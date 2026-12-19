# ascan | Conquerors of Wraeclast

Open the project in VS Code. Run these commands from the desktop PowerShell terminal.

See [Campaign Gold and NAS archive](GOLD.md) for optional passive observation and PostgreSQL setup.

## Desktop sessions

From desktop PowerShell, use one terminal for the gold tracker, teleprompter, ascan alert, wallet reader and arbitrage watcher.

```powershell
Set-Location -LiteralPath D:\github\pathOfMercantile
python .\session.py start
```

Leave the terminal open. Start PoE 2 before or after the command. The launcher waits for the game window before starting a fresh session. Switching focus, minimizing or zoning keeps the same session. Exiting or crashing the attached game process ends it, flushes the gold history and closes the desktop trackers. Run the command again after a crash. For a final balance, let the currency tab and inventory reach **Checked** or **Saved** before quitting.

Use Ctrl+C in the launcher or `python .\session.py stop` in another terminal to finish early. `python .\session.py status` checks the launcher, gold recorder and desktop ascan. Starting twice leaves existing trackers alone. Close standalone trackers before starting a combined session. Ctrl+Shift+F9 twice still closes just ascan. The teleprompter menu's **Close overlays** hides the displays and keeps the recorder running.

For an in-game tracker upgrade, keep PoE running and wait for any exchange capture to finish. Note the current gold session ID from `gold_sessions` in the league's `observations.sqlite3`. Stop the combined launcher, wait for both trackers to exit, then use `python .\session.py start --resume-session <ID>` with that ID. Only the most recent stopped session is eligible. The recorder retains the opening time and balance and marks the brief interruption as unobserved. For a new play session use ordinary `start`.

The laptop processing share must be connected for ascan. A combined launch retries an unavailable share every 30 seconds while gold tracking continues. For exchange scans, [start laptop OCR](#optional-in-game-scan) if needed and confirm **SERVICE RUNNING**. Scans still require Ctrl+Shift+F8. The desktop launcher leaves laptop services, recording, transcription and scheduled archive jobs alone.

## Operating boundaries

ascan is private desktop automation with laptop OCR. Ted controls capture, trades and infrastructure decisions. The desktop repo owns the source and league metadata. The staged laptop config owns the active scan checklist. Keep the originals, the website price archive and the live order books separate.

On 2026-12-18 the [CashBaggins site playbook](../cashbaggins-dev/docs/site-playbook.md) explicitly classified pathOfMercantile as local automation. The [environment](../cashbaggins-dev/docs/environment.md) and [location index](../cashbaggins-dev/docs/locations.md) describe the existing processing store. The maintained handbook is in the sibling desktop checkout. The 2026-10-11 NAS edition and desktop playbook agree on this classification. The project follows the Python and Pydantic settings conventions. SQLite is a local, offline archive. For durable shared storage the house default is private PostgreSQL. The [NAS archive runbook](GOLD.md#nas-setup) covers the PostgreSQL import. [Scheduled archive jobs](GOLD.md#scheduled-archive) also return checked prices and backups to the desktop. Capture runs locally even with the NAS offline.

Use the established desktop Python 3.11 environment. The settings module needs `pydantic-settings>=2,<3`. The laptop continues to run its standalone OCR environment. Keep this file current with decisions, evidence and the next check when work spans chats.

## Wallet estimate

The desktop overlay and terminal share [one wallet](leagues/conquerors-of-wraeclast/my_currency.json), [one calculation](wealth.py) and [one league history](leagues/conquerors-of-wraeclast/live/wealth_log.csv). The exchange scan updates prices. [Log Trade](#trade-history) compares a forecast with observed results and leaves quantities alone.

While `python ascan.py --live` runs, focus the English 2560 × 1440 game client. Open the currency stash tab with inventory visible. Leave the pointer outside both reading areas with no tooltip for about three seconds. The gap in the middle is convenient. The desktop reader crops stash and inventory from a single frame and requires three matching clear views of both counts. It discards the pixels between panels. **Saved** means quantities changed. **Checked** means they already matched. The reader sends no input and requires no laptop OCR. An unchanged total adds no history row.

Each full check replaces tracked quantities with the sum of the two panels. Moving two Exalted Orbs from a bag to a stash with five leaves the wallet at seven. The full check retires any inventory estimate, even if the saved quantities stayed the same. A price refresh can change the estimate without producing a quantity gain.

**Opening inventory during play** also samples the bag. Start both readers with `python .\session.py start`. Leave the grid visible and clear for about a second. **Bag checked** establishes or repeats a count. **Bag +1 Divine** means one more Divine is visible than at the previous clear bag view. **Bag unclear** skips the sample. The reader requires three matching views and never treats a hidden bag as empty.

**Bag estimate** on the wallet and **Wallet est.** on the teleprompter include measured changes in carried stacks. The [calculation](inventory_value.py) replays the existing session observations against saved balances. A clear paired check supplies a baseline. Without one the first ordinary inventory view establishes the bag counts. A stash, exchange, market or vendor interaction, an edit or a gap in recording breaks the comparison. A new paired check or clear inventory baseline is then needed. Already observed changes remain provisional until checked or the session ends. Missed transfers can temporarily distort the estimate. Open both panels before quitting to reconcile. Inventory alone never changes saved holdings, the full check clock, available trade capital or the trade log.

Open **Bag changes** in the [session review](GOLD.md#reports) for raw counts. **Currency timing** shows what counted toward wealth and when. A combined check can confirm all or part of its change at earlier observations. An unsupported difference stays at the check. Multiple changes between observations can offset each other.

The teleprompter’s **Currency Tab** panel shows the same estimated Div net worth, pricing coverage, reader status and age of the last clear observation. **Away** means PoE 2 lacks focus. **Watching** means the reader is looking for the stash. **Move cursor**, **Covered**, **Check tab**, **Open inventory** or **Check panels** explain why the reader is waiting. **Check reading** holds uncertain totals for audit. The status is also beside **Audit balances** in the compact wallet under Arbitrage Alert. A new clear reading can refresh the teleprompter clock with no change to the wallet save time. Opening the wallet audit pauses the reader.

**Session net** compares the saved wallet at the start of the gold session with the current estimate. The last available balance before the session can include a gap. Without one, the first wallet in the session establishes the opening. The gold session ID survives midnight and display reloads. **Last change** shows the latest counted quantity change and its local time. **Last read** shows the most recent clear paired view, even when counts stayed the same. The reader checkpoints the paired bag split and the first and last clear times of a visit in observations.sqlite3. Failed checks leave the timestamp alone.

Both differences use current prices for the quantities gained or lost. Repricing can change the Ex value of a gain. A price refresh alone never advances the change clock. A dash means the comparison is unavailable, including when a changed item lacks a price. Changes include trade proceeds, spending, corrections and newly tracked holdings. Treat them as changes to tracked wealth. Use Trade history for realized trading results.

Click **Audit balances** or press **Ctrl+Shift+F5** to inspect the stash, bag, sum, prior and saved balances. Edit **Set to** and choose **Save balances** to correct them. Reading pauses while this window is open. For approval before saving, uncheck **Auto-save clear reads this session** before opening the stash. Reopen the audit when **Review changes** appears. Auto-save returns on the next launch.

**Check R1 C9 icon** means the item in inventory row 1, column 9 was unclear. **Check R1 C9 count** means the item matched but its quantity was unclear. **Held** refers to the last attempted reading after the panels close. The item may have moved since then. The reader keeps the last confirmed wallet until both panels are clear again. The local `live/currency_holds.log` records stable failures with the time, slot, icon fingerprint, wallet match score and detected count. It rotates at 64 KiB with one prior file. It contains no screenshots.

Recognized runes and essences can stay in the bag during a wallet check. They contribute no automatic quantities or prices. Manual entries stay intact. This rule applies only to numbered inventory items with a strong match to a known rune or essence and no plausible wallet match. Unknown stacks, uncertain currency counts and unexpected items in the currency tab still hold the update.

The [reader](currency_tab.py) uses `currency_stack_samples.npz` for 24 currencies, including the three Gnawed items. It also loads `currency_extra_samples.npz` for 17 Conquerors crafting materials, 44 Omens and three Verisium variants. It checks 21 fixed stash slots, 14 flexible slots and 60 bag squares. A close match between two icons holds the reading for review. A fingerprint of the artwork speeds up repeated views while the reader checks stack numbers on every pass. Keep tracked stacks in those locations. Other tabs are invisible. **Check reading** holds the wallet for uncertain stacks, an empty result or three or more balances dropping to zero together. Clear the view and try again or correct it in the audit. The latest saved split is in the existing history's `BalanceRead` field. Stack counts use the white outlined font and compare stray reflections to the calibrated artwork with only verified digits and their shadow masked. A clipped or unexplained suffix holds the update. The reader keeps no screenshots. To track other items manually, add exact English names and whole quantities to the JSON. The reader preserves those entries.

At launch the alert opens at the top left of the usable area on the display immediately to the right of the primary screen. The wallet opens directly below with the same left edge. With no display to the right, both use the primary display. Placement runs once, so you can move the windows. To load a desktop layout update, wait for capture to finish, press Ctrl+Shift+F9 twice within three seconds and restart `python ascan.py --live`. Your saved wallet loads immediately. A layout change requires no laptop restart or new scan.

| Action | Result |
|---|---|
| Ctrl+Shift+F7 | Toggle the wallet panel. Last read tracks confirmation separately from Balances saved. |
| `python ascan.py --wealth` | Show the same total offline with a per-item breakdown and price sources. |
| `python ascan.py --trades` | Read the desktop trade comparisons offline, including canceled orders and refunds. |
| `python ascan.py` | Refresh the poe.ninja Currency, Abyss, Forgemarks, Ritual and Verisium reference snapshot, then print the joint estimate. |
| `python ascan.py --last` | Inspect the original site snapshot with its own quantities, prices and gold. |

One complete live scan takes priority for the currencies it covers. Until the first successful live scan, an explicitly recorded replay can provide those prices. Each remaining item uses its price from the latest local reference snapshot in the same league. Each holding counts once. The compact panel shows the wallet save time. Use `python ascan.py --wealth` for price details. Exalted equivalents use the same Exalted per Divine rate for all holdings, so a market move can change the Exalted total even if the Divine total is nearly unchanged. Missing prices are excluded. Thin markets, fees and depth can make liquidation values differ.

Each complete scan adds a history entry even if there is no profitable loop. A skipped scan leaves the last complete valuation in place. Saving an edit or refreshing the reference also records a row. Direct JSON edits appear on the next panel refresh and enter history at the next recorded event. **Recorded** uses that entry's prices. **At latest prices** revalues the same quantities using the prices shown above. Click **Div** or **Ex** to switch the history unit. Scroll over the wallet to see up to 23 recent entries. The CSV keeps the entire history. An asterisk marks a partial estimate. Rows store UTC. The panel shows local time.

The teleprompter’s Gold Reserve and the terminal show gold separately. [gold.json](leagues/conquerors-of-wraeclast/gold.json) is a manual fallback for the terminal when no reading is available. Gold stays outside the Divine total.

The [league clock](leagues/conquerors-of-wraeclast/league.json) starts on 11 December 2026 at 19:00 UTC. Day 1 begins at launch. Each day lasts 24 hours. The countdown stays empty until an end date is known. Wallet, gold and local history are ignored by Git.

## Price history

Run these on the desktop. No Docker service or running game is needed.

```powershell
python ascan.py --backfill
python ascan.py --history "Divine Orb"
python ascan.py --history "Gnawed Collarbone"
python ascan.py --history "Omen of Bartering"
python ascan.py --history "Sanguar Oil"
python ascan.py --history "Verisium"
```

With the [scheduled archive](GOLD.md#scheduled-archive) installed, the NAS collects the references and daily history, and the desktop imports them alongside saved scan benchmarks. Use `--backfill` for a manual refresh when needed. It exits when finished. Each request retrieves the available daily history from poe.ninja for that league, including revisions. The [item index](currency_extras.json) also tracks 17 Forgemarks, all three Verisium variants and 32 quoted Omens, including Omen of Bartering, without requiring ownership. Twelve more Omens in the [exchange catalog](https://poe2db.tw/us/Currency_Exchange) had no current poe.ninja quote on Dec 19. Those can be counted without assigning a price. Each successful item is saved separately. Repeating the command skips intact items for an hour or until the UTC date changes. Failed items and missing saved rows can be retried immediately. A missing price stays missing. The source may have limited history.

`--history` works offline and shows direct quotes per item. The Divine Orb row under Ex means Exalts per Divine. Dates are UTC calendar days, so the launch date covers only part of a day. A partial row was last fetched during that day. An asterisk marks zero or missing reported volume. Daily rates cannot reconstruct historical holdings, spreads or executable stock.

The same backfill imports desktop benchmark logs and, when the laptop share is connected, rebuilds rates from the league's OCR books. For a given scan and item the captured book takes priority. A log-only entry shows the time the watcher wrote the rate. The archive is in `leagues/conquerors-of-wraeclast/history.sqlite3`. The `daily` table and `benchmarks` view keep the sources separate. A historical rate can come from a single available pair in an incomplete scan.

The original 2025 scan files have their own archive. These commands never fetch website prices or change the current league.

```powershell
python ascan.py --backfill --legacy-2025
python ascan.py --history "Exalted Orb" --legacy-2025
```

## Which prices drive a trade?

The ranking metric is Divine profit per million gold spent (`Div/1M gold`). Compare it with [Divine cost per million gold generated](GOLD.md#comparing-vendor-methods) at the same benchmark. The normalized rate does not imply a million gold can be spent at that price.

To qualify for an alert a loop must return every unit of the starting investment. A surplus may be in any priced currency. The watcher checks owned balances independently of optional Divine funding. Funded paths must also restore the Divines spent. The model uses available reverse depth and adds the gold fee for any required buyback. It skips funding variants that would reuse the same currency pair on the route. Only the remaining assets count toward profit.

Actual order costs can differ from the model. In scan 5, collecting a completed order with unused input credited some gold. Canceling the unfilled listing forfeited its posting fee. Keep that charge separate from any replacement order.

The live watcher uses a single scan ID from the active launcher session. Divine Orb is worth 1. For each direct Divine pair it weights the reciprocal of each competing ratio by offered Divine stock across rows 1 through 5. Starter pairs cover Divine, Chaos and Exalted. The wallet's website prices, historical replays and archive never supply missing prices to the live trading model.

The watcher checks both sides of each configured pair, the first level, depth validity and direct Divine benchmarks. With three or four currencies it checks every simple triangle and four-leg route in both directions from each start, then simulates candidates with a profitable top quote. For a starting balance of up to 32 units without a funding conversion it tries every whole size. Larger balances and funding conversions use percentage steps. Larger custom checklists still use bounded route discovery.

If a timeout leaves a pair missing, rerun the scan. A new scan or launcher session invalidates previous alerts. Quote age is shown from the earliest capture and has no automatic time cutoff. Check every leg, depth and fee before a trade. OCR errors and moves after capture remain possible. The historical fee table still needs in-game verification.

## Trade history

Use desktop `python ascan.py --live` with the existing gold tracker running. Let the stash and inventory reader show **Checked** or **Saved** within 15 minutes before the scan. Leave the alert active and place orders yourself. The tracker must see the first matching posting fee within five minutes of the alert. Once that happens there is no time limit on waiting for fills. Collect all orders before showing the currency tab and bag together again. Do this before another scan, edit or unrelated transaction.

The first wallet change triggers a check. The [trade log](trade_log.py) reads the existing wallet history and passive gold observations. An unattended entry needs consistent hideout observations. Other currencies must stay unchanged. A visible gold credit alongside the expected charges can produce **Review**, even across brief unchanged focus returns. A canceled order that leaves the wallet unchanged cannot trigger a balance update.

Before you trade, **Skip trade** opts out of automatic logging for that opportunity. **Log Trade** optionally pins the forecast for manual entry or a pending attempt. Leave the alert open for hands-off logging. After a match, **Trade logged automatically** replaces the forecast and shows the saved time, net change, gold spent and value at scan prices. **View trade** opens that record. If the totals need checking, use **Review trade** to inspect the observed and predicted changes. **Done** closes the summary and keeps the record. It also leaves a pending attempt eligible to match. On restart the overlay can show the latest scan's saved result without reactivating its quote.

Switching focus between orders can still yield **Matched**. The tracker must see unchanged gold when focus returns within five minutes, the same session and hideout, no area crossings, a fresh starting wallet, and the exact wallet changes and sequence of visible fees. A fee that occurs while tracking is interrupted still blocks automatic matching. In **Trade history**, **View trade** switches records. The status appears above the trade details. To verify individual fills, use **Enter actual orders**, check the amounts, then choose **Confirm actual orders**.

| Trade history status | Meaning |
|---|---|
| Pending | The alert is saved. No usable follow-up wallet change has been linked yet. |
| Matched | The observed currency changes and ordered gold debits match the forecast. Individual order fills remain unknown. |
| Review | Check the wallet differences and gold events. A stale baseline or an interruption can make attribution uncertain. |
| Confirmed | You accepted the observed totals without specifying individual orders. |
| Verified | Order details were entered from evidence, including actual charges and refunds. |

Open **Trade history** on the overlay even after the alert is gone. **Confirm observed totals** is available with clean gold readings. Use it only if every displayed change belongs to the attempt. For individual fills, **Enter actual orders** starts with editable planned amounts. Use **+** to add a retry and **−** to drop an unplaced order. Fill in offer, ask, spent, got, fee and refund separately. Choose **Partial** for a short fill. For an unfilled cancellation use **Cancelled**, zero spent and zero received, and retain the fee. Only enter a refund if it was observed. A later edit preserves the prior verified order details.

The league's [executed_trades.csv](leagues/conquerors-of-wraeclast/live/executed_trades.csv) keeps one attempt per session, scan and alert time, including its retries. The original nine columns remain forecast fields. The original orders, rates, observed changes, confirmed fills and variances live on that same row. **Scan value** marks net changes at the original rates and excludes gold. A positive estimate can coexist with a shortfall in starting currency. No trade action changes the wallet or replays a market scan. No new screen capture or background service is needed.

### Scan 9 timing check

The [December 19 recording](<K:/obs-landing/004-getting-the-tracking-going/2026-12-19 02-02-19.mp4>) shows 19 Chaos received for one Divine at 18:48. At 19:22 the second order shows **Order Completed** with 45 Vaal and one Chaos returned against 47 requested for 19 Chaos. Gold rose by 320 at collection. The order for one Divine at 44 Vaal was still listed at 25:26.5 and completed by 25:27, about six minutes after posting. The completion label alone cannot establish quantities.

The wallet changed at 02:30:00 Central, after collection. The independent check read only the alert, gold and wallet data and returned **Review** at 02:30:01. It observed one extra Chaos, one extra Vaal, no Divine change and 11,040 gold spent net. A forecast had already been pinned manually, and the evidence was attached to that row after detection. This tested live detection independently of the pin. Automatic creation of a new trade in the desktop app still required a separate trial.

## Optional in-game scan

The laptop owns `D:\mercantile_processing`. The desktop's default alias is `P:\`. It reached the processing share through a different address from the October inventory on December 18. To use another verified mapping, set `$env:POM_PROCESSING_ROOT` in the desktop PowerShell session to the absolute share root, excluding the leagues subfolder. Keep old launchers closed. Running gui.py directly selects the old wallet and old shared folder.

Run `python ascan.py --check` for a read-only preflight. It checks the league dates, wallet, active checklist, staged script, directories and counter state. A pass confirms file access only. It cannot verify that the OCR process is running or that game controls work. The same checks run at live startup and before capture.

Choose a preset on the desktop **between completed scans**. This saves a backup under the league's `live` folder and replaces the active pairs and preset limits while keeping timing and cycle count. The v7 laptop watcher reloads the checklist on the next capture. The selection persists until changed. Choosing a preset leaves the scan trigger to you.

| Command | Books per cycle |
|---|---|
| `python ascan.py --preset starter` | 3 covering Divine/Exalted, Divine/Chaos and Chaos/Exalted |
| `python ascan.py --preset alchemy` | 6 covering the starter books plus Divine/Alchemy, Chaos/Alchemy and Exalted/Alchemy |
| `python ascan.py --preset alchemy-capped` | The same six books with a 50,000-gold ceiling and at most one Divine from the wallet. No Vaal orders. |
| `python ascan.py --preset vaal` | 9 covering the Alchemy preset plus Divine/Vaal, Chaos/Vaal and Exalted/Vaal |

The Vaal preset limits each proposed route to one Divine from the wallet and 50,000 gold, including funding and buyback fees. Live analysis uses the smaller of that fee ceiling and the latest observed gold balance. Check the actual posting fees before trading. The [PoE 2 currency exchange table](https://www.poe2wiki.net/wiki/Currency_Exchange_Market) lists 160 gold per Vaal requested. The scanner checks three- and four-leg routes from every funded start. Switching back to `alchemy` or `starter` removes the Vaal preset limits. For an offline nine-book replay, use `--preset vaal` on the first run. It applies the configured limits without reading the live gold balance.

1. On the desktop, run `python ascan.py --prepare` once to stage the laptop files. This creates a separate league folder. Repeating it preserves the scan counters and any edited trade configuration.
2. On BagginsCache, open PowerShell and use the project interpreter directly. No activation is needed.

   ```powershell
   Set-Location D:\mercantile_processing\leagues\conquerors-of-wraeclast
   & 'D:\dev\pathOfMercantile\venv\Scripts\python.exe' .\ocr_watchdog.py --digits-first
   ```

   Wait for the v7 banner, the active checklist and SERVICE RUNNING. Leave it open. It watches for new files. With digits first, DocStrange loads only if needed. Omit the flag to use DocStrange on every frame.
3. On the desktop, run `python ascan.py --live` from the repo. This starts the watcher and overlay. Focus PoE 2 or the overlay for shortcuts. Ctrl+Shift+F5 audits the same wallet. Ctrl+Shift+F6 opens the active shared config. Ctrl+Shift+F7 toggles the wallet estimate.
4. Stand near Ange in the hideout with her name visible and all panels closed. With Path of Exile 2 focused, press Ctrl+Shift+F8 once and release the keys. Live capture starts without a confirmation dialog. If launched from the overlay, focus the game within 15 seconds. The overlay shows capture status and ignores further scan requests during capture. On the calibrated 2560 × 1440 primary display, the scanner presses I once if the inventory shifts the exchange left and checks that the exchange recenters. It clicks visible currency names and falls back to typing in the picker when necessary. Supervise the cycle and leave the mouse and keyboard alone until it finishes. Each pair needs one capture showing both sides. If navigation fails, close any panels before retrying.
5. Check one screenshot per configured pair against the ratios, stock and timestamps in the league's market_data.csv. Any trades are manual. Use [Trade history](#trade-history) to compare the results.
6. Once capture completes, press Ctrl+Shift+F9 twice within three seconds to close the overlay and its watcher. Holding the keys counts as one press. The quit shortcut is disabled during capture. Use Ctrl+C on the laptop to stop OCR. Closing the overlay alone does not cancel a running scan.

### Laptop OCR recovery

The v7 watcher accepts DocStrange Markdown tables, HTML tables and legacy JSON. All use the same checks for book sides, numeric cells and ordered prices. Rows beginning with < or > are cumulative depth beyond a displayed price and are excluded. A parsing failure keeps raw text beside the failed capture. Inference time is logged separately from file stabilization. The 25-second idle timeout waits for active inference and pending frames for that scan.

The optional digit reader uses NumPy and OpenCV plus the 20 local template images under `templates/numbers`. Keep the images with the scanner when moving machines. The reader expects a 270 × 520 capture and five explicit rows per side. It matches individual glyphs inside each cell. Unsupported layouts and uncertain matches fall back to the model for the whole frame. Missing OpenCV or templates also select the model. Before pricing a live scan or publishing a profit alert, the desktop checks each completed PNG and its pair, league, lot and timestamp against the CSV. All five levels on both sides must agree, including stock and decimal placement. A model fallback alone cannot clear a failed digit check. The active watcher passes no custom prompt to DocStrange. A local package customization may still affect it.

### Offline replay

Run `python replay_exchange.py 2` or `python replay_exchange.py 5` on the desktop for a saved scan. For a different scan supply the scan ID and `--source` pointing at the folder of matching PNG/JSON files. Add `--preset alchemy` on the first replay of a six-pair scan. The replay uses the digit reader and stops if uncertain. The first run saves the current wallet, league and checklist in `leagues/conquerors-of-wraeclast/replays/scan_NNNNNN`. Keep the original captures there for repeat runs without a source. The report uses the current fee lookup. Its timestamp is analysis time. The CSV contains the original capture times. The replay never signals live completion or records a trade.

Use `--record-wealth` only when the saved replay wallet is appropriate for the capture. This optionally adds one labeled historical estimate per scan ID at the oldest capture time. Ordinary replay leaves the wallet history alone. Neither operation publishes trade alerts. The original reference and replays 2 and 3 have already been recorded for this league.

### Checks on December 18

- Historical scan 56 recorded both directions of the Divine/Exalted market. Lots 000 and 005 show stock 1 at 923 Exalted per Divine and stock 14,560 at 910 Exalted per Divine on opposite sides of the two captures. Competing stock is modeled in the currency received when trading in reverse. Scan 161 had ample stock either way. Its 137 versus 138 Exalted remainder comes from rounding up a floating point reciprocal on a different leg.
- The old finder returned only the Chaos start on scan 2 and all three starts on scan 161. The simulator now tries each rotation of each detected cycle, keeping the original inventory, optional Divine funding and percentage sizing rules. It requires a fill on every leg. A partial position may have value but is excluded from closed-loop rankings. Discovery and sizing remain non-exhaustive.
- Scan 2 modeled 1 Divine to 19 Chaos to 287 Exalted. Repurchasing 1 Divine for 270 left 17 Exalted for 38,280 gold. The three images span 17 seconds. Scan 3 used shorter glyphs in 274.50 and 275.50. The new shape comparison and Markdown fallback agreed on that book. Its three frames modeled 1 Exalted left for 36,840 gold. Both estimates assume whole units at displayed ratios. Recheck current quotes, fill sizes and fees.
- Live scan 4 completed at 22:43 Central. All three pairs reached the watcher with five levels per side, 30 rows in total. No profitable loop was found. The wallet recorded one live entry with three scan prices and 20 reference prices. At the time the holdings came from 14:23.
- The desktop reader matched both Dec 18 screenshots. The 23:01 screenshot had 24 holdings and 12 changes, including 90 + 10 Augmentations and 2 + 1 Regal Shards. That reading was saved once, followed by a separate reference price refresh. The first passive stash update still needs verification in play.
- Scan 5 completed at 23:12 Central with six books. Offline replay matched all 60 price and stock rows. The original recommendation spent 16 Alchemy and modeled a return of 9 Alchemy plus 11 Exalted. Marking leftovers at benchmark prices hid a shortfall. The revised ranking rejected it and instead modeled 5 Chaos → 46 Alchemy → 75 Exalted → 5 Chaos plus 4 Exalted, for 19,000 gold. That alternative was never executed.
- [Scan 5 recording and transcript](<K:/obs-landing/004-getting-the-tracking-going/Scan 5 - Last five minutes/Transcript.html>) show the original attempt. The first order used 13 Alchemy for 22 Exalted, returning 3 Alchemy and 480 of the 3,120 gold. Then 15 Exalted bought 1 Chaos for 160 gold. The unfilled 10 Alchemy order cost 2,000 gold even after cancellation. The replacement bought 9 Alchemy for 1,800 gold. The net was +7 Exalted, −4 Alchemy and −6,600 gold. The in-game balance fell from 188,943 to 182,343. These are observations for the original alert, separate from the corrected offline replay.
- The currency reader checks complete joined shapes against stack-specific glyphs. The exchange reader verifies complete components against its own stock and ratio fonts. Testing covered 990 touching two- and three-digit stack numbers, 287 saved books and 758 artificially tightened exchange cells. In the tightened set, 260 matched the untightened rendering and 498 were rejected. There were no changed values accepted. The laptop reader was staged at 23:25:44 Central and loads on OCR restart with `--digits-first`.
- At 23:38 Central the approved desktop restart loaded the revised ranking, passive currency reader and Trade history. The log confirmed automatic saving after three matching views. Scan 5 is the first verified entry. The post-trade stash was unavailable for that attempt, so the four orders came from the recording and actual gold events. An isolated test paired those gold readings with simulated post-trade balances. It correctly required review and confirmed the same totals. The next check is a fresh live wallet comparison. All 95 offline tests passed.
- At 23:48 Central desktop ascan and the teleprompter display reloaded with the compact history and separate currency panel. The gold observer continued the original session, opening at 180,029. The wallet footer now renders the status text instead of a color code. All 99 tests passed. The laptop watchdog was restarted separately by Ted.
- Dec 18, 23:50–23:55 Central. The wallet held five attempted updates in Shoreline Hideout and Kingsmarch. Each identified the Exalted Orb slot. A count of 12 separated a bright area of the artwork from its outline and produced an extra connected component. The reader now ignores that shape only on a verified Exalted Orb with a pixel-identical unprinted suffix. The same check passed both reference layouts, retained the earlier counts of 5 and 7 and rejected a damaged third digit. A held read now identifies the affected currency or slot. All 102 tests passed before the 23:58 display reload. The original gold session stayed active.
- The digit reader accepted 272 of 272 archived 2025 captures paired with the committed CSV, up from 211. All 2,720 stock cells matched. There were 88 differing ratio cells, including 41 empty historical ratios. Representative original images confirmed the small glyphs. Acceptance measures coverage. The old OCR file is imperfect and future layouts may change. The historical files were left intact.

On December 18, the laptop finder reported DocStrange 1.1.8, watchdog 6.0.0, NumPy 1.26.4 and torch 2.10.0.dev20251123+cu130 in the project venv. The default Python 3.13.7 loaded NumPy 2.4.6 and failed at extractor startup. The project interpreter above successfully initialized the extractor in local GPU mode and reached SERVICE RUNNING with three pairs. The layout loader fell back to the cache folder and torchvision warned that image.pyd failed to load. Verify actual screenshot processing and accuracy before changing packages. Startup alone does not establish GPU utilization or throughput.

If DocStrange rejects NumPy 2, leave the laptop's global packages alone. A copy of the standalone desktop helper `find_ocr.py` was staged separately in this league's laptop folder. Run `python .\find_ocr.py` there. It reads package metadata from the current interpreter and common project and environment folders. You can append another project directory to search. Run the printed PowerShell command for a recognized environment to use its Python directly. Confirm GPU initialization and SERVICE RUNNING before desktop capture.

If no matching environment appears and the helper offers `--numpy1`, that option installs a NumPy 1.26.4 wheel in a temporary folder and starts the staged watcher with that folder first on its Python path. It reuses the other installed packages, which may still be incompatible. The temporary folder is removed on normal exit. This trial requires a wheel download or a cached wheel. It does not repair or change the existing environment.

Live books, captures, alerts and the active config live under P:\leagues\conquerors-of-wraeclast. Desktop live logs and the processed marker live under leagues\conquerors-of-wraeclast\live. Scan IDs start in their own folder. Leave the old state in place.

## Recovery and handoff, December 18

Git excludes the balances, snapshots, archives and live logs. Keep those with the league metadata and preserve the laptop books, config and scan counter together. Pause capture before taking copies. Use SQLite's backup API for each database. Restore into a new local directory, run `PRAGMA integrity_check`, and compare profile, daily, fetches, scans, logged and benchmarks against the source before choosing a replacement. Never reset the counter to recover a missing file. The provider may cease serving older dates.

Temporary restore checks matched both archives, including 485 daily quotes and 1,285 legacy benchmarks. The [scheduled archive](GOLD.md#scheduled-archive) provides recurring database backups after installation. Keep the entire league folder, including snapshots, live logs and any recorded replay files, together. Run the offline tests with `python -B -m unittest discover -p "test_*.py" -q -b`. A temporary replay with the staged v7 files completed both saved scans and preserved the previous total after a deliberately incomplete third batch. The next check is a user-supervised capture after both processes reload.

## December 19 display and index update

The 00:03 Central wallet change confirmed 12 Exalted Orbs. A later view flagged five unknown stacks and preserved that wallet. The 00:18 reference refresh and backfill covered 49 additional category items with 1,053 available daily pair quotes, including the previously tracked Omen of Bartering. The display and ascan reloaded with the original gold recorder still active. The market preset remains six pairs.

To rebuild the extra templates, use the filenames in `currency_extras.json`. The priced assets come from the poe.ninja Forgemarks, Verisium and Ritual overview entries under `https://assets.poe.ninja/poe2/items/stackablecurrency/` and `https://assets.poe.ninja/poe2/items/omen/`. The other Omen references come from `https://cdn.poe2db.tw/image/Art/2DItems/Currency/Omens/`. Pass a mapping of name to 108 × 108 RGBA arrays to `currency_tab.calibrate_extras` offline. Use the current display names for the wallet. The market IDs for Sanguar Oil, Resin and Thread still use older names. Gold costs follow the exchange catalog. Only enable a live pair once both in-game name selectors have been verified.

The inventory exception list is separate from pricing. To rebuild `bag_exclusions.npz`, use its keys as the allowlist and match them to the English names and image URLs in the Conquerors poe.ninja `Essences` and `Runes` overviews. The December 19 set includes 82 essences and 55 items ending in ` Rune`. Pass the same 108 × 108 RGBA mapping format to `currency_tab.calibrate_bag_exclusions`. The reader compares only the lower icon strips and caches the decision until the artwork changes. No network requests run during recognition.

The next stash view showed six crafting stacks. One Sanguar Resin produced an extra bright component beside the 1. The stack reader accepts that highlight only when the entire suffix matches the verified artwork. A moving 141-stack in the bag was regular Verisium. The three Verisium variants have independent icons, fees and quotes. The reader names both positions when two flexible or bag slots are held. A temporary replay of the 00:26 Central view found 31 priced holdings. The original session continued through the desktop-only reload at 00:29. All 112 tests passed at that checkpoint.

## December 19 accuracy checks

At 00:48 Central, the Exalted Orb reflection overlapped the right edge of a zero. The single-slot sample read 20 after the artwork fix. The rest of that wallet was unavailable. Its balance was left untouched. Two original screenshots passed and 49,950 generated stack cases across 25 calibrated backgrounds returned the expected counts. Coverage is limited to the tested font, artwork and resolution.

Current-league backfill checks completed images against the same rows as the live watcher. A historical preset can differ from today's selection. Each included pair must have both complete sides. Unreadable scans are reported and held out of the new import. Existing research history and the older league archive remain source records.

The exchange replay covered 287 captures. The old CSV had 41 blank ratios and 47 disagreements across 57 images. Visual inspection of each of the 88 rows confirmed the new readings. The independent decimal labels in `test_data/exchange_decimal_cases.csv` use the original screen orientation. Run `python -B -m unittest test_exchange_ocr.OcrTests.test_visually_checked_decimal_ratios -v` with the local screenshots present to repeat the check. The local audit is at `leagues/legacy-2025/live/ocr-review-20261219.csv`. The check compares the same image, side and depth, independent of the fetched reference price or daily price history.

The desktop launcher reloaded at 01:09 Central. The laptop copy of `exchange_digits.py` matched preflight and needs a watchdog restart to load. The gold reader will load its stricter signatures at the next recorder start. All 122 offline tests passed.
