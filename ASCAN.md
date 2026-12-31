# ascan | Conquerors of Wraeclast

Run commands in desktop PowerShell from the project root unless a step says **laptop**. For routine play use [Desktop sessions](#desktop-sessions). For exchange capture see [Optional in-game scan](#optional-in-game-scan). Check the [active checklist](#active-checklist-and-available-presets) before relying on any saved example.

[Gold and the private archive](GOLD.md) covers the teleprompter, session reports and scheduled jobs. [Trade history](#trade-history) covers recording orders and checking actual results.

## Desktop sessions

[Path of Mercantile for Windows](LAUNCHER.md) offers a tray and a **Start Playing** command using the same session supervisor. Use either entry point for a session.

From desktop PowerShell, use one terminal for the gold tracker, teleprompter, ascan alert, wallet reader and arbitrage watcher.

```powershell
Set-Location -LiteralPath D:\github\pathOfMercantile
python .\session.py start
```

Leave the terminal open. Start PoE 2 before or after the command. The launcher waits for the game window before starting a fresh session. Switching focus, minimizing or zoning keeps the same session. Exiting or crashing the attached game process ends it, flushes the gold history and closes the desktop trackers. Run the command again after a crash. For a final balance, let the currency tab and inventory reach **Checked** or **Saved** before quitting.

Use Ctrl+C in the session terminal or `python .\session.py stop` in another terminal to finish early. The combined supervisor owns three independent components. A recorder, ascan or display exit leaves the other two and the evidence writer running. No component restarts automatically. An analysis watcher failure leaves the wallet available and blocks new scans until ascan is reloaded. Existing gold and execution checks still apply to financial recommendations.

Desktop ascan needs the laptop processing share even for passive balance updates. When a shared file is inaccessible at startup, the combined launcher can retry every 30 seconds while gold tracking continues. A failed configuration or code comparison needs attention. The laptop OCR process is needed only for exchange scans. Start it [on the laptop](#optional-in-game-scan) and confirm **SERVICE RUNNING** before Ctrl+Shift+F8. The desktop launcher leaves laptop OCR, recording, transcription and scheduled archive jobs alone.

### Recover one component during play

Pause play and trading. Check [Session status](LAUNCHER.md#component-recovery) or run `python .\session.py status`. The terminal reports process presence and exits. Verify actual readings on the displays. Resolve any pending captures, analysis or orders before restoring ascan.

Use only the command offered for the missing component and confirm with `YES` when ready.

| Component | Command | Check after recovery |
| --- | --- | --- |
| Recorder | `python .\session.py recover gold` | Same gameplay ID, opening time and balance. Check a fresh reading. Missed time remains unobserved. |
| Display | `python .\session.py recover display` | The teleprompter reopens. Tracking continues throughout. |
| Ascan | `python .\session.py recover ascan` | New scanner ID, current wallet feed and OCR readiness. Review saved orders and unsaved desk work. |

The original supervisor starts only the requested component, using its startup environment. A request expires on a new exit, separate replacement or session shutdown. Acceptance means requested. Check for fresh evidence before continuing. If the recorder ran without confirming its ID, inspect the logs first. An ordinary fresh start creates a new session.

Separately launched replacements keep their own stop controls. To keep combined ownership after an intentional component stop, use the same recovery command while the supervisor is still running.

### What to restart

Finish capture, wait for desktop analysis and reconcile any outstanding trade first. A desktop ascan restart creates a new scanner session. The gold session has a separate ID.

| Change or task | Action |
| --- | --- |
| Read balances or check the archive | No restart or exchange scan. Use [Wallet estimate](#wallet-estimate) or [Scheduled archive](GOLD.md#scheduled-archive). |
| Change coverage between scans | No restart. **Edit search** changes discovery coverage for this desktop session. Check the search title, timing and readiness before pressing Ctrl+Shift+F8. Each capture saves the ordered pairs and effective policy. |
| Reload only desktop ascan or its arb watcher | Press Ctrl+Shift+F9 twice within three seconds, wait for ascan to stop, then [recover ascan](#recover-one-component-during-play). For standalone operation use `python .\ascan.py --live`. Keep the original gold recorder running. |
| Reload just the teleprompter | Use **Close overlays** and [reopen the display](GOLD.md#teleprompter) against the existing recorder. |
| Change staged OCR code or number templates | Review and stage matching files between scans. Restart the laptop watchdog to load them. Run `python .\ascan.py --check` on the desktop. Reload any affected long-running desktop code separately. |
| Reload the gold recorder during the same play session | Use `python .\campaign_gold.py --stop`, wait for the recorder to finish and [recover gold](#recover-one-component-during-play). The supervisor keeps its original settings. Use the full resume procedure below if the supervisor itself needs replacement. |

For a recorder upgrade, keep PoE running. Note the latest `gold_sessions.id` in the league's `observations.sqlite3` before stopping the combined launcher. Wait for the trackers to exit, then run `python .\session.py start --resume-session ID` with that ID and the same wallet. Only the most recent stopped session is eligible. This preserves the opening time and balance and records the interruption as unobserved. Use ordinary `start` after game exit or for a new play session.

## Operating boundaries

ascan is private desktop automation with laptop OCR. Ted controls capture, trades and infrastructure decisions. The desktop repo owns the source and league metadata. The laptop share holds the persistent checklist and legacy preset limits. Arbitrage Alert prepares the market list for each manual capture. Keep the originals, the website price archive and the live order books separate.

Use the league paths below. Some root-level files belong to the older workflow and remain tracked by Git. Avoid launching `gui.py` directly or using the root-level wallet, counter or CSVs for this league. The [private PostgreSQL archive](GOLD.md#nas-setup) receives desktop history. Local observation can continue during NAS downtime. The laptop share is a separate dependency.

Use the established Windows desktop Python 3.11 environment. For a fresh desktop run `python -m pip install -r .\requirements.txt` from the repository. This includes pywin32, PyAutoGUI, image and time libraries. The laptop uses its existing OCR venv. Keep DocStrange, torch and its CUDA stack separate from the desktop requirements. No new laptop packages are needed for v9.

Desktop ascan owns its [function-key listener](desk_shortcuts.py). On exit it removes the Windows hook on the installing thread and joins that thread before destroying Tk. The optional launcher and the command line use the same exit path. No need to uninstall an existing `keyboard` package. If the parent reports a child error after “Overlay Shutdown Complete”, keep the error and Windows Application events. The last GUI message only confirms application cleanup.

## Wallet estimate

**Shared files slow** in Arbitrage Alert means the desktop is still waiting for scan data. **Check shared files** means a shared snapshot failed or arrived too late. **Updating scan state** means the run changed during a read. **Waiting for coherent result** means the scan, completion or alert identities could not be reconciled. The laptop may still be running. Check the wallet's own status separately. Its local readings and the local order journal can continue while the share is unavailable.

**Calculating** shows the last valid route and size counts for this scan. A missed update leaves them in place. **Local progress delayed** means the desk has been unable to refresh those counts. They can advance while the shared folder is disconnected. Even the final route count cannot enable a trade. The desktop checks the full result when the watcher finishes.

The desk allows one shared read and one independent local progress read at a time. Shared replies that cross a new capture or manual log request, go backwards in scan or revision, or reach the existing five-second feed freshness threshold cannot restore trading instructions. A new coherent read restores the desk automatically. If a manual request was blocked, review the displayed result before pressing the shortcut again. Recovery never replays a click or starts a scan. Slow reads log the longest stage, duration and error class or code in the desktop session log. **Journal delayed** means the last local order observation is for reference only.

**Feed health.** The displayed balance time is the last successful check. An old balance can coexist with a current heartbeat. **Away** and **Audit open** still publish while capture pauses. **Reader retrying** means a read failed and normal scheduling continues. **No feed** means there is no readable sample yet. **Feed stale** means the last heartbeat is over five seconds old. The last valuation remains visible with its original timestamp. **Reader offline** indicates a reported initialization failure and **Reader stopped** indicates orderly reader shutdown. Use `python session.py status` to check process ownership separately.

If the feed stalls, the next clear paired check can reconcile balances, but it cannot reconstruct missed pickup times. Clear any stash search that dims the icons. The desktop writes private diagnostics only on a gap or recovery to the league's `live/reader-health.jsonl` (UTC, rotates at 32 KiB with one previous file). A gap sample records the reader stage, time since Tk dispatched the game check and the last reader poll, Windows menu or move/resize flags, exception class and up to eight code locations. No keystrokes, local variable values or images. A recovery alone can mean the process could not sample itself during the gap. There is no automatic restart.

The desktop overlay and terminal share `leagues/conquerors-of-wraeclast/my_currency.json`, [one calculation](wealth.py) and `live/wealth_log.csv` under that league. An exchange scan updates prices. [Log Trade](#trade-history) compares a forecast with observed results and leaves quantities alone.

With desktop ascan running, focus the English 2560 × 1440 game client. Open the currency stash tab with inventory visible. Leave the pointer outside both reading areas with no tooltip for about three seconds. The gap in the middle is convenient. The desktop reader crops stash and inventory from a single frame and requires three matching clear views of both counts. It discards the pixels between panels. **Saved** means quantities changed. **Checked** means they already matched. The reader sends no input and requires no laptop OCR. An unchanged check refreshes the read clock and can update `currency_checks` without adding a wealth row.

Each paired check updates the items that view can confirm. Moving two Exalted Orbs from a bag to a stash with five leaves the wallet at seven. A check retires inventory estimates for the confirmed items, including unchanged totals. Other pickups wait for their own tab. A price refresh can change the estimate without producing a quantity gain.

**Opening inventory during play** also samples the bag. Start both readers with `python .\session.py start`. Leave the grid visible and clear for about a second. **Bag checked** establishes or repeats a count. **Bag +1 Divine** means one more Divine is visible than at the previous clear bag view. **Bag unclear** skips the sample. The reader requires three matching views and never treats a hidden bag as empty.

The **Bag estimate** on both displays includes measured changes in carried stacks. The [calculation](inventory_value.py) replays the existing session observations against saved balances. A clear paired check supplies a baseline. Without one the first ordinary inventory view establishes the bag counts. A stash, exchange, market or vendor interaction, an edit or a gap in recording breaks the comparison. A new paired check or clear inventory baseline is then needed. Already observed changes remain provisional until checked or the session ends. Missed transfers can temporarily distort the estimate. Open both panels before quitting to reconcile. Inventory alone never changes saved holdings, the full check clock, available trade capital or the trade log.

Open **Bag changes** in the [session review](GOLD.md#reports) for raw counts. **Currency timing** shows what counted toward wealth and when. A combined check can confirm all or part of its change at earlier observations. An unsupported difference stays at the check. Multiple changes between observations can offset each other.

The teleprompter’s currency panel shows the same estimated Div net worth, pricing coverage, reader status and age of the last clear observation. **Away** means PoE 2 lacks focus. **Watching** means the reader is looking for the stash. **Move cursor**, **Covered**, **Check tab**, **Open inventory** or **Check panels** explain why the reader is waiting. **Check reading** holds uncertain totals for audit. The status is also beside **Audit balances** in the compact wallet under Arbitrage Alert. A new clear reading can refresh the teleprompter clock with no change to the wallet save time. Opening the wallet audit pauses the reader.

**Single items without a numeral.** Only on the native inventory grid, a one-item bag limit plus a clear icon winner and a matching complete sprite can establish one unit. Stackable currencies and stash slots still require their own count evidence. Missing artwork, an overlay or a close competitor keeps the ordinary guards. A cap of one alone proves nothing.

**Checked · 1 held** means the rest of the paired wallet was checked, but a bag object could also be a quest item. The same picture can represent both versions. Keep the object in place. The affected name stays out of both the confirmed split and funding. Its last saved quantity is preserved, even if a stack of that name is visible elsewhere. The audit and currency check record the affected names in coverage.bag_aliases and coverage.held. The inventory-only feed withholds a full baseline and can still report unrelated positive sightings. A later unambiguous in-scope confirmation uses the existing movement and hidden-tab rules.

**Review a missing count.** After three matching Currency and inventory views, Ctrl+Shift+F5 can offer **Approve totals** when only the count in an identified fixed socket failed. Enter each missing positive count at the top. Check the proposed changes, including any zeroes. If unclassified bag cells are listed, verify that none contains additional currency before checking the box. If uncertain, close the audit and open the tab again. Nothing is saved by closing it.

This review carries forward only the independent fixed totals in the Review column. Held, split, hidden and multi-tab amounts keep their saved values. A covered cell, an unidentified stack warning or a second stack of the failed item prevents this shortcut. An approval is one manual Edit. It never creates a clean paired read, a bag baseline or a new freshness time. Changed amounts are excluded from funding until a clear in-scope confirmation. Ordinary automatic saves and the separate partial-wallet study keep their existing rules.

**Session net** counts signed currency movements measured during the gold session. A new session starts a separate baseline for each currency. The first successful check of that balance counts even when it made no change to the saved wallet. A dedicated tab cannot establish the starting balance of an unrelated currency. The session ID and its baselines survive midnight and display reloads.

The first bag view establishes what was already in hand. Supported changes between comparable bag views count at first sight, even before the first stash check. At that check, the reader separates newly covered stock and any remaining difference from the prior session. Those units affect wealth and stay out of performance, including longer time windows. If you gain 3 Ex before the check and the wallet is down 17 Ex, a supported gain of 3 Ex counts in this session and the other −20 Ex appears as unobserved. The time of that earlier change is unknown. After the baseline, later unexplained differences count at confirmation.

**CHANGE** shows the latest counted movement and its local time, which can precede the session. **Last read** in the desktop wallet and **Updated** on the teleprompter show the most recent clear paired view. The reader checkpoints the paired bag split and first and last clear times of a visit in `observations.sqlite3` when available. Failed checks leave the timestamp alone.

Both differences use current prices. Repricing can change the Ex value of a gain without advancing the change clock. A dash means the comparison is unavailable, including when a changed item lacks a price. Counted movements include trade proceeds, spending and explicit balance corrections. Use Trade history for realized trading results.


Click **Audit balances** or press **Ctrl+Shift+F5** to inspect the stash, bag, sum, prior and saved balances. Edit **Set to** and choose **Save balances** to correct them. Reading pauses while this window is open. For approval before saving, uncheck **Auto-save clear reads this session** before opening the stash. Reopen the audit when **Review changes** appears. Auto-save returns on the next launch.

**Reading 1/3** means the first paired view is in. **Held · R1 C9 icon** means the item in inventory row 1, column 9 was unclear. **Count** means the item matched but its quantity was unclear. **Watching · hold** or **Away · hold** refers to an earlier unresolved reading. The item may have moved since then. A pending proposal leaves the saved wallet intact. **Saved · 1 held** means the reader saved supported changes while retaining an unresolved balance. **Checked · 1 held** indicates a check with a hold, with no new save reported. The local `live/currency_holds.log` records stable failures with the time, slot, icon fingerprint, wallet match score and detected count. It rotates at 64 KiB with one prior file. It contains no screenshots.

The [reader](currency_tab.py) checks 37 fixed Currency slots, 14 flexible slots and 60 bag squares at 2560 × 1440. Its 577 labels include Breach Splinters, Idols, runes and essences. Manual names outside the catalog stay intact. When an earlier paired audit identifies a previously manual balance and the new catalog would change it, **Review changes** asks you to verify the total with **Ctrl+Shift+F5**.

**Dedicated tabs.** Open the personal Essence tab with your inventory visible. Pause until **Essence checked**. The [dedicated reader](dedicated_tabs.py) checks 82 known type and tier positions and four extra slots. The expanded grid moves six special crystals up one row and adds two bottom sockets. Those two can prove vacancy only. A stack there requires investigation. The four central extra slots can also hold other recognizable currencies, including Liquid Emotions. A conflicting tier, unclear quantity or unknown extra stack holds the proposal.

The reader combines stacks and inventory from one view. Opening another tab cannot add the same stored stack a second time. A smaller visible quantity can leave the earlier balance held pending reconciliation. New stored holdings raise wallet value. Only supported pickup observations count toward earnings on first discovery. **Check N essence slots** means some fixed positions still lack a verified quantity or empty reference. The other clear positions can update. An unclear bag or unidentified overflow stack can affect multiple totals and holds the whole proposal.

Ritual and the first Augments page accept positively identified Omen and rune stacks. Empty cells on these pages cannot establish zero. Other Augments pages, Breach, Delirium and Fragments have protection against a missing stack being erased by a Currency check. Their grids still need calibration. An unknown tab can supply bag context only.

**Transfers.** Every accepted tab uses the bag captured in the same frame. An old tab count is never added to a later bag or a second tab. If you intentionally split an item between two tabs, the saved figure can be low. The audit flags overlap. Check the total manually or consolidate the item on one tab and revisit both. The portfolio desk excludes unresolved balances from new funding and consolidation calculations. The wallet keeps the prior estimate until a clear check or correction. See the [capture contract](DATA_CAPTURE_HANDOFF.md#dedicated-stash-evidence).

The December 20 [exchange catalog](https://poe2db.tw/us/Currency_Exchange) had 592 non-gem names. Of these, 559 have individual labels. Another 22 share four artwork groups that count without a price. Ten multi-cell items and Expedition Logbook fall outside this grid. Fourteen additional stackables have labels beyond that exchange list. See [exceptions](currency_catalog_exceptions.json). Catalog coverage measures available templates, not accuracy on unseen native images. The reader still needs exact digits. Missing or obscured counts, including unnumbered items, can hold a check.

Run `python -B currency_catalog.py` for offline consistency or add `--online` to compare exchange names, fees and league price feeds without writing anything. Review differences before updating artwork, per-square limits, prices or fees. These checks never expand the trading checklist. The [Data Capture handoff](DATA_CAPTURE_HANDOFF.md) lists regression cases, evidence and ownership.

The bag and flexible slots distinguish Gnawed, Preserved and Ancient Jawbones, Ribs and Collarbones, plus Altered Collarbone, Preserved Cranium and Preserved Vertebrae. Moving a stack from the bag to a flexible slot changes the split while preserving the combined balance. A warning that moves with a stack can indicate missing artwork even when its quantity is legible.

The original references live in `currency_stack_samples.npz` and `currency_extra_samples.npz`. The reader checks the lower-right II or III separately from the upper-left quantity for Transmutation, Augmentation, Regal, Exalted and Chaos orbs. It verifies the family and tier even in dedicated stash slots. `currency_slot_samples.npz` holds fingerprints of empty tier slots and alternate inventory artwork without counts. A close contest between icons, partial badge or inconsistent tier holds the update.

At 2560 × 1440, bag columns 5 and 10 can draw an icon one pixel wider. A distinct but low-scoring match there gets a second comparison at the corrected width. Both comparisons must pick the same icon with a clear margin and the second must meet the normal confidence threshold. Quantities and tier badges always use the original pixels.

[Stack limits](currency_stack_limits.json) come from PoE2DB's [stackable currency](https://poe2db.tw/us/Stackable_Currency) and [Omens](https://poe2db.tw/us/Omen) listings. Apply each limit to one inventory square before summing stacks. The currency tab can hold larger amounts. A recognized decimal or K suffix such as `49.5K` goes into the diagnostics as displayed. The reader keeps the prior wallet until it sees an exact count or you correct the balance in the audit.

**Check reading** also holds the wallet for uncertain stacks, an empty result or three or more balances dropping to zero together. Clear the view and try again or correct it in the audit. A fingerprint speeds up repeated icon matching. Every pass checks the white outlined numbers, comparing stray reflections to calibrated artwork with only verified digits and their shadow masked. A clipped or unexplained suffix holds the update. The reader keeps [limited local diagnostic crops](GOLD.md#native-ocr-diagnostics).

For recurring reflections, the desktop reader also loads `currency_panel_art.npz` once at startup. A currency can have several bag and stash alignments. The exposed right edge selects one reference. The reader checks the bare artwork after the final digit even when an obstruction leaves too little of the next digit to detect. Unexplained fragments and conflicting matches hold the reading. The reader never trains itself on a saved count.

The fixed Currency slots allow small shading changes at the dark upper frame, outside the gap and numeral baseline. A vertical fragment of black type beyond the last digit can signal a covered suffix even when all its white ink is gone. If a single highlight touches the left side of a final digit in the gap before the bare reference, [native font stencils](stack_stencils.py) check the complete ink, shaded strokes and black outlines of every digit. No price or prior quantity participates.

**Empty slots.** The [vacancy verifier](vacancy_proof.py) checks against approved backgrounds for the relevant surface, position and layout. On an exact miss, it can explain a tiny local change on the one-pixel rim. Inventory alone also allows coloured light entering below the count band. The light must grow toward the edge and continue in the same columns outside the verification region. Both paths require the complete 60 × 60 fingerprint to match an already approved background after correcting only the affected edge in a copy. Equipment interiors remain distinct in passive and paired evidence. An unresolved background reports `vacancy` in a single bag warning, `unverified vacancy` in diagnostics and `u` in the passive mask.

For reviewed Currency and Essence positions, [empty silhouettes](currency_vacancies.json) can also verify minor frame shading. The 52 × 52 body, wider numeral strip and all 36 local peaks must match exactly. Each 10 × 10 block must agree in mean colour within half a level per channel, with an overall drift budget of 0.06 levels. No silhouette fallback applies to the bag or Currency flexible slots. Ritual and Augments remain positive-only. A missing number never proves a vacancy.

**Calibration.** Use only a reviewed native empty background with an existing approved digest. For each such 60 × 60 RGB crop, `vacancy_proof.profile` supplies the signed rim gradients and body sum. In `vacancy_edges.npz`, align `keys` (S32), `edges` (int16) and `body_sums` (int32) by digest. Align the bag-only `bag` keys and `strips` gradients separately. No gear or occupied samples belong in these arrays. Generate silhouette signatures and sums with `currency_tab.empty_features` (inset 16 for Currency, 20 for Essence). The fallback never learns from live observations. Keep the calibration assets, reader and evidence consumers together when integrating.

One Exalted Orb bag alignment has a shorter reference from a two-digit stack. Its `fringe` mask records only verified white glints in the two shadow columns before the strip. A lone 1 or 2 at that alignment still needs a clearer view because the strip cannot rule out a hidden second digit. If it persists, moving the stack to a different column or depositing it allows a fresh check. Replace this partial reference when a verified single-unit crop for the same alignment is available.

The Armourer's Scrap tab reference also contains a `between` array of row, column and RGB values. All six reflection pixels matched across four different stack counts. The reader accepts this exact pattern only between independently recognized digits.

To extend coverage, visually verify the native crop, panel, icon and final digit first. Keep the crop private. Store only unprinted RGB artwork under `panel:item:variant:tail` in the NPZ. Use `tab` or `bag`, a distinct variant number and rows `0:28` ending at column 65 exclusive. Start beyond the font shadow and retain at least 12 columns. For a separate glint under the first digit, `panel:item:variant:x,y` stores its bounding box with three extra columns on the left. Check adjacent counts, clipped digits and changed artwork with `python -B -m unittest test_currency_tab.CurrencyTabTests` and replay the original privately. Reload only desktop ascan after verification.

A dim slot must match a verified empty pattern for its panel before the reader can save a zero. Repeated darkness alone cannot clear a balance. If a check persists with a clear view, use **Ctrl+Shift+F5** to audit the total. Some dedicated slots still need a native example of their empty artwork. Visually verify the slot, alignment and 60 × 60 interior in the original crop before adding its fingerprint to [currency_vacancies.json](currency_vacancies.json). A manual balance edit never trains the reader.

**Offline currency validation**

The existing desktop `automation.py sync` task checks [limited local crops](GOLD.md#native-ocr-diagnostics) every five minutes. Unchanged inputs skip the reader entirely. Changes to code or calibration trigger a full replay. Otherwise the job checks new or replaced crops and the small reviewed set. An archive outage does not prevent the local check, and a validation error does not invalidate a sync receipt. No game input, balance writes or crop uploads are involved. Setting `POM_CAPTURE_EVIDENCE=0` for the scheduled task also disables scheduled replay.

Run `python -B currency_validation.py` for the latest summary and retained disagreements, `--refresh` for a complete replay or `--check-reviewed` to test only manually reviewed examples. `python -B automation.py status` includes a short result. Under the league's private `live/currency-validation/` directory:

- `coverage.csv` separates synthetic recognition, visually verified regression cases by panel and unverified sightings. For dedicated slots, filter **Fixed empty reference** to **needed** and sort **Vacancy checks** high to low to find missing native examples. Recorded video can corroborate appearance and transfers. Compression or scaling changes the pixels required for an empty fingerprint. Never add a video hash or use a guild stash observation as a personal balance.
- The summary's `metrics` separate exact reads, unnecessary holds, correct holds, false acceptances and unsafe omissions on visually reviewed regression cases. Calibration cases are excluded. Median and 95th percentile timings cover individual offline slot decisions in the rotating sample, excluding image loading and diagnosis. The synthetic tests use the reader's own artwork and glyphs. Neither synthetic results nor agreement with older OCR establish gameplay accuracy.
- `triage` groups holds by likely cause. Dimming, unmatched artwork and obstruction can look similar. Check the retained crop before assigning a cause. These hints run offline and never change a balance.
- `report.json` records the reader version, prior decisions, replay outcomes and causes for held samples. **CHECK** flags discrepancies, lost reads, new holds on previously positive readings, bad inputs and failed tests. A protected zero is listed separately. Counts cover sampled crops. Several can represent a single event.
- `examples/` retains up to 32 distinct crops each for vacancy, icon, quantity and changed decisions. The 128 crops add at most 2 MiB beyond the rotating capture folder. Sampling is best effort. Inspect the embedded time and origin before review as filenames rotate.
- `reviewed/labels.json` maps each private reviewed PNG filename to its original file `sha256`, `role` (`calibration` or `regression`), `item` and exact `value`. Use null for the item and zero for an empty slot, or null for both when the reader must hold. Copy verified originals here separately, up to 256 crops of 16 KiB each. Only passing regression cases contribute to verified label coverage. Keep independent evaluation footage separate.
- For fixed Essence cells, `dedicated_layout.json` can identify reflections that merge with the leading numeral or resemble another digit. Each `count_art` entry uses `dedicated_tabs._stamp` on reviewed native RGB strips. The optional left strip spans `tile[:28, 4:left]` and the right strip spans `tile[:28, right:65]`. Keep both clear of digits and their shadows. Only exact artwork matches may be removed. The retry requires exact glyphs. Keep the source crops private as calibration cases and test other counts, clipped suffixes and changed artwork independently.

The desktop checkout uses [a local Git hook](hooks/pre-commit) to run the offline currency tests and local reviewed cases automatically when committing artwork, catalog, reader or test changes. It runs against the working tree. Git does not copy installed hooks to new clones. To enable it in another checkout, copy the script into the local hooks directory if that checkout has no existing pre-commit hook.

**Balance changes.** Three matching guarded views of the stash and inventory can confirm any number of sales, purchases or gifts, including a fully empty wallet. A change establishes the amount on hand. Its cause and timing may remain unknown. The reader checks clipped numbers on the image. A smaller quantity can share its leading digits with an earlier balance.

**Missing inventory coverage** or **Missing currency coverage** means the two panels lack a comparable scope. A missing count never supplies a zero. **Wallet changed · review** means a cached view disagrees with a newer wallet edit. Open **Audit balances** to review it. The portfolio excludes held, manual, overlapping and deferred quantities before reserving pending orders. See [partial checks](PARTIAL_WALLET.md) for how individual observations are evaluated separately.

At launch the alert opens at the top left of the usable area on the display immediately to the right of the primary screen. The wallet opens directly below with the same left edge. With no display to the right, both use the primary display. Placement runs once, so you can move the windows. A desktop layout change requires only the [affected display or scanner restart](#what-to-restart).

| Action | Result |
|---|---|
| Ctrl+Shift+F7 | Toggle the wallet panel. Last read tracks confirmation separately from Balances saved. |
| `python ascan.py --wealth` | Show the same total offline with a per-item breakdown and price sources. |
| `python ascan.py --trades` | Read the desktop trade comparisons offline, including canceled orders and refunds. |
| `python ascan.py` | Refresh the 13-category desktop poe.ninja reference snapshot, then print the joint estimate. |
| `python ascan.py --last` | Inspect the newest local reference file. A desktop snapshot includes its original wallet and gold. A NAS price-only snapshot prints the current local wallet report alongside the snapshot time. |

The wallet tries the most recent usable live scan first, then earlier live scans, then recorded replays. It uses just **one** scan or replay for the currencies that batch covers. Each remaining item uses its price from the latest eligible local reference snapshot in the same league. Each holding counts once. Exalted equivalents use the same Exalted per Divine rate for all holdings. Missing prices are excluded. Use `python ascan.py --wealth` for price sources. Thin markets, fees and depth can make liquidation values differ.

A validated price batch can enter history even if no loop is profitable or a later fee or gold check rejects trading. Missing books or failed pixel checks leave the prior valuation in place. A scan also needs saved rates and a successful wallet write to appear in history. A balance edit or reference refresh can add its own row. **Recorded** uses the entry's prices. **At latest prices** revalues those quantities at today's wallet rates. Click **Div** or **Ex** to switch units. Scroll for up to 23 recent entries. The CSV keeps the entire history in UTC. The panel shows local time. An asterisk marks a partial estimate.

Use **Audit balances** for changes. Direct JSON edits can change the displayed total without a quantity event, leaving session and period comparisons unavailable. Scan and refresh rows alone do not establish a new change to holdings. The latest saved inventory split is in the last applicable `BalanceRead`. An unchanged paired visit can have a newer bag split in `currency_checks`.

The teleprompter’s Gold Reserve and the terminal show gold separately. The league's `gold.json` is a manual fallback when no reading is available. Capped live trading requires an observed gold balance. Gold stays outside the Divine total.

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

The [scheduled archive](GOLD.md#scheduled-archive) collects references and daily history on the NAS. The desktop imports them and saved scan benchmarks. The NAS watch list is built at install from sample icons, wallet names and quoted extras. Desktop `--backfill` uses the current wallet and quoted extras for a one-off refresh. Both exclude the `Unquoted` list from daily requests. Each item saves separately. The manual fetch skips intact items for an hour or until the UTC date changes. Failed items and missing saved rows can be retried immediately.

The [item index](currency_extras.json) groups extra templates by price source. [Wallet categories](ascan_settings.py) include Currency, Abyss, Forgemarks, Ritual, Verisium, Breach, Idols, Essences, Runes, Delirium, Expedition, Fragments and SoulCores. Desktop sync requires the full category set. On December 20 the older five-category feed displaced Breach Splinter and Cat Idol quotes. Those historical snapshots remain intact. An outdated collector now triggers a warning and leaves the wallet reference alone. [Upgrade the collector from desktop PowerShell](GOLD.md#scheduled-archive).

A listed item can lack a quote. If an otherwise complete refresh loses a previously priced, held currency without a scan price, the desktop retains the previous snapshot for up to three 30-minute intervals. A newer full-category snapshot at least 90 minutes after the retained one can replace it with an explicitly partial valuation. Missing items are excluded from the total. No old price is copied into a newer observation. Click the unpriced count to open Wallet audit, or run `python ascan.py --wealth` for every excluded name. Reference prices never qualify a trade.

`--history` works offline and shows direct quotes per item. The Divine Orb row under Ex means Exalts per Divine. Dates are UTC calendar days, so the launch date covers only part of a day. A partial row was last fetched during that day. An asterisk marks zero or missing reported volume. Daily rates cannot reconstruct historical holdings, spreads or executable stock.

Desktop backfill imports watcher benchmark logs and, when the laptop share is connected, rebuilds rates from captured books. For the current league it checks the pairs present in each scan against the completed images and metadata. A subset can contribute historical rates if its books pass. This does not establish that the full live checklist was satisfied. For a given scan and item the captured book takes priority. A log-only entry uses the time the watcher wrote the rate. In `leagues/conquerors-of-wraeclast/history.sqlite3` use `daily` for website quotes and `benchmarks` for scan rates.

The original 2025 scan files have their own archive. These commands never fetch website prices or change the current league.

```powershell
python ascan.py --backfill --legacy-2025
python ascan.py --history "Exalted Orb" --legacy-2025
```

## Which prices drive a trade?

**Div/1M gold** ranks quoted trading profit per million gold spent, including preparation. The desk leads with efficiency and shows up to two alternatives, favoring the largest quote and simpler execution. Select a larger quote to see its extra return per million extra gold against a cheaper row, when comparable. This is a comparison of alternatives. They can share the same depth and cannot be added together. There is no minimum profit or efficiency setting. Compare with [the Divine cost of generating gold](GOLD.md#comparing-vendor-methods) at the same benchmark.

[Portfolio sizing](portfolio.py) uses the last saved wallet and the full confirmed gold balance from this session. The desk can use any owned currency with suitable scanned books, a direct Divine mark and a known posting fee. It excludes unconfirmed bag estimates and reserves the peak external inputs of each saved **Pending** attempt. It cannot see unlogged listings. Check your spendable holdings and gold before trading. No borrowing, expected drops or gold refunds enter the budget.

**Funding** covers the gap after using the starting balance. The planner tries direct sales, one intermediate currency, partial sales, pooling smaller lots and combinations of holdings. It tries each source first and compares orders by conversion cost, fees and step count. This explores useful combinations without trying every split. A prep order consumes depth before the trade. If it already performed part of the closing leg the model can reduce or omit the repeated order. The preview and **Summary** include the proposed funding steps.

**Quoted profit** assumes all modeled postings fill and are collected. The signed change in the whole wallet at the scan's prices is the wallet mark. The [supported posting model](EXECUTION_OPTIONS.md) charges for consumed assets, debits preparation losses and keeps the direct-sale comparison separate. It gives no liquid credit for retained non-anchor materials. **Summary** separates the trading quote from the remaining change in wallet composition. The component figures overlap. Adding them again overstates the result. **Inventory** shows an excluded model where available. A hypothetical sale has separate proceeds, extra fees and possible unsold units. It cannot fund this route. Trade history records actual quantities and their mark separately.

**Historical comparison.** Older inputs with no execution model or model 1 keep their original sweep forecasts. A sweep across prices can exceed the stock available at one posted ratio. The legacy desk can flag a shortfall even when that historical signal was positive. New portfolio results use model 2 and the attached version 1 assessment. An incompatible or misaligned assessment cannot supply instructions or a new trade prediction.

Actual order costs can differ from the model. In scan 5, collecting a completed order with unused input credited some gold. No credit was observed for the unfilled cancellation. Budget every posting at its gross fee, including replacements. Count only observed credits and collected returns.

The live watcher uses a single scan ID from the active ascan session. Divine Orb is worth 1. For each direct Divine pair it weights the reciprocal of each competing ratio by offered Divine stock across rows 1 through 5. Starter pairs cover Divine, Chaos and Exalted. The wallet's website prices, historical replays and archive never supply missing prices to the live trading model.

The watcher validates both sides of every configured pair, depth, capture metadata, pixels and direct Divine benchmarks. The following bounds apply to [route discovery](arbitrage_opportunity.py) and sizing.

- At every desk search size the finder checks all simple three- and four-leg cycles in both directions from each start when best quotes imply a gain. Above six currencies a bounded search can find additional longer cycles. Longer-cycle coverage is partial. Funding can add steps.
- The desk tests distinct whole first fills within visible depth and budget bounds. It rounds at each level, uses up to five explicit levels per side and carries the available proceeds forward. It does not enumerate every possible intermediate order size.
- Legacy simulations keep the old five-currency enumeration boundary, whole sizes through 100 units, percentage sampling beyond that, 75% Divine funding allowance, principal recovery and any saved preset limits. These settings do not govern new desk requests.

A new scan or desktop ascan session supersedes previous quotes. **Oldest quote** shows the age of the earliest capture in the scan. At 120 seconds the desk flags the age and leaves the result available. Check every leg, available stock and actual posting fee in game before trading, especially after preparation. The [fee table](currency_gold_lookup.json) has only partial in-game verification.

## Trade history

For hands-off logging, run [both desktop trackers](#desktop-sessions) and stay in the same hideout. Leave auto-save on. Keep **Log Trade** untouched and the focused quote visible. Place and collect every order yourself. Discovery candidates cannot open a trade record. Finish reconciliation before requesting another scan.

| When | What the matcher uses |
| --- | --- |
| Before scanning | Get **Checked** or **Saved** with both panels visible. The paired baseline must be within 15 minutes before the alert timestamp for an exact match. Refresh it just before capture. |
| Start of trade | The first nonzero observed gold change must be the predicted first fee, directly visible within five minutes of the alert. The previous observation must be at or after the alert. The clock starts at the validated alert time, independent of quote age or time spent waiting for balances. |
| Waiting for fills | A qualifying start removes the five-minute deadline for completion. Keep the same scan and avoid unrelated transactions, balance edits and early stash checks. |
| After collection | Open the currency tab and bag together. The first changed **Inventory** entry after the matching **Scan** is the one examined. Another scan or edit before it blocks the link. A bag-only estimate, price refresh or unchanged check cannot trigger reconciliation. |

[Trade matching](trade_log.py) requires the pre-change quantities to agree with the scan, tracked currencies on both panels and no changes outside the forecast. Automatic creation needs a qualifying first fee and consistent gold evidence in one hideout and recorder segment. Exact quantities, ordered gold debits and a fresh baseline yield **Matched**. Clean but differing evidence can yield **Review**. Missing evidence can leave no automatic entry. A canceled order with unchanged holdings can still cost gold. Record its details manually.

A focus return can be bridged when the balance is unchanged, the gap is at most five minutes, and the log explicitly shows no travel. This requires either an exact match or fresh evidence of all predicted charges plus a credit. The latter goes to **Review**. A fee missed during the interruption prevents automatic matching.

**Skip trade** opts out before trading. **Log Trade** pins a forecast for manual entry or a pending attempt. A pin can retain ambiguous evidence for review. A follow-up later than five minutes still needs a qualifying start. **Close quote** closes the summary and keeps the record, including a pending attempt. On restart the latest scan's saved record can reopen and a pending attempt can be checked again. Use **My steps** for a marked quote that was never logged.

After a match, **Trade logged automatically** replaces the forecast with the saved result. **View trade** or **Review trade** opens the record. To establish individual fills, use **Enter actual orders**, check the amounts, then choose **Confirm actual orders**.

| Trade history status | Meaning |
|---|---|
| Pending | The alert is saved. No usable follow-up wallet change has been linked yet. |
| Matched | The observed currency changes and ordered gold debits match the forecast. Individual order fills remain unknown. |
| Review | Check the wallet differences and gold events. A stale baseline or an interruption can make attribution uncertain. |
| Confirmed | You accepted the observed totals without specifying individual orders. |
| Verified | Order details were entered from evidence, including actual charges and refunds. |

Open **Trade history** on the overlay even after the alert is gone. **Confirm observed totals** is available for a **Review** row with clean gold readings. Use it only if every displayed change belongs to the attempt. For individual fills, **Enter actual orders** starts with editable planned amounts. Use **+** to add a retry and **−** to drop an unplaced order. Fill in offer, ask, spent, got, fee and refund separately. Choose **Partial** for a short fill. For an unfilled cancellation use **Cancelled**, zero spent and zero received, and retain the fee. Only enter a refund if it was observed. A later edit preserves the prior verified order details.

The league's `live/executed_trades.csv` keeps one attempt per scanner session, scan and alert time, including retries. The original nine columns remain forecast fields. The original orders, rates, observed changes, confirmed fills and variances live on that same row. **Scan value** marks net changes at the original rates and excludes gold. A positive estimate can coexist with a shortfall in starting currency. Trade logging leaves the wallet and the market scan untouched. No new screen capture or background service is needed.

### Scan 9 timing check

The private December 19 recording (`K:\obs-landing\004-getting-the-tracking-going\2026-12-19 02-02-19.mp4`) shows 19 Chaos received for one Divine at 18:48. At 19:22 the second order shows **Order Completed** with 45 Vaal and one Chaos returned against 47 requested for 19 Chaos. Gold rose by 320 at collection. The order for one Divine at 44 Vaal was still listed at 25:26.5 and completed by 25:27, about six minutes after posting. The completion label alone cannot establish quantities.

The wallet changed at 02:30:00 Central after collection. An independent check of the alert, gold and wallet data returned **Review** at 02:30:01. It observed one extra Chaos, one extra Vaal, no Divine change and 11,040 gold spent net. This attempt had already been pinned. The evidence was attached to that row.

**Scan 10, Dec 19** subsequently demonstrated unattended creation. With six capped Alchemy books, the first fee appeared about 29 seconds after the alert. The paired balance arrived about 14 minutes 53 seconds after the alert. The saved **Matched** result agreed with the predicted currency changes and all three gold charges. This verifies the extended wait and net comparison for that attempt. It does not verify individual fills.

## Optional in-game scan

The laptop (BagginsCache) owns `D:\mercantile_processing`. The corresponding desktop mapping defaults to `P:\`. For an alternate verified mapping set `$env:POM_PROCESSING_ROOT` to the absolute share root, excluding `leagues`, before starting desktop processes.

### Active checklist and available presets

**Arbitrage Alert** starts with **Intelligent** unless you saved another startup choice. The desktop requests the [adaptive policy](MARKETS.md#adaptive-selection) and rejects a classic response. The first current Market Intelligence recommendation stages once if you have left the desk untouched. The header identifies the actual search, market count, grouped time estimate and readiness. Review the materials and **Why this search**. **Ctrl+Shift+F8** is the only way to start the displayed plan. Pressing it before a plan is ready never queues a later scan.

**No search staged** means there is no runnable request. Slow research can still arrive. Missing, stale or invalid research never selects a fixed basket. **Retry research** requests another comparison. **Edit search** works offline with manual markets, saved searches, fixed presets and local history. **Load scan** recalls the last locally confirmed discovery when available. Choosing a control or editing ends automatic startup selection. Late results then remain suggestions. The desk labels missing hours and can use a current partial report validated by the provider.

**Themes** builds a full themed discovery using installed selectors, fees, pins and exclusions. The available count shows supported additions in that theme. **Fixed baskets** lists the older named baskets. **Intelligent** returns to the main discovery view. Choosing a tab never starts a scan.

**Recent** reopens the full local discovery request, including missed markets. The history column distinguishes verified coverage, partial results, early stops and plans without confirmed coverage. Focused rechecks and sales stay out of this list. **Favorites** uses the searches saved in **Edit search**, including pins and exclusions. Selecting a row only stages a draft. Neither option reuses quotes.

**Opportunities** groups the same directed loop across starting currencies and sizes. **Last recheck** sorts by historical Divine profit per million gold at the last linked check, including preparation. **Discovery** includes unchecked routes. It uses the most efficient size in the latest discovery that listed each route. The Div and gold columns use the selected stage. Select **Sort** to compare absolute Div, recency or appearances. Filter by currency or scan number. An older scan number finds its route. Open **History** for that particular size and date.

**Found** counts distinct positive shortlist appearances out of discoveries with verified route and Divine markets. This cannot establish that every possible size was evaluated. **Held** counts positive linked rechecks among checks with known results. A missing link leaves the outcome unknown. “Gone” means the selection no longer had a positive quote. Open a row for each stage’s Div, gold and return per million. Change compares rates before rounding. Funding and direct-sale dependencies are preserved for each quote. Partial scans contribute only independently supported choices.

**Winners** includes verified, player-reported and reconstructed gains. **Pooled** divides the sum of gains with known costs by their combined net gold spent, then scales to one million. Missing costs and missing amounts contribute to neither side. An unpriced win stays in the win count. **Last win** shows the most recent example. **Verified** requires reconciled, reviewed ledger evidence. Reported amounts are estimates. Other gains value signed currency changes at the original alert rates, with refunds deducted from gold spent. **Completed** lists finished trades with unknown gains and labels quoted figures separately. A dash means unavailable. Use **Trade history** for orders and settlement.

The optional private desktop file `live/discovery-outcomes.json` under the league profile adds reviewed history for search only. It never writes to the ledger, changes financial reporting or feeds the recommendation policy. Version 1 uses the league and its start time, then one statement per scanner session, scan and alert UTC. Each row identifies its source, directed route, and basis (Reported, Reconstructed or Completed). The recorded focused plan supplies search markets. A verified ledger row takes precedence over the same statement. Corrections replace the statement for that attempt. Conflicting statements are withheld. Without this file the verified ledger remains available. No recording or network access is needed to open these views.

Check boxes to select routes across tabs and pages. The displayed example supplies the markets, including funding, comparisons and Divine valuations. The same directed loop shares one selection. **Covered** means the draft already includes that route’s markets. **Review** lists required markets and shared pairs. Optional crosses between selected routes start unchecked and show the estimated extra time. **Stage** validates current availability, pins and exclusions, and prepares one editable discovery. Only markets carry over. **Back** from the library leaves the original plan intact and clears the selection. Use a fresh focused check before manual execution.

You can select a search while research is delayed or the laptop share is unavailable. If the share is slow, check the desktop connection to the laptop. If OCR is offline, check the laptop watchdog. Once the header shows **Start discovery**, use the normal shortcut. Trade history remains available for review. A pending trade still requires review or **Close quote**.

**Use search** stages a suggestion. **Edit** opens a copy. **Repeat last** stages the latest compatible discovery with the current filters. Check the resulting count if you changed pins. **View Broad** opens a cross-theme comparison when supplied. Use **Alternatives / revisit** to review all choices.

**Alternatives** lists the leading search first. **Open catalog** means any eligible material can compete. **Shorter** omits secondary comparisons and lists them in the details. **Broad** combines the leading alternatives and any exploration. **Explore** tests a new or growing comparison. **Follow-up** extends a recent candidate and **Revisit** rechecks an earlier route. These options appear only when supplied. They are discovery drafts. Use the candidate table for focused verification. Other themes, repeats and compatible saved searches remain available. **Add to last** starts with the previous discovery. Choose **Materials** for whole additions or **Markets** for individual comparisons. Click multiple rows to combine them. Review the added, removed and retained markets, budget warnings and data timestamps on the right. The combined estimate counts shared Divine valuation markets once. Inside **Edit search**, **Suggestions** uses the current editor copy as its starting point. **Load draft** replaces only that copy.

After discovery, the candidates stay in front for focused verification. **Next** opens the next discovery choices. **Back** leaves the selected route intact. New recommendations never switch the selected plan or start a scan. If the research hour, scan, resources or editor change during review, refresh the choices before using one. The manual editor and local searches remain available during research outages.

**Startup → Save startup** remembers a choice per league in `live/discovery-startup.json`. It takes effect at the next desk launch.

- **Intelligent** follows the provider's first ranked search. **Broad** follows its cross-theme search, whose size and contents can change. If Broad is missing, choose another proposal or edit manually.
- **Saved / …** uses a named preset from **Edit search → Save / rename**. Select it again after renaming it. A missing or unsupported saved search leaves the desk unstaged.
- **Last discovery** uses a completed discovery, skipping focused checks, conversions and failed scans. The desk stores its markets and editor filters in `live/last-discovery.json`. Older plans can restore recorded markets and pins only.
- **Legacy Alchemy + Vaal** is the former fixed ten-market Broad basket, including Alchemy/Vaal. It is available explicitly at startup and in the editor. A startup choice named Broad now uses dynamic coverage. Saved copies retain their own markets.

**Edit search** opens a local editor. Choose a built-in search, Shared, Saved or History. Earlier scans reopen as editable discovery drafts. A history entry marked *observed* contains only surviving CSV books. It may be incomplete. Reopening a search never restores old orders, eligibility, prices or limits. Historical replay still uses its own original inputs.

- Search full currency names, including balances of zero. Double-click two names or use **Set A** and **Set B**, then **Add**. Select a row to **Remove** or toggle **Pin pair**. To replace a currency across the search, set A to the old name and B to its replacement. **Swap A ↔ B** exchanges both names throughout, including pins.
- **Pin A** keeps the currency's selected markets, or adds its Divine and Exalted markets when new. **Exclude A** and **Exclude pair** remove matching pins and filter ideas for this draft. Excluding a required Divine mark removes dependent crosses. **Restore** clears the filters. Save the draft to keep pins and exclusions across launches.
- One market covers both directions. **Mark** identifies a required direct Divine book. Removing its dependent crosses releases it. The desktop groups selectors, prioritizes pinned crosses after the marks and estimates the time for the complete order. The duration is an estimate only. A search can run as long as needed. Save themed groups such as core plus Omens or core plus Perfect currencies, then use a separate focused scan to recheck a candidate before posting. Missing selector artwork or posting fees block use. An unsupported draft can still be saved.
- **Save / rename** updates a named local preset in `live/market-searches.json`. **Clone** and give it another name to preserve both. The original shared checklist and prior captures are untouched. The desktop recalculates coverage, ordering and time.
- **Use search** stages discovery. Check the header for the selected search, number of markets, estimated time and readiness, then trigger it yourself. All new desk searches use eligible holdings and the current session's confirmed gold for sizing. An estimate, suggestion, saved search or selection never starts a scan.

**Rotate** in the search list keeps the six Vaal comparison books together and tries one more currency against Divine and Exalted. Local rotations and manual editing work when research is offline. A prior request alone establishes neither coverage nor earnings.

**Add theme** appears in the editor when the [Market Intelligence](MARKETS.md) provider is available. Choose a theme and review how each added material changes the time estimate. Select the last material to include, optionally select individual crosses, then choose **Edit copy**. Repeat to combine themes. Check the research cutoff, resource timestamps and coverage notes. The desktop reloads local selectors and fees, preserves pins and exclusions, and recalculates the final order and duration. An omitted currency may still be researched. An amber name in the editor explains missing coverage when selected.

### Reviewing and checking orders

1. **Choose a candidate.** The table shows each route's starting funds, number of posts, quoted trading Div, total gold and Div per million gold. **Summary** lists the orders behind the estimate. Partial discovery can supply independent candidates. Review missing books separately. After a failed recheck, **Selection lost** previews the first replacement without staging it. Select a row or **Stage first alternative**. Even a smaller plan on the same route requires another check. Confirm the market count and press Ctrl+Shift+F8 yourself. This requests fresh funding, trading, direct-sale and valuation books. If no candidate qualifies, return to **Discovery** or edit the search.
2. **Read the recheck from the top.** Only a complete, current focused recommendation supplies manual instructions. The top rows compare the selected trading quote and the recheck. Each uses its own saved Ex rate when available. **Changes** lists amounts and fees. **Net if filled** describes the currency movements if every post settles. The oldest book sets quote age. The local `.desk.json` provides individual capture times. A dash means unavailable. Old and undated quotes retain the original amounts and fees for reference. They stop supplying live checks. The age of a quote never closes a plan or establishes the outcome of an order.
3. **Check risks.** The engine reports reliance on the best price and sensitivity to rounding. **Risks** shows the engine's whole-route scenarios for the leading candidate's rounding and a focused winner's lost prices when available. Scenarios stand alone. No qualifying result in a scenario means the engine found no supported plan under that change. **Split** compares individual postings, extra work and gross fees. A later price can vanish during collection. After a lost selection, the split and inventory examples refer to the original route. Neither can be staged or logged. **Compare** can show other modeled sizes. Its **Stage recheck** checks the original route independently and does not submit modeled quantities. **Discovery** returns to search. **Skip trade** records a skip on older alerts. Tracked plans have their own explicit decisions. **Log Trade** saves an attempt, never proof of a fill.
4. While the focused quote is visible, the combined session can compare the exchange editor against a unique directed step. Leave the populated fields in view. Matching readings must span at least 0.4 seconds and the latest must be within 0.85 seconds. A disagreement shows entered and planned amounts and fees before posting if the reader has time to verify them. A field match cannot confirm market support or a fill. Gaps, ambiguous steps, unsupported fields and stale readings require a manual check. Select a step and **Check by hand** to enter the quantities and gold fee, optionally with the displayed rate in requested units per unit given. Nothing blocks or submits an order.
5. **Order activity** reads the [shadow observations](EXECUTION_EVIDENCE.md) from the combined session. The main view follows postings, partial fills, collections and corroborated wallet changes for the same attempt and recorder. Readings can lag the exchange. Check the game before reposting. Partial quantities overlap with later collections. **Trade history** remains the official record. Wallet changes can include edits and fees and cannot establish how another quote would have performed.
6. Wait or cancel manually. After collection, show the currency tab and inventory together and verify gold. **Compare exits → Stage sale check** prepares a new manual quote. Return to the journal after scanning. Scenarios require observed returns, available units, later book and gold evidence and a current journal. They compare independent choices against keeping the units. New gold is incremental. Total gold includes fees already paid less observed credits. A resting limit lacks visible coverage. All order entry, collection and relisting remain manual.

### Marking steps while trading

Press **Done** beside the step you finished, even if you changed the amounts, used a different exchange or had to relist. The desk highlights the first unmarked step. **Undo** reverses a mark. The quoted plan stays intact. **Saving** means a local write is pending. On failure the desk shows the last saved progress and an explanation.

Use **Order activity → My steps** to reopen a marked plan from this desktop's local scan archive, even without a matching post. **Older plan** and **Newer plan** switch between recorded plans. This view cannot launch a scan. Use **Plans → New prices** for an independent recheck of an eligible open plan. For a logged attempt, **Trade history → Enter actual orders** starts with a draft. Check every amount, fee, return and relist before confirming.

**Route corroborated** means the tracker found independent wallet evidence supporting a route outcome. Individual fills and settlement can still be uncertain. **Historical comparison only** leaves attribution unresolved. A manual mark never changes funding, orders, ledger entries or earnings.

Each click appends a private event under `live/step-marks/<plan_id>/` with a UTC user timestamp, attempt, quoted plan, leg, planned pair and one-based step. Fold in filename order. Undo points to the mark it reverses. A new mark links to the previous still-active mark when present. The interval includes waits and relists. It measures time between user actions. Fill times remain separate.

### Keeping an ordinary focused plan

When the [order journal](EXECUTION_EVIDENCE.md) publishes the focused result, choose **Keep plan** or open **Plans** and choose the quote there. An offered quote is separate from a selected one. The fresh order grid keeps its editor checks. **Plans** shows the original amounts, fees, quoted net and last observed progress independently of the latest scan. Use **Next** to cycle through other open plans and outstanding orders. **Desk** returns to the latest scanner view. Leaving the exchange, scanning again, closing the window and restarting the combined session do not end a selection.

**New prices** stages an independent focused check of the open plan, even after other scans or a desktop restart. Press Ctrl+Shift+F8 yourself to scan. The desk verifies the original plan against the order journal at launch. Every book, balance and fee is checked again for the new quote. A new quote has its own identity.

**Resume plan** explicitly reaffirms interest in an open selection after a gap. Restoring the display emits no choice. **Pass** or **Abandon** closes the remaining route. A fresh focused result is required to start a new attempt. Posted orders remain under observation through pickup. All game actions remain manual.

The desk writes one immutable choice under the original focused result's `live/plans/<session>-<scan>.intent/` directory. The session tracker owns journal updates, proof and completion. A pending choice waits for acknowledgment. Missing or conflicting evidence leaves progress uncertain. Use **Orders** for physical order details and **Trade history** for official results. Without the tracker route interface, older quotes remain readable and durable selection controls are unavailable. No recording, extra process or split execution is required.

**Sell holdings** lists saved holdings with exchange selectors and fee data. **Show gaps** lists missing coverage. **Include in discovery** adds one holding against Divine, Exalted and Chaos to the selected markets. A wallet price alone cannot fund an order. Select **Div**, **Ex** or **Chaos** instead to stage a standalone consolidation quote. Press Ctrl+Shift+F8 to capture it. Review mutually exclusive sales for one holding, including proceeds, units left, gold cost and portfolio mark change. Choose one manually and refresh the wallet after collection. Consolidation produces no arbitrage alert or trading income. **Discovery** returns to the basket.

**Check the saved configuration and laptop** with `python .\ascan.py --check`. This read-only preflight prints the resolved share, saved pairs, cycles and the live sizing policy. It checks league metadata and dates, wallet, directories, checklist, counter and the staged `ocr_watchdog.py`, `scan_protocol.py` and `exchange_digits.py` against the desktop copies. It also requires a current laptop heartbeat and a clear queue. A failure exits nonzero. Live startup checks files and configuration but allows OCR to be offline for passive play. Ctrl+Shift+F8 checks readiness again before changing the counter or sending game input. Neither check tests the game controls, template contents or GPU inference.

**Deployment checked Dec 20, 2026.** The saved `P:\leagues\conquerors-of-wraeclast\trade_config.json` matched `alchemy-capped` for pairs and limits. The laptop startup banner therefore says six pairs. The current v9 service follows the ordered list in each new request, even if the list has a different length. The planner requests one cycle per trigger and removes legacy ceilings from that request. The saved checklist stays intact. The repository's [starter file](leagues/conquerors-of-wraeclast/trade_config.json) seeds a new deployment.

| Available preset | Pairs per cycle | Legacy simulation limits |
| --- | --- | --- |
| [starter](leagues/conquerors-of-wraeclast/trade_config.json) | 3 · Divine/Exalted, Divine/Chaos, Chaos/Exalted | No preset caps |
| [alchemy](leagues/conquerors-of-wraeclast/trade_config.alchemy.json) | 6 · starter plus Divine/Alchemy, Chaos/Alchemy, Exalted/Alchemy | No preset caps |
| [alchemy-capped](leagues/conquerors-of-wraeclast/trade_config.alchemy-capped.json) | 6 · same Alchemy pairs | 50,000 gold and 1 wallet Divine |
| [vaal](leagues/conquerors-of-wraeclast/trade_config.vaal.json) | 9 · Alchemy pairs plus Divine/Vaal, Chaos/Vaal, Exalted/Vaal | 50,000 gold and 1 wallet Divine |

**Historical experiments.** Scans 8 and 9 captured all nine Vaal-preset books. The checklist backup from 08:32 UTC on Dec 19 contains that configuration. Scans 10–12 returned to the six Alchemy books. Six books alone cannot distinguish the two Alchemy presets. Inspect `trade_limits` in the saved checklist.

**Live gold.** The [recorder](trade_gold.py) must be active since scan start, with a heartbeat within four seconds and a valid confirmation from this session. A prior session and manual `gold.json` cannot fund a trade. The desk leaves the age decision to you. Review Gold Reserve after spending, zoning or a recording interruption. A repeated confirmation advances its clock even if the amount is unchanged.

If the desk shows **Books saved**, show inventory with PoE focused until Gold Reserve updates. Keep the same desktop and OCR sessions. The watcher revalidates the complete original scan and retries sizing up to twice when gold becomes available or balances change during sizing. It keeps the original quote times and skips repeat rate and wallet writes. Changed fees, scanner or service identity, an unstable balance after the retries, or a failed validation require a new manual scan. Older quotes remain advisory. Check the displayed gold used for sizing against the current reserve.

For automatic matching, the alert points back to the exact original wallet row. A retry starts the posting clock only when the opportunity is published. The sizing wallet must agree with that row. Intervening edits, inventory changes, another scan or a recorded gold transaction before the alert prevent automatic attribution. Use Trade history for manual review in those cases.

**To change the shared checklist and legacy limits**, use `python .\ascan.py --preset NAME` on the desktop with a name from the table. Wait for `pending` to empty and the desktop's `last_processed_id` to catch up with the shared `last_scan_id`. A change backs up the prior checklist to `live/checklist-*.json` on the desktop, replaces pairs and limits, and retains timing and cycle count. The running desk keeps your selection when the shared configuration changes. A request built against a different checklist fails validation. Verify with `--check`. To use those markets, open **Edit search → Shared checklist** and stage the copy explicitly. No capture starts until Ctrl+Shift+F8.

### Upgrade the existing laptop folder to v9

Earlier watchdogs can close a healthy scan after three minutes. Upgrade both files together before using the new desktop scanner. Finish any active capture and trade follow-up. Stop the old watchdog on the laptop with Ctrl+C and leave it stopped during the copy. From the **desktop** repository use the following for the existing Conquerors share. The digit reader is unchanged in this upgrade. Preserve the config, counter, data and pending files.

```powershell
$share = 'P:\leagues\conquerors-of-wraeclast'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
foreach ($name in 'scan_protocol.py','ocr_watchdog.py') {
    $dest = Join-Path $share $name
    if (Test-Path -LiteralPath $dest) {
        Copy-Item -LiteralPath $dest -Destination "$dest.$stamp.bak" -ErrorAction Stop
    }
    Copy-Item -LiteralPath (Join-Path $PWD $name) -Destination $dest -ErrorAction Stop
}
```

Start the laptop command below and run `python .\ascan.py --check` on the desktop. Let any recovery finish. Reload only [desktop ascan](#what-to-restart) if already running, or use the normal combined launcher next session. No recorder, teleprompter, archive or NAS upgrade is needed.

### Run a scan

1. **Desktop, first setup only.** Use `python .\ascan.py --prepare` to create missing league directories and stage missing files. It preserves an existing checklist and counters and refuses to overwrite differing scripts or templates. For an existing installation use `--check`.
2. **Laptop, if OCR is stopped.** In PowerShell use the known working interpreter directly. No activation is needed.

   ```powershell
   Set-Location D:\mercantile_processing\leagues\conquerors-of-wraeclast
   & 'D:\dev\pathOfMercantile\venv\Scripts\python.exe' .\ocr_watchdog.py --digits-first
   ```

   Wait for the v9 banner, expected pair count and **SERVICE RUNNING**. Leave it open. With `--digits-first` the watcher loads DocStrange only on fallback. Omitting the flag selects DocStrange for every frame.
3. **Desktop.** Use the [combined launcher](#desktop-sessions) once. If ascan is already running, reuse it. Standalone `python .\ascan.py --live` starts only ascan and its watcher. With the game or ascan focused, Ctrl+Shift+F5 audits balances, Ctrl+Shift+F6 opens the shared file in Notepad, and Ctrl+Shift+F7 toggles wallet visibility. Hiding the wallet leaves reading enabled.
4. **In game.** Refresh balances for [trade matching](#trade-history). Stand near Ange in the hideout with her name visible and all panels closed. Press Ctrl+Shift+F8 once and release. There is no confirmation dialog. If triggered from ascan, focus the game within 15 seconds. On the calibrated 2560 × 1440 primary display, capture uses the mouse and keyboard. It presses I if needed to recenter the exchange and checks the result. Leave the controls alone until capture ends unless using a displayed [preview shortcut](#preview-and-shortlist). Each pair needs one image with both sides. If navigation fails, close any panels before retrying.

   The scanner checks **All** whenever it opens **I Have** or **I Want**, before looking for a currency or typing its name. If **Owned** or another category is active, it clicks **All** once, moves off the tab and verifies the highlight on a fresh frame. This keeps currencies with zero balances searchable. If the initial picker or tab state cannot be verified, capture pauses. Clear the picker before resuming. The search box is needed for typing, but a visible result can be selected without it. Discovery, focused refresh and saved checklists use the same check. Each manual trigger loads the desktop navigator from disk.

   **Brief focus changes.** A switch during a delay can clear on the next fresh screen check. If PoE remains visible on the calibrated primary display, the next ordinary currency selector click can restore focus. The scanner checks the game process, window geometry, control and exact click location. Leave the mouse and keyboard free. Typing, Alt, I, Escape and market captures still require foreground PoE. A focus change mid-word or during capture can interrupt that market.

   **Book verification.** The desktop checks the centered exchange, both selected names, Available and Competing headers, Ratio and Stock columns and continuous visible depth in the same frame it saves. It locates the book between the two selectors even when the Market Ratio line moves it down. A missing, ambiguous or partial tooltip triggers another read at that market only. On a second miss it can re-arm Alt if the same pair is still visible. At most three frames are checked. A normal market takes one frame after the existing hover and Alt waits. No recording is needed.

   A sparse book can pass with one visible level per side. Two matching reads of a complete panel with an empty side are archived under `failed` with `no_depth` metadata. When the first card shows only Competing Trades, two consecutive views with the correct pair, headings and a paired row also go to history only. Coverage shows **Competing orders only**. Neither case supplies a tradable price. Independent discovery markets can still count. A focused check still needs every required book. A missing tooltip never counts as empty. The desktop never replaces a published lot or combines an old quote with a later scan.

   **Book unverified** or **Paused** means the scanner could not safely continue. There is no countdown while the scanner is running. Close the panels yourself, return to Ange, focus PoE and press Ctrl+Shift+F8 once to resume. The original scanner checks the session, plan, service and saved prefix before capturing the remaining books. Focus alone never resumes input. Choose **Cancel scan** on the paused panel to end the attempt and keep the saved captures as history. If all frames were saved, verification continues even if the exchange could not be closed.

   During discovery, an earlier empty or rejected book can count toward the saved prefix. It remains excluded from the results. A focused recheck still needs every book. Duplicate files, mismatched identities or a changed OCR service prevent resuming.

5. **Read discovery.** Capture exit, laptop `ocr_complete.json` and desktop `live/last_processed.json` are separate milestones. The desk shows capture, verification and sizing progress. The first candidate is selected. Choose a row to stage a focused refresh. **Waiting for scan result** holds that choice through a temporary read failure. The same result restores the selection unless you chose another search. **Order details** or **Quote details** previews the estimate. Only a successful refresh enables trade logging. Selecting a finished result does not trigger capture.

   **Partial discovery** shows independently verified markets over requested markets. Open **Review gaps** to see which books failed and which verified crosses lack a Divine price. A partial result can offer candidates for review. If none qualify, the gaps open first. See [repairing a discovery](#repairing-a-discovery).

6. **Refresh the selected route manually.** Refocus the game, check gold and repeat step 4. The focused list covers the route, funding, direct Divine marks and any scanned direct-sale alternatives needed to value residuals. The watcher explicitly retests the chosen direction and prep sequence with fresh depth, including long routes and pooled sales. It does this even if discovery would miss that route on the smaller basket. It captures the last order's market last. Approximate timings use earlier desktop measurements, about 99 seconds for ten books and 45 seconds for a typical three. OCR fallback can take longer. The watcher rechecks the entire route from this scan alone, including stock, fees, wallet, gold and freshness. The focused quote shows the new terms, fees, quote and visible risks. The size may change. A different start, direction or funding sequence needs its own refresh. If the route disappears the window offers any alternatives or prepares discovery. Recheck every leg in game before placing any orders yourself.
7. **Continue playing.** Leave the trackers up for passive reads and trade follow-up. Normal game exit closes the desktop tools. To stop only ascan, press Ctrl+Shift+F9 twice within three seconds after capture. Holding the keys counts once. The quit shortcut is disabled during capture. To stop OCR separately, wait for processing to finish and use Ctrl+C in its laptop terminal.

Desktop `live/plans/` keeps the request by scanner session and scan ID. The desk saves a complete valuation's oldest quote time in `.prices.json`, sizing inputs in `.input.json`, progress in `.progress.json` and completed results in `.result.json`. A refresh pins the selected option. **Skip trade** saves an explicit `.decision.json` separately. Inactivity implies nothing. Only confirmed opportunities enter `opportunity_log.csv`. The shared alert belongs to the current scan.

### Preview and shortlist

During discovery the desk can show up to three estimates from the usable books so far. Rows can move or disappear as books arrive. The two ages are measured from the oldest required capture and the exit capture. Leave discovery running for the full search. The optional preview worker can stop or be absent without blocking capture or final analysis.

**Cancel scan.** Press the **Pause** key with PoE focused or choose **Cancel scan** on the desk. This also works while waiting for an early recheck. The request belongs to this manual launch only and stops input at a safe boundary. Keep any panels as they are until capture stops. Saved books remain in history. This never cancels a posted order. Once capture has ended, verification of saved books can still finish.

**Last preview** shows dated estimates during a temporary gap in gold, wallet or market evidence. Discovery continues. While **Rechecks unavailable** is shown, F1–F3 stay disabled for early selection. Changed financial inputs or conflicting books can clear the rows.

**Optional early recheck.** Keep PoE focused. When the preview shows its shortcut hints, tap **F1** for A, **F2** for B or **F3** for C. These plain keys temporarily take precedence over game shortcuts for the rows shown. The first accepted press requests a single fresh focused scan. It pins that displayed revision and its terms even if a later preview changes the row. Look for **Focused check queued**. If the last market already closed the request window, choose from the finished results instead.

Leave the mouse alone. The scanner finishes its current market before switching. A confirmed exchange closes once. The current OCR queue and verification finish before the next scan starts. A temporary desk read error cannot release the queued check. The watcher must record completion and the scanner verifies the original receipt. **No focused result** means the earlier search stopped before a separate verification result was available. No full discovery sizing runs on the stopped plan. The focused scan gets its own ID and must independently capture every dependency. The preview never authorizes an order. If **Input paused** appears, close the exchange, return to Ange with PoE focused and press **Ctrl+Shift+F8** to resume, or cancel. If a service stops or the scan ends without a check, restore readiness and start a new scan manually. Restarting the app cannot replay the shortcut.

Under desktop `live/plans/`, the discovery's `.choice.json` holds either a pinned estimate or a closed marker. The `.choice.jsonl` file records transitions and the linked focused outcome. Check `.coverage.json` for the stop position, verified books, exclusions and unvisited markets. Search history can reopen the original request. An early stop carries no negative finding for the skipped markets.

**Shortlist** keeps the original discovery rows in order through focused checks in the same desk session. A failed check with no replacement opens the list directly. You can also reopen it from Discovery. **At check** compares each row with the last focused evidence. **Missing books** means the check did not cover that route. **No viable size** means the checked books did not support it. Neither an old quote nor a comparison authorizes posting.

Select a row to see missing markets or the changed exit rate. **Ctrl+Shift+F8** manually requests every required book again. The desk verifies the original saved choice and its coverage, then sizes the new check independently. **Latest result** returns to the authoritative outcome. A new discovery replaces the list. Tracked orders and saved trade plans remain separate.

### Optional choices after a result

The three ranked rows and the F1 through F3 preview keys keep their usual meaning. When the desk has a comparison, open **Same route** or **Backup route**. **Size / Backup** offers both.

- **Same route** compares another size or funding plan for the selected route. Compare quoted Div, gold, posts and how many requests would lose coverage if all stock at the best price disappeared. These figures cannot predict fills or realized earnings.
- **Backup route** avoids a book shared by the original choices. The desk names that book and shows the gap to its next price at discovery. Other markets may overlap. After a failed recheck, open **Shortlist** and choose **Backup route** there. It retains the original scan and quote age. Checking a separate option leaves the three original rows unassessed.

Review the exact give, request and fee for each step. **Stage** prepares the displayed number of markets. **Ctrl+Shift+F8** starts the independent focused check. It needs every required book again and uses current eligible funds, commitments, fees and gold. If the exact terms no longer work, the desk explains the change. Choose and check any replacement separately. All posting is manual.

Missing comparisons leave the normal scan controls available. Partial discovery can only offer independently supported options. An interrupted capture, an unvisited market or a saved estimate cannot confirm terms.

### Repairing a discovery

- **Review gaps** lists excluded markets and reasons. One bad row excludes both directions of that book. A verified cross is **Held** if either currency lacks its direct Divine price. The verified count includes held books. The usable count excludes them.
- **Stage repair** prepares an editable discovery covering the affected markets, fresh Divine prices and originally requested comparisons between those currencies. Check the market count and duration, then start it yourself with Ctrl+Shift+F8. For the entire original basket, reopen the partial scan in search history. A repair has a new capture ID and new quotes. It does not update the old discovery or combine observations across scans. Review any promising original candidate before replacing the desk result.
- **Recheck route** starts only on the manual hotkey. Discovery withholds a candidate if a trade, funding source, intermediate, pooled conversion, residual valuation or applicable direct sale needs an unavailable book from the original request. A new focused scan must independently verify every required book. Recheck changed terms and quote ages before trading.
- A finished discovery can use independently verified markets when the same watchdog returns **Incomplete** after the queue drains. A restarted service, **Recovered** marker, cancelled capture, wrong identity or superseded plan cannot supply review candidates. Keep original files for investigation. Once OCR is ready, start a new search yourself.
- The watcher can read up to two completed images per poll while discovery continues. Only identical image bytes under the same capture identity can reuse a successful digit read. Metadata, times, sides and every row are checked at completion. Sizing waits for the terminal result. Updated balances can cause a recheck of the same evidence.
- For discrepancies, match each entry in the desktop `.coverage.json` to its original PNG, metadata and CSV lot. The report records requested markets in order, per-book UTC times when known, verification outcomes, depth fingerprints and scanner identity. Partial quotes never replace wallet valuations. Historical imports and ordinary replay require complete evidence. The [research audit](MARKETS.md) keeps partial outcomes separate.

### Exchange selector coverage

The desktop reads `currency_name_templates` in `game_config.json`. The editor loads coverage on launch. A name needs a selector file and a positive posting fee. Inventory art, holdings, market activity and fees alone cannot identify a picker row. Existing `currency_*.png` entries use native nameplates. New `label_*.png` entries use [complete text masks](exchange_labels.py) shared across both sides of the centered English 2560 × 1440 exchange.

The scanner looks for a visible result on the requested side under **All** before typing. Native cells use a 0.90 template match with a lettering check. Text references match the whole one- or two-line name in a calibrated column. Popular can repeat an item. A related tier or Ancient variant cannot stand in for the requested name.

Before opening either slot, the scanner locates its heading and moves to that slot. During uninterrupted movement a shaded heading needs the opposite heading and market ratio together on the centered exchange. Missing evidence gets one further look before clicking. A visible change of side or layout stops input. After interruption the original heading must match independently. If a click has an uncertain outcome, inspect the exchange before resuming. The desktop log identifies the failed check. Up to six small native heading crops rotate in the private profile under `live/navigation` on inconclusive or contradictory opening checks.

The click on a verified **I Have** or **I Want** slot establishes the side for that picker only. Each new opening checks **All** independently. Typing replaces the results. Moving the pointer and showing a tooltip do not switch sides or filters. A visible opposite heading or inactive **All** stops selection. A covered heading, filter or search field during ordinary result hover does not erase a verified selection.

For older native references, a filtered search that misses the whole cell can still locate the complete lettering in the same frame. It checks the full name lane across both lines where applicable, including the space where an extra word or tier could appear. An icon or background change alone cannot identify a currency.

The pointer travels with randomized timing to a point inside the result icon. The scanner checks the text at that position, excluding the icon, favourite control and border. A moved or covered result may be located again before clicking, with at most three attempts. After focus loss it needs independent evidence of the picker and target. Pointer drift, a blocked target or a contradictory control pauses input.

A result click records the intended currency. When the picker closes, a hover warning can temporarily cover a slot. The scanner locates **I Want** after the base click and **Market Ratio** after the target click. Each saved book must show both exact names in the requested direction and both depth panels together on that frame. A missed base click can therefore lead to one more picker visit, but the wrong market cannot pass the name check. No uncertain click is repeated.

**Discovery only.** If all three filtered lookups miss before a result click, the scanner can dismiss a confirmed same-side **All** picker once. It continues only from a centered exchange. If dismissal is uncertain, close the exchange and resume when prompted. A missing selector and its remaining dependent markets appear as gaps in the original plan. Earlier books keep their original lot numbers. No exclusion carries into the next scan. Repair can retry those markets. A focused verification still requires every book.

Setup, selection and book failures can pause a live capture at its saved prefix. Cancelling or closing that process ends its checkpoint. Reopen the search as a new scan after the previous scan closes. The last six eligible filtered misses can leave private picker crops in `live/navigation/picker-*.png` for diagnosis.

After a final rejected book on a centered exchange, the desktop can keep a strip of the rejected frame showing the two slots under `live/navigation/book-*.png`. It rotates six private files after releasing Alt and skips the strip if focus or ownership is uncertain. The log associates it with the lot, UTC time and failed check. These diagnostics never enter the OCR queue.

**Passive reference collection.** Normal session startup enables the [picker collector](selector_capture.py) in the merchant worker. It uses the existing activity probe and foreground guard, with no OBS dependency or separate launch. It can recognize the centered and inventory-open picker layouts for reference collection. The scanner still requires the centered layout and All. This only collects evidence. It cannot change the registry, editor, scan plan or orders.

To fill gaps, clear the picker search and browse **I Want → Delirium** and **Essences**. Park the pointer off the results. Pause about two seconds on each page and overlap one row when scrolling. Repeat on **I Have** where available. A second view with the rows shifted helps when Have filters the list. There is no need to click an item. Keep the game focused and the menu and grid clear of tooltips and overlays.

Check `selector` in `live/merchant/health.json` for attempts, checked samples, saved pages, limits and errors. `python .\selector_review.py --pages` lists the private label strips. Omit `--pages` for offline exact-name suggestions using local Tesseract. “Both sides agree” requires matching full labels on Want and Have. Verify spelling, wrapping, confusing names and a separate sample manually before registration. OCR never authorizes a click. Replay both directions and the independent fields with `python -m unittest test_selector_collection test_exchange_labels test_exchange_navigation`. These checks cover simulated placement. Confirm native operation separately.

The local exchange capture folder holds `selector-review`. It retains only grayscale result strips from stable pages with side, tab, time and layout. Identical pages are deduplicated. The automatic collector stops adding pages at 64 MiB or the individual category limits (48 Essences, 24 Delirium, 24 All, 16 other). Preserve and verify private evidence before clearing space. The standalone `selector_evidence.py` remains optional for isolated diagnostics with its own output folder. Leave it closed during normal collection.

### Laptop OCR recovery

With `--digits-first`, each side can have one to five consecutive levels. The reader checks the background in both columns across every remaining line of a short book, including the summary area. A verified blank tail needs no vision model. A missing field, an interior gap, an empty side or uncertain pixels can still trigger whole-image fallback. The desktop independently reads the original PNG and requires matching metadata, row numbers, ratios and stocks. Model output alone cannot clear a failed check.

After replacing `exchange_digits.py`, restart an idle laptop watchdog with `--digits-first` and use the new desktop reader on the next ascan launch. The file check compares the staged copies on disk. A running process can still have the old code in memory.

If Windows briefly denies access to a queue file during a replacement, leave the watchdog running. It retries the poll, marks OCR unavailable after three consecutive denials, and restores readiness after a successful poll. A sustained `[RETRY]` means to check the named file and folder permissions. Scan 14 exposed this after all six images were processed but before the completion marker was written. Restart recovery can finish the marker from those originals without re-appending the rows.

- **Before capture** the watchdog writes `ocr_status.json` every two seconds. A missing, stopped, wrong-league, wrong-version or stale heartbeat blocks capture. The time tolerance is ten seconds old or two seconds ahead. If blocked, check the laptop console and clocks, then run `python .\ascan.py --check` on the desktop. A crash can take up to ten seconds to detect. A Windows file lock prevents two consumers.
- **During capture** the desktop records the scanner session, watchdog instance, ordered pairs, limits, start time and capture phase in `run_state.json`. It publishes each closed PNG beside its JSON. The laptop polls disk on startup and every half second while idle. It accepts DocStrange Markdown, HTML and legacy JSON, excluding cumulative rows beginning with `<` or `>`. Raw rejected text can accompany a failed image.
- **After a laptop interruption** restart the same staged watchdog with `--digits-first`. It checks the current unfinalized scan against its original request, continues eligible lots, and uses committed CSV lots and completed files to resume without double appends. Original images and metadata move to `completed` or `failed`. Stale, conflicting and orphaned files stay in `failed`, with separate folders on name collisions. Keep these for inspection or offline replay. Never reset the counter, requeue old images as new or fabricate a marker.
- **Completion** includes processed and expected counts. Once capture closes and queued work drains, even zero successful frames produce a signal. The scanner writes a per-scan heartbeat to `capture_status.json` every five seconds, including while paused. The desktop watcher retries a busy heartbeat file twice. If access is still denied, it leaves the request pending until the next poll. Only 180 seconds of silence from an unfinished desktop capture triggers orphan recovery. Finished captures can drain for as long as OCR is progressing. A blocked laptop job with no progress for 180 seconds loses readiness. The desktop retires the request if the watchdog becomes unavailable or changes identity. A local book failure can still allow partial discovery. Legacy requests without a watchdog identity retain their staged checklist and 25-second startup grace period. Capture duration never changes a quote timestamp or authorizes execution.
- **Trading** requires a complete scan from the same desktop session and OCR instance, an unchanged request and verified books. Incomplete, superseded and recovered work cannot issue a live opportunity. An old quote within a valid scan carries an age warning. A previously retired scan stays retired. Wait for `--check` to pass and trigger a fresh scan. Recovered captures remain historical evidence. A new desktop request needs a complete verification report to enter benchmark history.

Scan 12 illustrated the risk. Its first quote preceded analysis by about 252 seconds. An isolated recovery of the six saved pairs reproduced all 60 rows, with the result classified as recovered.

If DocStrange rejects NumPy 2, leave the laptop's global packages alone. The helper `find_ocr.py` was staged separately in the laptop league folder. `--prepare` does not copy it. Run `python .\find_ocr.py` there. It reads package metadata from the current interpreter and common project and environment folders. You can append another project directory to search. Use a recognized interpreter in the [watchdog command](#run-a-scan), retaining `--digits-first`. GPU initialization can wait for a fallback.

If no matching environment appears and the helper offers `--numpy1`, that option installs a NumPy 1.26.4 wheel in a temporary folder and starts the staged watcher with that folder first on its Python path. It reuses the other installed packages, which may still be incompatible. The temporary folder is removed on normal exit. This trial requires a wheel download or a cached wheel. It does not repair or change the existing environment.

The optional digit reader uses NumPy and OpenCV plus the 20 local template images under `templates/numbers`. Keep the images with the scanner when moving machines. The reader expects a 270 × 520 capture and one to five explicit rows per side. It matches individual glyphs inside each cell. Unsupported layouts and uncertain matches fall back to the model for the whole frame. Missing OpenCV or templates also select the model. Before pricing a live scan or publishing a profit alert, the desktop checks each completed PNG and its pair, league, lot and timestamp against the CSV. Every visible level on both sides must agree, including stock and decimal placement. A model fallback alone cannot clear a failed digit check. The active watcher passes no custom prompt to DocStrange. A local package customization may still affect it.

### Offline replay

Use `python replay_exchange.py 2` or `python replay_exchange.py 5` for the saved local examples when their captures are present. For another scan, supply its ID and `--source` pointing to the PNG/JSON files. The digit reader stops on uncertainty. For a planner capture omit `--preset` on first replay. Portfolio scans reproduce the original request, wallet, pending commitments, gold, fees and refresh selection using saved inputs. Version 2 inputs preserve expanded route discovery and direct-sale comparisons. Earlier portfolio inputs retain their original search rules. No live gold lookup occurs. Compare the modeled result with the original `.result.json`.

For older captures choose the original checklist with `--preset`. The legacy default is `starter`. Use `alchemy` for the uncapped six, `alchemy-capped` for the capped six, or `vaal` for nine. Legacy replays rank all eligible routes without enforcing a refresh selection.

The first run saves the scan wallet (current wallet for legacy captures), league and chosen checklist in `leagues/conquerors-of-wraeclast/replays/scan_NNNNNN`. Omit `--preset` to reproduce those saved inputs. An explicit preset with different pairs is rejected. Legacy comparisons with the same pairs and a different policy or limits run under `comparisons/PRESET` with the original replay wallet. For example, `python replay_exchange.py 5 --preset alchemy-capped` compares against the saved uncapped six. The original inputs and outputs remain intact. Check `output`, `comparison`, `pairs` and `trade_limits` in the result. A null limit means no preset ceilings. Portfolio runs still enforce the saved gold balance. Comparisons cannot record wealth.

Source images are read in place. Supply `--source` again unless copies are in the replay directory. Reruns replace derived files only in the selected directory. Legacy reports use the current fee lookup and analysis time. The CSV retains capture times. No live signal or trade is written.

Use `--record-wealth` only when the saved replay wallet is appropriate for the capture. This optionally adds one labeled historical estimate per scan ID at the oldest capture time. Ordinary replay leaves the wallet history alone. Neither operation publishes trade alerts. The original reference and replays 2 and 3 were recorded for this league.

## Recovery and handoff

The shared league folder holds `market_data.csv`, capture directories, `trade_config.json`, `run_state.json`, `ocr_status.json`, `ocr_complete.json` and `arbitrage_alert.json`. Desktop logs and `last_processed.json` are in `leagues/conquerors-of-wraeclast/live`. Scan IDs are local to a league. Keep legacy state separate.

Git excludes league balances, snapshots, archives and live logs. Keep those with the league metadata and preserve the laptop books, config and scan counter together. Pause capture before taking copies. Use SQLite's backup API for each database. Restore into a new local directory and run `PRAGMA integrity_check`. Compare `profile`, `daily`, `fetches`, `scans`, `logged` and `benchmarks` in the price archive with the source. For `observations.sqlite3` compare sessions, states, wallet rows, gold links and paired checks where present. Never reset the counter to recover a missing file. The provider may cease serving older dates.

Temporary restore checks on Dec 18 matched both archives, including 485 daily quotes and 1,285 legacy benchmarks. The [scheduled archive](GOLD.md#scheduled-archive) provides recurring database backups after installation. Keep the league folder, including snapshots, live logs and replay files, together. Run the offline tests with `python -B -m unittest discover -p "test_*.py" -q -b`. A temporary replay with the staged v7 files completed both saved scans and preserved the previous total after an incomplete third batch.

## Historical checks and calibration

The private replay can exercise a native single-item challenge by setting BAG_UNIT_CASE to an RGB crop with its sibling record.json and running test_bag_units. The test verifies the crop digest, then uses a simulated paired stash and mocked desktop. It does not require game access.

For a catalog refresh, render the existing single-unit catalog URLs from currency_extras.json with currency_tab._sprite. Compare names and art filenames with the [quest catalog](https://poe2db.tw/us/Quest_Items), and review possible aliases such as [shared fragment artwork](https://poe2db.tw/us/Weathered_Crisis_Fragment). Pass the full sprite mapping, potential alias names, Reader.icons and a new output path to bag_units.compile_references. It checks every lower crop against the pinned catalog before producing the grayscale shape references. Review the alias set and tests before updating the digest. The alias list covers known collisions. A future item with identical artwork needs a catalog review. Keep gameplay crops private.

Run `python -B -m unittest test_partial_discovery` offline. The optional historical controls read a desktop profile from `POM_PARTIAL_PROFILE` and its matching laptop league directory from `POM_PARTIAL_REPLAY`. They replay Scans 20–24 and inject a fixed failure at lot 022 of Scan 26 independent of the current reader. The test wallet is synthetic. Candidate counts from that run cannot establish historical trading income.

These notes describe the code and data at the time of each check. For today's preset, restart steps and sizing rules use the operating sections above.

### Checks on December 18

- Historical scan 56 recorded both directions of the Divine/Exalted market. Lots 000 and 005 show stock 1 at 923 Exalted per Divine and stock 14,560 at 910 Exalted per Divine on opposite sides of the two captures. Competing stock is modeled in the currency received when trading in reverse. Scan 161 had ample stock either way. Its 137 versus 138 Exalted remainder comes from rounding up a floating point reciprocal on a different leg.
- The old finder returned only the Chaos start on scan 2 and all three starts on scan 161. The simulator at that checkpoint tried each rotation of each detected cycle with optional Divine funding and percentage sizing. It requires a fill on every leg. A partial position may have value but is excluded from closed-loop rankings. See the [current route and sizing bounds](#which-prices-drive-a-trade) for the later changes.
- Scan 2 modeled 1 Divine to 19 Chaos to 287 Exalted. Repurchasing 1 Divine for 270 left 17 Exalted for 38,280 gold. The three images span 17 seconds. Scan 3 used shorter glyphs in 274.50 and 275.50. The new shape comparison and Markdown fallback agreed on that book. Its three frames modeled 1 Exalted left for 36,840 gold. Both estimates assume whole units at displayed ratios. Recheck current quotes, fill sizes and fees.
- Live scan 4 completed at 22:43 Central. All three pairs reached the watcher with five levels per side, 30 rows in total. No profitable loop was found. The wallet recorded one live entry with three scan prices and 20 reference prices. At the time the holdings came from 14:23.
- The desktop reader matched both Dec 18 screenshots. The 23:01 screenshot had 24 holdings and 12 changes, including 90 + 10 Augmentations and 2 + 1 Regal Shards. That reading was saved once, followed by a separate reference price refresh. At this point passive saving still awaited a live check. The 00:03 update below confirmed it.
- Scan 5 completed at 23:12 Central with six books. Offline replay matched all 60 price and stock rows. The original recommendation spent 16 Alchemy and modeled a return of 9 Alchemy plus 11 Exalted. Marking leftovers at benchmark prices hid a shortfall. The revised ranking rejected it and instead modeled 5 Chaos → 46 Alchemy → 75 Exalted → 5 Chaos plus 4 Exalted, for 19,000 gold. That alternative was never executed.
- The private scan 5 recording and transcript (`K:\obs-landing\004-getting-the-tracking-going\Scan 5 - Last five minutes\Transcript.html`) show the original attempt. The first order used 13 Alchemy for 22 Exalted, returning 3 Alchemy and 480 of the 3,120 gold. Then 15 Exalted bought 1 Chaos for 160 gold. The unfilled 10 Alchemy order cost 2,000 gold even after cancellation. The replacement bought 9 Alchemy for 1,800 gold. The net was +7 Exalted, −4 Alchemy and −6,600 gold. The in-game balance fell from 188,943 to 182,343. These are observations for the original alert, separate from the corrected offline replay.
- The currency reader checks complete joined shapes against stack-specific glyphs. The exchange reader verifies complete components against its own stock and ratio fonts. Testing covered 990 touching two- and three-digit stack numbers, 287 saved books and 758 artificially tightened exchange cells. In the tightened set, 260 matched the untightened rendering and 498 were rejected. There were no changed values accepted. The laptop reader was staged at 23:25:44 Central for the next OCR restart with `--digits-first`.
- At 23:38 Central the approved desktop restart loaded the revised ranking, passive currency reader and Trade history. The log confirmed automatic saving after three matching views. Scan 5 is the first verified entry. The post-trade stash was unavailable for that attempt, so the four orders came from the recording and actual gold events. An isolated test paired those gold readings with simulated post-trade balances. It correctly required review and confirmed the same totals. The subsequent live checks are recorded in the scan 9 and 10 notes above. All 95 offline tests passed.
- At 23:48 Central desktop ascan and the teleprompter display reloaded with the compact history and separate currency panel. The gold observer continued the original session, opening at 180,029. The wallet footer now renders the status text instead of a color code. All 99 tests passed. The laptop watchdog was restarted separately by Ted.
- Dec 18, 23:50–23:55 Central. The wallet held five attempted updates in Shoreline Hideout and Kingsmarch. Each identified the Exalted Orb slot. A count of 12 separated a bright area of the artwork from its outline and produced an extra connected component. The reader now ignores that shape only on a verified Exalted Orb with a pixel-identical unprinted suffix. The same check passed both reference layouts, retained the earlier counts of 5 and 7 and rejected a damaged third digit. A held read now identifies the affected currency or slot. All 102 tests passed before the 23:58 display reload. The original gold session stayed active.
- The digit reader accepted 272 of 272 archived 2025 captures paired with the committed CSV, up from 211. All 2,720 stock cells matched. There were 88 differing ratio cells, including 41 empty historical ratios. Representative original images confirmed the small glyphs. Acceptance measures coverage. The old OCR file is imperfect and future layouts may change. The historical files were left intact.

On December 18, the laptop finder reported DocStrange 1.1.8, watchdog 6.0.0, NumPy 1.26.4 and torch 2.10.0.dev20251123+cu130 in the project venv. The default Python 3.13.7 loaded NumPy 2.4.6 and failed at extractor startup. The project interpreter above successfully initialized the extractor in local GPU mode and reached SERVICE RUNNING with three pairs. The layout loader fell back to the cache folder and torchvision warned that image.pyd failed to load. Verify actual screenshot processing and accuracy before changing packages. Startup alone does not establish GPU utilization or throughput.

### December 19 display and index update

The 00:03 Central wallet change confirmed 12 Exalted Orbs. A later view flagged five unknown stacks and preserved that wallet. The 00:18 reference refresh and backfill covered 49 additional category items with 1,053 available daily pair quotes, including the previously tracked Omen of Bartering. The display and ascan reloaded with the original gold recorder still active. At 00:18 the checklist contained six pairs.

To rebuild extra templates, use the URLs in `currency_extras.json`. For the original bare filenames, resolve Abyss bones (including `preservedspine.webp`), Forgemarks and Verisium against `https://assets.poe.ninja/poe2/items/stackablecurrency/`, Ritual against `https://assets.poe.ninja/poe2/items/omen/` and the remaining Omens against `https://cdn.poe2db.tw/image/Art/2DItems/Currency/Omens/`. Pass a mapping of name to square 108 or 80 px RGBA arrays to `currency_tab.calibrate_extras` offline. Use current display names for the wallet. The market IDs for Sanguar Oil, Resin and Thread still use older names. Gold costs follow the exchange catalog. Only enable a live pair once both in-game name selectors have been verified.

The December 19 reader excluded 82 essences and 55 runes from the wallet. Its `bag_exclusions.npz` is historical. The current reader identifies those numbered stacks individually from local templates. No network requests run during recognition.

The next stash view showed six crafting stacks. One Sanguar Resin produced an extra bright component beside the 1. The stack reader accepts that highlight only when the entire suffix matches the verified artwork. A moving 141-stack in the bag was regular Verisium. The three Verisium variants have independent icons, fees and quotes. The reader names both positions when two flexible or bag slots are held. A temporary replay of the 00:26 Central view found 31 priced holdings. The original session continued through the desktop-only reload at 00:29. All 112 tests passed at that checkpoint.

### December 19 accuracy checks

At 00:48 Central, the Exalted Orb reflection overlapped the right edge of a zero. The single-slot sample read 20 after the artwork fix. The rest of that wallet was unavailable. Its balance was left untouched. Two original screenshots passed and 49,950 generated stack cases across 25 calibrated backgrounds returned the expected counts. Coverage is limited to the tested font, artwork and resolution.

Current-league backfill checks completed images against the same rows as the live watcher. A historical preset can differ from today's selection. Each included pair must have both complete sides. Unreadable scans are reported and held out of the new import. Existing research history and the older league archive remain source records.

The exchange replay covered 287 captures. The old CSV had 41 blank ratios and 47 disagreements across 57 images. Visual inspection of each of the 88 rows confirmed the new readings. The independent decimal labels in `test_data/exchange_decimal_cases.csv` use the original screen orientation. Run `python -B -m unittest test_exchange_ocr.OcrTests.test_visually_checked_decimal_ratios -v` with the local screenshots present to repeat the check. The local audit is at `leagues/legacy-2025/live/ocr-review-20261219.csv`. The check compares the same image, side and depth, independent of the fetched reference price or daily price history.

The desktop launcher reloaded at 01:09 Central. At that checkpoint the staged laptop reader matched preflight and process reloads were still pending. All 122 offline tests passed then. Later scans are documented under [Trade history](#trade-history) and [Active checklist](#active-checklist-and-available-presets). Use [What to restart](#what-to-restart) for future changes.

### Compare scan timings offline

Capture, analysis and display write local event files under the league profile's `live/timing`. The laptop writes `timing` in its processing folder after signaling completion. Deploy the matching `ocr_watchdog.py` and `scan_protocol.py` together. No additional service is needed. Diagnostics contain run IDs, lot IDs, stage names and clocks. They never supply evidence for a trade. Missing traces are harmless.

Run `python scan_timings.py <desktop-timing-folder> <laptop-timing-folder>` against saved folders. Append `--wifi <capture-id> ... --wired <capture-id> ...` to compare manually labeled groups. Match equivalent plans, market counts, modes and interruption conditions. The tool groups by captured count and prints sample counts. It does not detect the network or match baskets for you.

Times are milliseconds. Each writer uses monotonic time internally. Cross-file fields ending in `_utc` use wall clocks with unknown offset and can be negative. PNG visibility is the first existing directory listing that found the closed file. Queue time starts there and excludes unseen transfer or polling. The end of the close sequence records return from the existing close action. Desktop receipt is the first matching completion read. Canvas submission measures Tk drawing submission on the visible main desk. Physical display time is unknown. Missing, ambiguous or retried stages can be blank. Inspect raw events for failures, partial coverage and retries. No additional polling or game actions are required.
