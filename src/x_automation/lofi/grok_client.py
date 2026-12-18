"""One xAI chat call. Used only when a key is present and the caller opted in."""

from __future__ import annotations

from typing import Any

import httpx

from x_automation.config import DEFAULT_XAI_MODEL, XAI_API_BASE, get_env
from x_automation.grok import raise_for_xai_status
from x_automation.lofi.errors import LofiError


def complete(
    *,
    system: str,
    user: str,
    temperature: float = 0.8,
    max_tokens: int = 700,
    http_client: httpx.Client | None = None,
) -> str:
    api_key = (get_env("XAI_API_KEY") or "").strip()
    if not api_key:
        raise LofiError("XAI_API_KEY is not set.")
    model = get_env("XAI_MODEL", DEFAULT_XAI_MODEL) or DEFAULT_XAI_MODEL
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=60.0)
    try:
        response = client.post(
            f"{XAI_API_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        raise_for_xai_status(response)
        body = response.json()
    finally:
        if owns_client:
            client.close()
    choices = body.get("choices") or []
    if not choices:
        raise LofiError("xAI returned no choices.")
    content = (choices[0].get("message") or {}).get("content") or ""
    text = str(content).strip()
    if not text:
        raise LofiError("xAI returned an empty reply.")
    return text
