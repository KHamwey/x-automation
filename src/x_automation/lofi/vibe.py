"""Infer a cozy scene from the filename, tags, and a quick loudness read.

No paid API. MP3 loudness uses ffmpeg's volumedetect when the file is not WAV.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

_STOP = {
    "the",
    "and",
    "mix",
    "lofi",
    "jazz",
    "song",
    "track",
    "audio",
    "final",
    "master",
    "mp3",
    "wav",
}

_PLACES = {
    "cafe": "a small cafe after close",
    "coffee": "a coffee bar with the chairs up",
    "midnight": "a room after midnight",
    "night": "a late city room",
    "train": "an empty night train",
    "study": "a desk with one lamp",
    "library": "a library corner",
    "bedroom": "a dim bedroom",
    "window": "a chair by a wet window",
    "apartment": "a small apartment",
    "bar": "a bar with the lights low",
    "hotel": "a hotel room",
    "kitchen": "a kitchen at night",
    "bookstore": "a closed bookstore",
    "rooftop": "a rooftop in low wind",
}

_WEATHER = {
    "rain": "rain",
    "rainy": "rain",
    "snow": "slow snow",
    "fog": "fog",
    "storm": "a far-off storm",
    "autumn": "an autumn night",
    "winter": "a cold night",
    "summer": "a warm night",
}

_INSTRUMENTS = {
    "piano": "piano",
    "sax": "saxophone",
    "saxophone": "saxophone",
    "guitar": "guitar",
    "vinyl": "a warm turntable",
    "rhodes": "rhodes",
    "bass": "upright bass",
    "trumpet": "muted trumpet",
    "vibes": "vibraphone",
    "drums": "brushed drums",
    "brush": "brushed drums",
}

# Short stock-search phrases. The first matching token wins.
_STOCK_QUERY = {
    "rain": "rain window night",
    "rainy": "rain window night",
    "snow": "snow window night",
    "cafe": "cozy cafe night",
    "coffee": "coffee shop night",
    "piano": "piano night close",
    "sax": "jazz club night",
    "saxophone": "jazz club night",
    "vinyl": "vinyl record player",
    "train": "night train window",
    "city": "city lights night",
    "study": "desk lamp night",
    "ocean": "calm ocean night",
    "fireplace": "fireplace cozy",
    "neon": "neon rain street",
    "library": "library night",
    "window": "window rain night",
}


@dataclass(frozen=True)
class AudioStats:
    duration_seconds: float
    rms_db: float | None


@dataclass(frozen=True)
class Vibe:
    tokens: tuple[str, ...]
    energy: str
    places: tuple[str, ...]
    weather: tuple[str, ...]
    instruments: tuple[str, ...]
    duration_seconds: float

    def summary(self) -> str:
        bits: list[str] = []
        if self.places:
            bits.append(self.places[0])
        if self.weather:
            bits.append(self.weather[0])
        if self.instruments:
            bits.append(self.instruments[0])
        bits.append(f"{self.energy} energy")
        return ", ".join(bits)


def filename_tokens(name: str) -> list[str]:
    parts = re.split(r"[^a-z0-9]+", Path(name).stem.lower())
    return [part for part in parts if len(part) > 2 and part not in _STOP and not part.isdigit()]


def parse_volumedetect(text: str) -> float | None:
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", text)
    if not match:
        return None
    return float(match.group(1))


def energy_from_rms(rms_db: float | None) -> str:
    if rms_db is None:
        return "soft"
    if rms_db <= -23:
        return "still"
    if rms_db >= -14:
        return "bright"
    return "soft"


def _wav_stats(path: Path) -> AudioStats:
    with wave.open(str(path)) as handle:
        frames = handle.getnframes()
        rate = handle.getframerate() or 1
        width = handle.getsampwidth()
        channels = handle.getnchannels() or 1
        raw = handle.readframes(frames)
    duration = frames / float(rate)
    if width != 2 or not raw:
        return AudioStats(duration_seconds=duration, rms_db=None)
    samples = array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if channels > 1:
        samples = samples[::channels]
    if not samples:
        return AudioStats(duration_seconds=duration, rms_db=None)
    total = sum(sample * sample for sample in samples)
    rms = math.sqrt(total / len(samples)) / 32768.0
    rms_db = 20 * math.log10(rms) if rms > 0 else -99.0
    return AudioStats(duration_seconds=duration, rms_db=rms_db)


def _probe_duration(path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return float((result.stdout or "").strip())
    except ValueError:
        return 0.0


def _mp3_stats(path: Path) -> AudioStats:
    duration = _probe_duration(path)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return AudioStats(duration_seconds=duration, rms_db=None)
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    return AudioStats(
        duration_seconds=duration,
        rms_db=parse_volumedetect(result.stderr or ""),
    )


def audio_stats(path: Path) -> AudioStats:
    if path.suffix.lower() == ".wav":
        return _wav_stats(path)
    return _mp3_stats(path)


def infer_vibe(path: Path, stats: AudioStats, tags: tuple[str, ...] = ()) -> Vibe:
    tokens: list[str] = []
    for tag in tags:
        for part in filename_tokens(tag) or ([tag.lower()] if tag.strip() else []):
            if part not in tokens:
                tokens.append(part)
    for part in filename_tokens(path.name):
        if part not in tokens:
            tokens.append(part)
    places = tuple(_PLACES[token] for token in tokens if token in _PLACES)
    weather = tuple(dict.fromkeys(_WEATHER[token] for token in tokens if token in _WEATHER))
    instruments = tuple(
        dict.fromkeys(_INSTRUMENTS[token] for token in tokens if token in _INSTRUMENTS)
    )
    return Vibe(
        tokens=tuple(tokens),
        energy=energy_from_rms(stats.rms_db),
        places=places,
        weather=weather,
        instruments=instruments,
        duration_seconds=stats.duration_seconds,
    )


def stock_query(vibe: Vibe) -> str:
    for token in vibe.tokens:
        if token in _STOCK_QUERY:
            return _STOCK_QUERY[token]
    return "cozy night window rain"


def scene_prompt(vibe: Vibe) -> str:
    place = vibe.places[0] if vibe.places else "a small apartment at night"
    weather = vibe.weather[0] if vibe.weather else "a quiet night"
    instrument = vibe.instruments[0] if vibe.instruments else "a piano"
    return (
        f"A cozy film still of {place}. {weather.capitalize()} outside. "
        f"Warm practical light, {instrument} somewhere in the room, no people, "
        "no text, no logos, 35mm, soft grain."
    )
