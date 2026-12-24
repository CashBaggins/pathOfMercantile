# pathOfMercantile
market data, pricing models, and other utilities

## ascan

From desktop PowerShell in this checkout, run `python .\session.py start` once for ordinary play. Leave the terminal open. Start PoE 2 before or after the command. Exiting or crashing the attached game ends the desktop session. See [Desktop sessions and reloads](ASCAN.md#desktop-sessions) for shutdown, resuming and standalone exceptions.

| Task | Where to start |
| --- | --- |
| Check the next scan | **Arbitrage Alert** proposes a search with markets, reasons and timing. **Startup** sets your preference. **Edit search** changes coverage. **Sell holdings** stages a conversion or includes a holding in discovery. [Sizing](ASCAN.md#which-prices-drive-a-trade) uses owned balances and current session gold. Desktop `python .\ascan.py --check` checks the [saved configuration](ASCAN.md#active-checklist-and-available-presets), laptop heartbeat and queue. |
| Capture exchange books | Follow the [scan procedure](ASCAN.md#run-a-scan). Ctrl+Shift+F8 runs the displayed scan once. Select a discovery estimate and press the shortcut again for a focused refresh. Only a successful refresh enables trade logging. Trading is manual. |
| Check holdings or reconcile trades | Desktop `python .\ascan.py --wealth` and `python .\ascan.py --trades` read the [wallet](ASCAN.md#wallet-estimate) and [trade history](ASCAN.md#trade-history) offline. |
| Interpret a session | [Measurement guide](GOLD.md#reading-the-numbers) and [session reports](GOLD.md#reports) explain rates, coverage and missing measurements. |
| Research exchange markets | Desktop `python .\automation.py market-report` shows [hourly market research and archive coverage](MARKETS.md). `python .\market_study.py` evaluates forecasts against later manual scans. |
| Check prices and backups | Desktop `python .\automation.py status` reports [scheduled jobs](GOLD.md#scheduled-archive). The [database setup](GOLD.md#nas-setup) and worker install are separate from daily startup. |

Before changing the overlay, read [Teleprompter design decisions](DESIGN.md) for the layout, the reasons behind the three tables, and links to the shared design guidance and visual examples.

## Path of Exile 2 crafting

Open [crafting.html](crafting.html) in a browser for the offline crafting index. Press `/` to search by name, effect, equipment, or affix. Try `ring life prefix`, `remove suffix`, or `fire resistance armour`. Select a group to narrow the results. **Save JSON** exports every match across all pages.

The 2026-12-18 snapshot uses [PoE2DB](https://poe2db.tw/us/Currency_Exchange) item data and [PoE2 Wiki](https://www.poe2wiki.net/wiki/Essence) history. It includes separate gem levels, related consumables and retired names. Follow the source link on an entry to check for later changes.

Python can read the embedded JSON without launching a browser.

```python
import json
from pathlib import Path

html = Path("crafting.html").read_text(encoding="utf-8")
materials = json.loads(html.split('<script id="materials" type="application/json">', 1)[1].split("</script>", 1)[0])
by_name = {item["name"]: item for item in materials}
print(by_name["Ancient Jawbone"])
```

Each entry has a name, category, effect and source. Where available, `details` and `bonded` contain target and effect pairs. Essence and alloy details also list affix type, required level and item classes in that order. The optional `itemId` comes from an exact name match in `target_item_ids.csv`.
