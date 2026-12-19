# pathOfMercantile
market data, pricing models, and other utilities

## ascan

For a normal play session, run `python .\session.py start` in desktop PowerShell from this directory. Open PoE 2 before or after the command. Leave the terminal open. The gold recorder, teleprompter and ascan overlays close together when the game exits or crashes. See [desktop sessions](ASCAN.md#desktop-sessions) for the laptop OCR step and manual controls.

Start with [the desktop and laptop runbook](ASCAN.md). For a read-only check of the current league and staged laptop files, run `python ascan.py --check`. Use `python ascan.py --wealth` for the [same wallet estimate and history](ASCAN.md#wallet-estimate) as the desktop panel, offline.

[Passive wallet observation and private archive setup](GOLD.md) covers gold tracking and archive deployment from Windows PowerShell. After the initial database setup, run `python .\automation.py install` once from the desktop for [scheduled prices, backfill, sync and tested backups](GOLD.md#scheduled-archive).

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
