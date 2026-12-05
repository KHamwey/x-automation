"""License ledger and the credit line that goes on the description.

Music is downloaded by hand (Creator Music no-cost, Audio Library, Pixabay,
BandLab) and dropped in the inbox. This module does not call those sites.

A row in ``inbox/lofi/ledger.yaml`` is the usual place to record the license.
A sidecar next to the audio overrides that row:

- ``song.yaml`` can set license, source, tags, and credit
- ``song.txt`` is the exact credit line and wins over the credit column

``license`` should be ``no_cost``, ``rev_share``, ``pixabay``, or ``own``.
Revenue-share tracks are allowed and always produce a warning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from x_automation.lofi.errors import LofiError

LICENSE_VALUES = ("no_cost", "rev_share", "pixabay", "own")
MAX_CREDIT_CHARS = 1500

_ALIAS = {
    "nocost": "no_cost",
    "free": "no_cost",
    "royaltyfree": "no_cost",
    "audiolibrary": "no_cost",
    "youtubeaudiolibrary": "no_cost",
    "creatormusic": "no_cost",
    "youtubecreatormusic": "no_cost",
    "revshare": "rev_share",
    "revenueshare": "rev_share",
    "pixabay": "pixabay",
    "own": "own",
    "original": "own",
    "bandlab": "own",
    "self": "own",
    "cc0": "own",
}


@dataclass(frozen=True)
class TrackCredit:
    file: str
    source: str
    license: str
    credit: str
    title: str
    author: str
    url: str
    tags: tuple[str, ...]
    raw_license: str


def normalize_license(value: str) -> str:
    """Map common spellings onto the four ledger values.

    An unrecognized non-empty string is returned unchanged so a custom
    license can still be recorded. The caller warns in that case.
    """
    raw = (value or "").strip()
    if not raw:
        return ""
    compact = re.sub(r"[^a-z0-9]", "", raw.lower())
    if compact in _ALIAS:
        return _ALIAS[compact]
    if "rev" in compact and "share" in compact:
        return "rev_share"
    if "pixabay" in compact:
        return "pixabay"
    if "nocost" in compact or "audiolibrary" in compact or "creatormusic" in compact:
        return "no_cost"
    return raw


def load_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise LofiError(f"{path} must be a YAML mapping.")
    tracks = data.get("tracks") or []
    if not isinstance(tracks, list):
        raise LofiError(f"{path} tracks must be a list.")
    rows: list[dict[str, Any]] = []
    for item in tracks:
        if isinstance(item, dict) and str(item.get("file") or "").strip():
            rows.append(item)
    return rows


def _text(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _tags(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts = re.split(r"[,;\n]+", value)
    elif isinstance(value, list):
        parts = [str(item) for item in value]
    else:
        return ()
    found: list[str] = []
    for part in parts:
        text = part.strip()
        if text and text not in found:
            found.append(text)
    return tuple(found)


def _sidecar_yaml(audio: Path) -> dict[str, Any]:
    for suffix in (".yaml", ".yml"):
        path = audio.with_suffix(suffix)
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise LofiError(f"{path.name} must be a YAML mapping.")
        return data
    return {}


def _sidecar_txt(audio: Path) -> str:
    path = audio.with_suffix(".txt")
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def resolve_credit(audio: Path, rows: list[dict[str, Any]]) -> TrackCredit:
    """Merge the ledger row with a sidecar. The .txt credit wins."""
    row: dict[str, Any] = {}
    for item in rows:
        if str(item.get("file") or "").strip().lower() == audio.name.lower():
            row = item
    side = _sidecar_yaml(audio)

    def pick(*keys: str) -> str:
        for source in (side, row):
            text = _text(source, *keys)
            if text:
                return text
        return ""

    raw_license = pick("license")
    credit = pick("credit", "attribution")
    txt = _sidecar_txt(audio)
    if txt:
        credit = txt
    if len(credit) > MAX_CREDIT_CHARS:
        credit = credit[: MAX_CREDIT_CHARS - 1].rstrip() + "…"
    tags = _tags(side.get("tags")) or _tags(row.get("tags"))
    return TrackCredit(
        file=audio.name,
        source=pick("source"),
        license=normalize_license(raw_license),
        credit=credit,
        title=pick("title") or audio.stem,
        author=pick("author", "artist"),
        url=pick("url"),
        tags=tags,
        raw_license=raw_license,
    )


def warnings_for(track: TrackCredit) -> list[str]:
    notes: list[str] = []
    if track.license == "rev_share":
        notes.append(
            f"WARNING: {track.file} is license=rev_share. "
            "YouTube Creator Music revenue-share is not the no-cost license. "
            "YouTube can share revenue from this video with the music partner. "
            "Prefer a no-cost Creator Music download or the Audio Library for the $0 catalog."
        )
    if track.license == "no_cost" and not track.credit.strip():
        notes.append(
            f"WARNING: {track.file} is license=no_cost and has no credit line. "
            "Creator Music and the Audio Library often require the catalog credit "
            "in the description. Paste that line into the ledger credit column "
            "or a sidecar .txt next to the file."
        )
    if track.license and track.license not in LICENSE_VALUES:
        shown = track.raw_license or track.license
        notes.append(
            f"WARNING: {track.file} license {shown!r} is not no_cost, rev_share, "
            "pixabay, or own. It will be stored on the upload as written."
        )
    return notes


def upload_blocker(track: TrackCredit) -> str | None:
    if track.license:
        return None
    return (
        f"{track.file}: no license recorded. Add license: no_cost, rev_share, "
        "pixabay, or own to inbox/lofi/ledger.yaml or a sidecar .yaml before upload."
    )


def sample_credit() -> TrackCredit:
    """The bundled demo tone. It is original and not from a music catalog."""
    return TrackCredit(
        file="tone.wav",
        source="original",
        license="own",
        credit="",
        title="Desk lamp",
        author="x-automation sample",
        url="",
        tags=("piano", "night"),
        raw_license="own",
    )
