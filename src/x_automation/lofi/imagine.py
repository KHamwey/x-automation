"""Optional xAI image and image-to-video.

Used only when scene_provider is xai_image or xai_video. The default stock
path does not import a key and does not call these endpoints.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from x_automation.config import XAI_API_BASE, get_env
from x_automation.grok import raise_for_xai_status
from x_automation.lofi.errors import LofiError


def _api_key() -> str:
    key = (get_env("XAI_API_KEY") or "").strip()
    if not key:
        raise LofiError("XAI_API_KEY is not set, so the xAI scene provider cannot run.")
    return key


def image_bytes(body: dict[str, Any]) -> bytes | None:
    data = body.get("data") or []
    if not data or not isinstance(data[0], dict):
        return None
    item = data[0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    return None


def image_url(body: dict[str, Any]) -> str | None:
    data = body.get("data") or []
    if data and isinstance(data[0], dict) and data[0].get("url"):
        return str(data[0]["url"])
    return None


def generate_image(
    prompt: str,
    *,
    model: str,
    aspect_ratio: str,
    resolution: str,
    quality: str,
    dest: Path,
    http: httpx.Client,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    response = http.post(
        f"{XAI_API_BASE}/images/generations",
        headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
        json={
            "model": model,
            "prompt": prompt,
            "n": 1,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "quality": quality,
            "response_format": "b64_json",
        },
    )
    raise_for_xai_status(response)
    body = response.json()
    raw = image_bytes(body)
    if raw is None and body.get("request_id"):
        raw = _poll_image(str(body["request_id"]), http, sleep)
    if raw is None:
        url = image_url(body)
        if url:
            downloaded = http.get(url)
            downloaded.raise_for_status()
            raw = downloaded.content
    if not raw:
        raise LofiError("xAI image response had no image.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return dest


def _poll_image(request_id: str, http: httpx.Client, sleep: Callable[[float], None]) -> bytes | None:
    for _ in range(12):
        sleep(2)
        response = http.get(
            f"{XAI_API_BASE}/images/{request_id}",
            headers={"Authorization": f"Bearer {_api_key()}"},
        )
        if response.status_code >= 400:
            return None
        body = response.json()
        if body.get("status") in {None, "done"} and image_bytes(body):
            return image_bytes(body)
        if body.get("status") == "failed":
            return None
    return None


def video_status_url(body: dict[str, Any]) -> str | None:
    if body.get("status") == "failed":
        raise LofiError("xAI video generation failed.")
    if body.get("status") == "done":
        video = body.get("video") or {}
        url = video.get("url")
        return str(url) if url else None
    return None


def generate_loop(
    image: Path,
    prompt: str,
    *,
    model: str,
    seconds: int,
    resolution: str,
    dest: Path,
    http: httpx.Client,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    encoded = base64.b64encode(image.read_bytes()).decode("ascii")
    suffix = image.suffix.lower().lstrip(".") or "png"
    if suffix == "jpg":
        suffix = "jpeg"
    response = http.post(
        f"{XAI_API_BASE}/videos/generations",
        headers={"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"},
        json={
            "model": model,
            "prompt": prompt,
            "image": {"url": f"data:image/{suffix};base64,{encoded}"},
            "duration": max(1, min(15, int(seconds))),
            "resolution": resolution,
        },
    )
    raise_for_xai_status(response)
    request_id = (response.json() or {}).get("request_id")
    if not request_id:
        raise LofiError("xAI video response had no request_id.")
    url = None
    for _ in range(60):
        sleep(5)
        polled = http.get(
            f"{XAI_API_BASE}/videos/{request_id}",
            headers={"Authorization": f"Bearer {_api_key()}"},
        )
        if polled.status_code >= 400:
            raise LofiError(f"xAI video poll failed ({polled.status_code}).")
        url = video_status_url(polled.json())
        if url:
            break
    if not url:
        raise LofiError("xAI video generation timed out.")
    downloaded = http.get(url)
    downloaded.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(downloaded.content)
    return dest
