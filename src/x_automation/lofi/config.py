"""Lofi channel settings.

``lofi.yaml`` is tracked so GitHub Actions reads the same file you edit.
Secrets stay in the environment. The defaults are the $0 path: stock scenes,
template titles unless an xAI key is present, and no music generation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from x_automation.config import DATA_DIR, PROJECT_ROOT, get_env

LOFI_CONFIG_PATH = PROJECT_ROOT / "lofi.yaml"
LOFI_CONFIG_EXAMPLE_PATH = PROJECT_ROOT / "lofi.yaml.example"
LOFI_PROMPTS_PATH = PROJECT_ROOT / "lofi_prompts.yaml"
LOFI_PROMPTS_EXAMPLE_PATH = PROJECT_ROOT / "lofi_prompts.yaml.example"
LOFI_STATE_PATH = PROJECT_ROOT / "state" / "lofi_uploads.json"
LOFI_INBOX_DIR = PROJECT_ROOT / "inbox" / "lofi"
LOFI_LEDGER_PATH = LOFI_INBOX_DIR / "ledger.yaml"
LOFI_DATA_DIR = DATA_DIR / "lofi"
LOFI_SAMPLES_DIR = PROJECT_ROOT / "assets" / "lofi"
YOUTUBE_TOKEN_PATH = DATA_DIR / "youtube_token.json"

AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"}
YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_CATEGORY_MUSIC = "10"
YOUTUBE_REDIRECT_URI = "http://127.0.0.1:8766/callback"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

SCENE_PROVIDERS = ("stock", "xai_image", "xai_video")
TEXT_PROVIDERS = ("auto", "template", "grok")


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping.")
    return data


def resolve_config_file(preferred: Path, example: Path, label: str) -> Path:
    if preferred.exists():
        return preferred
    if example.exists():
        return example
    raise FileNotFoundError(f"Lofi {label} not found. Expected {preferred} or {example}.")


def _bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


@dataclass(frozen=True)
class Settings:
    timezone: str
    publish_hour: int
    publish_minute: int
    publish_lead_minutes: int
    schedule: bool
    songs_per_video: int
    mix_crossfade_seconds: float
    short_seconds: int
    short_width: int
    short_height: int
    width: int
    height: int
    fps: int
    preset: str
    plate_seconds: float
    scene_provider: str
    text_provider: str
    generate_music: bool
    music_model: str
    music_seconds: int
    crosspost: bool
    synthetic_media: str
    made_for_kids: bool
    inbox: str
    inbox_dir: Path
    ledger_path: Path
    work_dir: Path
    state_path: Path
    samples_dir: Path
    description_footer: str
    synthetic_line: str
    image_model: str
    image_aspect_ratio: str
    image_resolution: str
    image_quality: str
    video_model: str
    video_seconds: int
    video_resolution: str
    stock_order: tuple[str, ...]


def load_settings(path: Path | None = None) -> Settings:
    config_path = path or resolve_config_file(
        LOFI_CONFIG_PATH, LOFI_CONFIG_EXAMPLE_PATH, "config"
    )
    raw = _load_yaml(config_path)
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ValueError("lofi.yaml defaults must be a mapping.")

    def pick(key: str, fallback: Any) -> Any:
        value = defaults.get(key, fallback)
        return fallback if value is None else value

    scene = str(pick("scene_provider", "stock")).strip().lower()
    if scene not in SCENE_PROVIDERS:
        raise ValueError(
            f"scene_provider must be one of {', '.join(SCENE_PROVIDERS)} (got {scene!r})."
        )
    text = str(pick("text_provider", "auto")).strip().lower()
    if text not in TEXT_PROVIDERS:
        raise ValueError(
            f"text_provider must be one of {', '.join(TEXT_PROVIDERS)} (got {text!r})."
        )
    inbox = (get_env("LOFI_INBOX") or str(pick("inbox", "local"))).strip().lower()
    if inbox not in {"local", "drive", "s3"}:
        raise ValueError("inbox must be local, drive, or s3.")

    stock = pick("stock_order", ["pixabay", "pexels"])
    if isinstance(stock, str):
        stock = [part.strip() for part in stock.split(",") if part.strip()]
    stock_order = tuple(str(item).strip().lower() for item in stock if str(item).strip())
    if not stock_order:
        stock_order = ("pixabay", "pexels")

    footer = str(pick("description_footer", "") or "")
    synthetic_line = str(pick("synthetic_line", "") or "")
    hour = int(pick("publish_hour", 9))
    minute = int(pick("publish_minute", 0))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("publish_hour and publish_minute must be a real clock time.")

    return Settings(
        timezone=str(pick("timezone", "America/New_York")),
        publish_hour=hour,
        publish_minute=minute,
        publish_lead_minutes=int(pick("publish_lead_minutes", 45)),
        schedule=_bool(pick("schedule", True), True),
        songs_per_video=max(1, int(pick("songs_per_video", 1))),
        mix_crossfade_seconds=float(pick("mix_crossfade_seconds", 4)),
        short_seconds=max(1, int(pick("short_seconds", 45))),
        short_width=int(pick("short_width", 1080)),
        short_height=int(pick("short_height", 1920)),
        width=int(pick("width", 1280)),
        height=int(pick("height", 720)),
        fps=max(8, int(pick("fps", 24))),
        preset=str(pick("preset", "veryfast")),
        plate_seconds=float(pick("plate_seconds", 8)),
        scene_provider=scene,
        text_provider=text,
        generate_music=_bool(pick("generate_music", False), False),
        music_model=str(pick("music_model", "music_v2_5")),
        music_seconds=int(pick("music_seconds", 150)),
        crosspost=_bool(pick("crosspost", False), False),
        synthetic_media=str(pick("synthetic_media", "auto")).strip().lower(),
        made_for_kids=_bool(pick("made_for_kids", False), False),
        inbox=inbox,
        inbox_dir=LOFI_INBOX_DIR,
        ledger_path=LOFI_LEDGER_PATH,
        work_dir=LOFI_DATA_DIR,
        state_path=LOFI_STATE_PATH,
        samples_dir=LOFI_SAMPLES_DIR,
        description_footer=footer.strip(),
        synthetic_line=synthetic_line.strip(),
        image_model=str(pick("image_model", "grok-imagine-image-2.0")),
        image_aspect_ratio=str(pick("image_aspect_ratio", "16:9")),
        image_resolution=str(pick("image_resolution", "1k")),
        image_quality=str(pick("image_quality", "low")),
        video_model=str(pick("video_model", "grok-imagine-video-1.5-lite")),
        video_seconds=int(pick("video_seconds", 6)),
        video_resolution=str(pick("video_resolution", "480p")),
        stock_order=stock_order,
    )


def load_prompts(path: Path | None = None) -> dict[str, Any]:
    prompts_path = path or resolve_config_file(
        LOFI_PROMPTS_PATH, LOFI_PROMPTS_EXAMPLE_PATH, "prompts"
    )
    return _load_yaml(prompts_path)
