"""Upload history for the lofi channel.

``state/lofi_uploads.json`` is committed by GitHub Actions. It stores titles,
video ids, licenses, and credits. It does not store tokens or media.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def empty_state() -> dict[str, Any]:
    return {"schema_version": 1, "uploads": []}


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_state()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return empty_state()
    uploads = data.get("uploads")
    if not isinstance(uploads, list):
        uploads = []
    return {"schema_version": 1, "uploads": uploads}


def save_state(state: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "uploads": state.get("uploads") or [],
    }
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def known_keys(state: dict[str, Any]) -> set[str]:
    return {str(item["song_key"]) for item in state.get("uploads") or [] if item.get("song_key")}


def recent_titles(state: dict[str, Any], limit: int = 8) -> list[str]:
    titles = [str(item["title"]) for item in state.get("uploads") or [] if item.get("title")]
    return titles[-limit:]


def used_stock_ids(state: dict[str, Any]) -> set[str]:
    found = set()
    for item in state.get("uploads") or []:
        stock_id = item.get("stock_id")
        if stock_id:
            found.add(str(stock_id))
    return found
