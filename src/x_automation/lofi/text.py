"""Titles, descriptions, and tags.

Templates are the $0 path. When an xAI key is present and the config allows
it, one Grok call can replace the template. Credits are appended here so a
model cannot drop a required catalog line.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from x_automation.lofi.vibe import Vibe

_TITLE_LIMIT = 100
_DESCRIPTION_LIMIT = 4900

_TAG_POOL = (
    "jazz",
    "instrumental jazz",
    "piano jazz",
    "night",
    "quiet hours",
    "study music",
    "reading music",
    "coffee shop",
    "rain",
    "saxophone",
    "slow jazz",
    "background jazz",
    "evening",
    "instrumental",
    "late hours",
    "soft piano",
)


@dataclass(frozen=True)
class Metadata:
    title: str
    description: str
    tags: tuple[str, ...]
    search_query: str
    scene_prompt: str


def _seed_int(seed: str) -> int:
    return int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)


def _clean_title(title: str) -> str:
    text = " ".join(title.replace("#", "").split())
    text = text.strip(" \"'`")
    if len(text) > _TITLE_LIMIT:
        text = text[: _TITLE_LIMIT - 1].rstrip() + "…"
    return text


def _normalize(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def too_close(title: str, recent: list[str]) -> bool:
    current = _normalize(title)
    if not current:
        return True
    for old in recent:
        previous = _normalize(old)
        if not previous:
            continue
        if current == previous or current in previous or previous in current:
            return True
    return False


def _place(vibe: Vibe) -> str:
    return vibe.places[0] if vibe.places else "a quiet room"


def _weather(vibe: Vibe) -> str:
    return vibe.weather[0] if vibe.weather else "a still night"


def _instrument(vibe: Vibe) -> str:
    return vibe.instruments[0] if vibe.instruments else "piano"


def template_metadata(vibe: Vibe, seed: str, recent: list[str] | None = None) -> Metadata:
    recent = recent or []
    place = _place(vibe)
    weather = _weather(vibe)
    instrument = _instrument(vibe)
    titles = [
        place,
        f"{weather} and {instrument}",
        f"{instrument} by the window",
        "after the room goes quiet",
        f"{place}, late",
        f"one lamp and {weather}",
        f"{instrument} for the slow hour",
    ]
    start = _seed_int(seed) % len(titles)
    title = titles[start]
    for offset in range(len(titles)):
        candidate = _clean_title(titles[(start + offset) % len(titles)])
        if candidate and not too_close(candidate, recent):
            title = candidate
            break
    else:
        title = _clean_title(titles[start])

    openings = [
        f"A {vibe.energy} instrumental for {place}.",
        f"{weather.capitalize()} outside, {instrument} in the room.",
        "For the hour when the street is empty.",
        f"Leave this on while {place} stays dim.",
    ]
    opening = openings[_seed_int(seed + ":open") % len(openings)]
    blurb = f"{opening} {vibe.summary().capitalize()}."
    tags = pick_tags(vibe, seed)
    return Metadata(
        title=title,
        description=blurb,
        tags=tuple(tags),
        search_query="",
        scene_prompt="",
    )


def pick_tags(vibe: Vibe, seed: str) -> list[str]:
    start = _seed_int(seed + ":tags")
    ordered = list(_TAG_POOL[start % len(_TAG_POOL) :] + _TAG_POOL[: start % len(_TAG_POOL)])
    skip = (start >> 4) % 4
    chosen: list[str] = []
    for extra in (*vibe.instruments, *vibe.weather):
        if extra and extra not in chosen and len(extra) <= 30:
            chosen.append(extra)
    for tag in ordered[skip:]:
        if tag not in chosen:
            chosen.append(tag)
        if len(chosen) >= 8:
            break
    return _fit_tags(chosen)


def _fit_tags(tags: list[str]) -> list[str]:
    fitted: list[str] = []
    total = 0
    seen: set[str] = set()
    for tag in tags:
        text = tag.strip().lstrip("#")
        if not text or "," in text:
            continue
        text = text[:30]
        key = text.lower()
        if key in seen:
            continue
        extra = len(text) + (1 if fitted else 0)
        if total + extra > 450 or len(fitted) >= 12:
            break
        seen.add(key)
        fitted.append(text)
        total += extra
    return fitted


def parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return {}
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return {}
    return data if isinstance(data, dict) else {}


def metadata_from_model(text: str, vibe: Vibe, seed: str, recent: list[str]) -> Metadata:
    """Read a Grok JSON object. Missing pieces fall back to the template."""
    fallback = template_metadata(vibe, seed, recent)
    data = parse_json_object(text)
    title = _clean_title(str(data.get("title") or ""))
    if not title or too_close(title, recent):
        title = fallback.title
    description = " ".join(str(data.get("description") or "").split())
    if len(description) < 20:
        description = fallback.description
    raw_tags = data.get("tags")
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    tags = _fit_tags([str(tag) for tag in raw_tags or []]) or list(fallback.tags)
    search = " ".join(str(data.get("search_query") or "").split())
    scene = " ".join(str(data.get("scene_prompt") or "").split())
    return Metadata(
        title=title,
        description=description,
        tags=tuple(tags),
        search_query=search[:100],
        scene_prompt=scene[:1200],
    )


def compose_description(
    blurb: str,
    *,
    footer: str,
    synthetic_line: str,
    credits: list[str],
    limit: int = _DESCRIPTION_LIMIT,
) -> str:
    parts = [blurb.strip()]
    if footer.strip():
        parts.append(footer.strip())
    if synthetic_line.strip():
        parts.append(synthetic_line.strip())
    body = "\n\n".join(part for part in parts if part)
    lines: list[str] = []
    for credit in credits:
        text = "\n".join(part.rstrip() for part in credit.strip().splitlines()).strip()
        if text and text not in body and text not in lines:
            lines.append(text)
    if not lines:
        return body[:limit]
    block = "Credits\n" + "\n".join(lines)
    room = limit - len(block) - 2
    if room < 40:
        return block[:limit]
    if len(body) > room:
        body = body[: room - 1].rstrip() + "…"
    if not body:
        return block[:limit]
    return f"{body}\n\n{block}"


def render_prompt(template: str, variables: dict[str, str]) -> str:
    result = template
    for key, value in variables.items():
        result = result.replace("{{" + key + "}}", value)
    return result
