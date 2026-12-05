"""Free stock loops from Pixabay and Pexels.

Both APIs are free. Pixabay is listed first because new Pexels API keys have
been paused. Attribution is not required by either content license. The API
terms still ask for a credit, so the description always names the creator
and the page when a clip is used.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from x_automation.config import get_env
from x_automation.lofi.errors import LofiError

PEXELS_SEARCH = "https://api.pexels.com/v1/videos/search"
PIXABAY_SEARCH = "https://pixabay.com/api/videos/"
_MAX_BYTES = 40 * 1024 * 1024


@dataclass(frozen=True)
class StockClip:
    provider: str
    clip_id: str
    page_url: str
    author: str
    download_url: str
    width: int
    height: int
    duration: int

    def credit_line(self) -> str:
        if self.provider == "pexels":
            who = self.author or "a Pexels creator"
            page = self.page_url or "https://www.pexels.com/videos/"
            return f"Video by {who} on Pexels\n{page}"
        who = self.author or "a Pixabay creator"
        page = self.page_url or "https://pixabay.com/videos/"
        return f"Video by {who} on Pixabay\n{page}"


def _mp4_choice(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    mp4s = [
        item
        for item in files
        if "mp4" in str(item.get("file_type") or "") and item.get("link")
    ]
    landscape = [
        item
        for item in mp4s
        if int(item.get("width") or 0) >= int(item.get("height") or 1)
    ]
    pool = landscape or mp4s
    if not pool:
        return None

    def score(item: dict[str, Any]) -> int:
        width = int(item.get("width") or 0)
        if width <= 0:
            return 10**9
        if width < 640:
            return 5000 + (640 - width)
        if width > 1920:
            return 2000 + (width - 1920)
        return abs(width - 1280)

    return min(pool, key=score)


def parse_pexels(payload: dict[str, Any]) -> list[StockClip]:
    clips: list[StockClip] = []
    for video in payload.get("videos") or []:
        if not isinstance(video, dict):
            continue
        chosen = _mp4_choice(list(video.get("video_files") or []))
        if not chosen:
            continue
        user = video.get("user") or {}
        clips.append(
            StockClip(
                provider="pexels",
                clip_id=str(video.get("id") or ""),
                page_url=str(video.get("url") or ""),
                author=str(user.get("name") or ""),
                download_url=str(chosen.get("link")),
                width=int(chosen.get("width") or 0),
                height=int(chosen.get("height") or 0),
                duration=int(video.get("duration") or 0),
            )
        )
    return [clip for clip in clips if clip.clip_id and clip.download_url]


def parse_pixabay(payload: dict[str, Any]) -> list[StockClip]:
    clips: list[StockClip] = []
    for hit in payload.get("hits") or []:
        if not isinstance(hit, dict):
            continue
        videos = hit.get("videos") or {}
        chosen = None
        for key in ("small", "tiny", "medium", "large"):
            item = videos.get(key) or {}
            if item.get("url"):
                chosen = item
                break
        if not chosen:
            continue
        clips.append(
            StockClip(
                provider="pixabay",
                clip_id=str(hit.get("id") or ""),
                page_url=str(hit.get("pageURL") or ""),
                author=str(hit.get("user") or ""),
                download_url=str(chosen.get("url")),
                width=int(chosen.get("width") or 0),
                height=int(chosen.get("height") or 0),
                duration=int(hit.get("duration") or 0),
            )
        )
    return [clip for clip in clips if clip.clip_id and clip.download_url]


def choose_clip(clips: list[StockClip], seed: str, used_ids: set[str]) -> StockClip | None:
    if not clips:
        return None
    fresh = [clip for clip in clips if clip.clip_id not in used_ids] or list(clips)

    def rank(clip: StockClip) -> tuple[int, int]:
        landscape = 1 if clip.width >= clip.height and clip.width > 0 else 0
        length_ok = 1 if 5 <= clip.duration <= 45 else 0
        return (landscape, length_ok)

    ranked = sorted(fresh, key=rank, reverse=True)
    pool = ranked[:8]
    index = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return pool[index]


def redact(text: str) -> str:
    return re.sub(r"(?i)(key=)[^&\s]+", r"\1[redacted]", text)


def search_pixabay(query: str, api_key: str, http: httpx.Client) -> list[StockClip]:
    response = http.get(
        PIXABAY_SEARCH,
        params={
            "key": api_key,
            "q": query[:100],
            "per_page": 20,
            "safesearch": "true",
            "video_type": "film",
        },
    )
    if response.status_code >= 400:
        raise LofiError(
            f"Pixabay search failed ({response.status_code}): {redact(response.text[:240])}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        return []
    return parse_pixabay(payload)


def search_pexels(query: str, api_key: str, http: httpx.Client) -> list[StockClip]:
    response = http.get(
        PEXELS_SEARCH,
        params={"query": query, "per_page": 15, "orientation": "landscape", "size": "small"},
        headers={"Authorization": api_key},
    )
    if response.status_code >= 400:
        raise LofiError(f"Pexels search failed ({response.status_code}): {response.text[:240]}")
    payload = response.json()
    if not isinstance(payload, dict):
        return []
    return parse_pexels(payload)


def download_clip(clip: StockClip, dest: Path, http: httpx.Client) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with http.stream("GET", clip.download_url, follow_redirects=True) as response:
        if response.status_code >= 400:
            raise LofiError(f"Stock download failed ({response.status_code}) for {clip.provider}:{clip.clip_id}.")
        length = response.headers.get("content-length")
        if length and int(length) > _MAX_BYTES:
            raise LofiError(
                f"Stock clip {clip.provider}:{clip.clip_id} is {length} bytes. "
                "Refusing a file over 40 MB."
            )
        written = 0
        with dest.open("wb") as handle:
            for chunk in response.iter_bytes():
                written += len(chunk)
                if written > _MAX_BYTES:
                    raise LofiError(f"Stock clip {clip.provider}:{clip.clip_id} exceeded 40 MB.")
                handle.write(chunk)
    return dest


def stock_keys() -> dict[str, str]:
    return {
        "pixabay": (get_env("PIXABAY_API_KEY") or "").strip(),
        "pexels": (get_env("PEXELS_API_KEY") or "").strip(),
    }
