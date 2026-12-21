"""Render a standalone private review from the historical bridge or a shadow snapshot."""
from pathlib import Path
import json


def render(result):
    # The document has no network requests. Render untrusted event text with textContent.
    data = json.dumps(
        result, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    return (
        Path(__file__)
        .with_name("earnings_view.html")
        .read_text(encoding="utf8")
        .replace("/*SNAPSHOT*/", data)
    )
