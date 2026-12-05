"""Optional ElevenLabs instrumental generation.

Off unless ``generate_music: true`` in lofi.yaml and ELEVENLABS_API_KEY is
set. The default channel never calls this. Suno has no public API and is
not used.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from x_automation.lofi.errors import LofiError

MUSIC_URL = "https://api.elevenlabs.io/v1/music"

_PROMPTS = (
    "Instrumental lofi jazz, brushed drums, warm piano, upright bass, no vocals, slow night cafe",
    "Instrumental jazz ballad, soft saxophone, piano, no vocals, rainy window, around 70 bpm",
    "Instrumental late-night jazz trio, rhodes, soft drums, no vocals, quiet apartment",
)


def should_generate(*, enabled: bool, inbox_empty: bool, api_key: str | None) -> bool:
    return bool(enabled and inbox_empty and (api_key or "").strip())


def music_payload(prompt: str, seconds: int, model: str) -> dict[str, object]:
    millis = max(120_000, min(180_000, int(seconds) * 1000))
    return {
        "prompt": prompt,
        "music_length_ms": millis,
        "model_id": model,
        "force_instrumental": True,
    }


def builtin_prompt(seed: str) -> str:
    if not seed:
        return _PROMPTS[0]
    return _PROMPTS[sum(seed.encode("utf-8")) % len(_PROMPTS)]


def compose(
    *,
    prompt: str,
    seconds: int,
    model: str,
    api_key: str,
    dest: Path,
    http: httpx.Client,
) -> Path:
    response = http.post(
        MUSIC_URL,
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": api_key, "Content-Type": "application/json"},
        json=music_payload(prompt, seconds, model),
    )
    content_type = response.headers.get("content-type", "")
    if response.status_code >= 400 or "json" in content_type or "text" in content_type:
        raise LofiError(
            f"ElevenLabs music failed ({response.status_code}): {response.text[:240]}"
        )
    if not response.content:
        raise LofiError("ElevenLabs returned an empty audio file.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(response.content)
    return dest
