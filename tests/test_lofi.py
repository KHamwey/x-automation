"""Lofi channel: ledger credits, free defaults, ffmpeg commands, and a demo render."""

import shutil
import wave
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from x_automation.cli import build_parser
from x_automation.lofi.config import load_settings
from x_automation.lofi.drive import drive_list_query, jwt_claims
from x_automation.lofi.ledger import (
    normalize_license,
    resolve_credit,
    upload_blocker,
    warnings_for,
)
from x_automation.lofi.motion import (
    assemble_video,
    media_duration,
    short_command,
    still_filter,
)
from x_automation.lofi.music import music_payload, should_generate
from x_automation.lofi.s3 import EMPTY_SHA256, authorization, parse_list_objects
from x_automation.lofi.stock import choose_clip, parse_pexels, parse_pixabay, redact
from x_automation.lofi.text import compose_description, pick_tags, template_metadata, too_close
from x_automation.lofi.vibe import energy_from_rms, infer_vibe, parse_volumedetect, stock_query
from x_automation.lofi.vibe import AudioStats
from x_automation.lofi.youtube import next_publish_at, video_body
from x_automation.lofi.crosspost import crosspost_text
from x_automation.lofi.pipeline import run_make


def test_defaults_stay_on_the_free_path():
    settings = load_settings()
    assert settings.scene_provider == "stock"
    assert settings.generate_music is False
    assert settings.text_provider == "auto"
    assert settings.crosspost is False
    assert settings.stock_order[0] == "pixabay"


def test_elevenlabs_stays_off_without_the_flag():
    assert should_generate(enabled=False, inbox_empty=True, api_key="secret") is False
    assert should_generate(enabled=True, inbox_empty=False, api_key="secret") is False
    body = music_payload("a quiet trio", 90, "music_v2_5")
    assert body["force_instrumental"] is True
    assert body["music_length_ms"] == 120_000


def test_license_aliases_and_rev_share_warning(tmp_path: Path):
    assert normalize_license("YouTube Audio Library") == "no_cost"
    assert normalize_license("no-cost") == "no_cost"
    assert normalize_license("revenue share") == "rev_share"
    assert normalize_license("pixabay") == "pixabay"
    assert normalize_license("BandLab") == "own"

    audio = tmp_path / "city-lights.mp3"
    audio.write_bytes(b"mp3")
    (tmp_path / "city-lights.yaml").write_text(
        "license: rev_share\nsource: youtube-creator-music\ncredit: City Lights credit\n",
        encoding="utf-8",
    )
    track = resolve_credit(audio, [])
    assert track.license == "rev_share"
    notes = " ".join(warnings_for(track))
    assert "rev_share" in notes
    assert "revenue" in notes
    assert upload_blocker(track) is None


def test_sidecar_txt_wins_and_is_appended(tmp_path: Path):
    audio = tmp_path / "soft-rain.mp3"
    audio.write_bytes(b"mp3")
    (tmp_path / "soft-rain.txt").write_text(
        "Soft Rain by Ada (YouTube Audio Library)\n",
        encoding="utf-8",
    )
    track = resolve_credit(
        audio,
        [
            {
                "file": "Soft-Rain.mp3",
                "license": "no_cost",
                "source": "youtube-audio-library",
                "credit": "ledger line that must not win",
                "tags": ["rain", "piano"],
            }
        ],
    )
    assert track.license == "no_cost"
    assert track.credit == "Soft Rain by Ada (YouTube Audio Library)"
    assert track.tags == ("rain", "piano")
    assert not warnings_for(track)
    description = compose_description(
        "A still instrumental for a chair by a wet window.",
        footer="Instrumental jazz for a quiet room.",
        synthetic_line="",
        credits=[track.credit, "Video by Ada on Pixabay\nhttps://pixabay.com/videos/1/"],
    )
    assert "Credits" in description
    assert "Soft Rain by Ada" in description
    assert "pixabay.com" in description
    assert description.index("A still instrumental") < description.index("Credits")


def test_no_cost_without_credit_warns_and_missing_license_blocks(tmp_path: Path):
    bare = tmp_path / "bare.mp3"
    bare.write_bytes(b"mp3")
    missing = resolve_credit(bare, [])
    assert upload_blocker(missing)
    (tmp_path / "library.mp3").write_bytes(b"mp3")
    credited = resolve_credit(
        tmp_path / "library.mp3",
        [{"file": "library.mp3", "license": "no_cost", "source": "youtube-audio-library"}],
    )
    assert credited.license == "no_cost"
    assert any("no credit" in note for note in warnings_for(credited))
    assert upload_blocker(credited) is None


def test_long_body_keeps_the_credit_line():
    description = compose_description(
        "word " * 2000,
        footer="",
        synthetic_line="",
        credits=["Night Bus by Ada (YouTube Audio Library)"],
    )
    assert len(description) <= 4900
    assert "Night Bus by Ada" in description


def test_vibe_from_filename_and_template_variety():
    stats = AudioStats(duration_seconds=150, rms_db=-26)
    vibe = infer_vibe(Path("rainy-midnight-piano.mp3"), stats, ("cafe",))
    assert "rain" in vibe.weather
    assert vibe.places
    assert "piano" in vibe.instruments
    assert vibe.energy == "still"
    assert energy_from_rms(-10) == "bright"
    assert parse_volumedetect("mean_volume: -18.2 dB\nmax_volume: -3.0 dB") == -18.2
    assert stock_query(vibe) == "cozy cafe night"
    rainy = infer_vibe(Path("rainy-midnight-piano.mp3"), stats, ())
    assert "rain" in stock_query(rainy)
    titles = {template_metadata(vibe, str(i), []).title for i in range(12)}
    assert len(titles) > 1
    assert too_close(next(iter(titles)), [next(iter(titles))])
    tags_a = pick_tags(vibe, "alpha")
    tags_b = pick_tags(vibe, "bravo-other-seed")
    assert tags_a != tags_b


def test_youtube_body_is_music_and_scheduled():
    body = video_body(
        title="rain on the glass",
        description="A quiet room.\n\nCredits\nSoft Rain by Ada",
        tags=["jazz", "rain"],
        publish_at="2026-12-06T14:00:00Z",
        synthetic=False,
        made_for_kids=False,
    )
    assert body["snippet"]["categoryId"] == "10"
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == "2026-12-06T14:00:00Z"
    assert body["status"]["containsSyntheticMedia"] is False
    public = video_body(
        title="t",
        description="d",
        tags=[],
        publish_at=None,
        synthetic=True,
        made_for_kids=False,
    )
    assert public["status"]["privacyStatus"] == "public"
    assert "publishAt" not in public["status"]
    assert public["status"]["containsSyntheticMedia"] is True


def test_publish_at_rolls_forward_after_the_slot():
    early = datetime(2026, 12, 5, 6, 0, tzinfo=ZoneInfo("America/New_York"))
    same_day = next_publish_at(
        early, tz_name="America/New_York", hour=9, minute=0, lead_minutes=45
    )
    assert same_day == "2026-12-05T14:00:00Z"
    late = datetime(2026, 12, 5, 8, 30, tzinfo=ZoneInfo("America/New_York"))
    tomorrow = next_publish_at(
        late, tz_name="America/New_York", hour=9, minute=0, lead_minutes=45
    )
    assert tomorrow == "2026-12-06T14:00:00Z"


def test_stock_parsers_prefer_a_modest_mp4():
    pexels = parse_pexels(
        {
            "videos": [
                {
                    "id": 42,
                    "url": "https://www.pexels.com/video/42/",
                    "duration": 12,
                    "user": {"name": "Ada"},
                    "video_files": [
                        {
                            "file_type": "video/mp4",
                            "width": 3840,
                            "height": 2160,
                            "link": "https://cdn.example/huge.mp4",
                        },
                        {
                            "file_type": "video/mp4",
                            "width": 1280,
                            "height": 720,
                            "link": "https://cdn.example/hd.mp4",
                        },
                    ],
                }
            ]
        }
    )
    assert pexels[0].download_url.endswith("hd.mp4")
    assert "Ada" in pexels[0].credit_line()
    pixabay = parse_pixabay(
        {
            "hits": [
                {
                    "id": 7,
                    "pageURL": "https://pixabay.com/videos/7/",
                    "duration": 8,
                    "user": "Bea",
                    "videos": {
                        "large": {"url": "https://cdn.example/large.mp4", "width": 3840, "height": 2160},
                        "small": {"url": "https://cdn.example/small.mp4", "width": 1280, "height": 720},
                    },
                }
            ]
        }
    )
    assert pixabay[0].download_url.endswith("small.mp4")
    chosen = choose_clip(pexels + pixabay, "seed", {"42"})
    assert chosen is not None
    assert chosen.clip_id == "7"
    assert "key=[redacted]" in redact("https://pixabay.com/api/?key=secret&q=rain")


def test_s3_signature_matches_the_aws_get_example():
    header = authorization(
        method="GET",
        uri="/test.txt",
        query="",
        headers={
            "host": "examplebucket.s3.amazonaws.com",
            "range": "bytes=0-9",
            "x-amz-content-sha256": EMPTY_SHA256,
            "x-amz-date": "20130524T000000Z",
        },
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        amz_date="20130524T000000Z",
    )
    assert header.endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )
    listed = parse_list_objects(
        """<?xml version="1.0" encoding="UTF-8"?>
        <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
          <Contents><Key>inbox/soft-rain.mp3</Key><Size>12</Size></Contents>
          <Contents><Key>inbox/folder/</Key><Size>0</Size></Contents>
        </ListBucketResult>"""
    )
    assert listed == [("inbox/soft-rain.mp3", 12)]


def test_drive_query_escapes_quotes():
    assert drive_list_query("folder'id") == r"'folder\'id' in parents and trashed = false"
    claims = jwt_claims({"client_email": "bot@example.iam.gserviceaccount.com"}, "scope", 100)
    assert claims["iss"] == "bot@example.iam.gserviceaccount.com"
    assert claims["exp"] == 3700


def test_motion_filter_and_short_limits():
    graph = still_filter(320, 180, 24, 12, 2)
    assert "zoompan" in graph
    assert "geq" in graph
    assert "hue" in graph
    assert "noise" in graph
    command = short_command(
        Path("in.mp4"), Path("out.mp4"), seconds=90, width=1080, height=1920, preset="veryfast"
    )
    assert float(command[command.index("-t") + 1]) <= 59
    joined = " ".join(command)
    assert "1080:1920" in joined


def test_crosspost_stays_within_280():
    text = crosspost_text("a" * 300, "https://youtu.be/abcdefghijk")
    assert len(text) <= 280
    assert text.endswith("https://youtu.be/abcdefghijk")


def test_cli_parses_demo_and_auth():
    parser = build_parser()
    demo = parser.parse_args(["lofi", "make", "--demo", "--templates"])
    assert demo.demo is True
    assert demo.templates is True
    assert demo.func.__name__ == "cmd_make"
    auth = parser.parse_args(["lofi", "auth"])
    assert auth.func.__name__ == "cmd_auth"


def test_workflow_schedule_uses_templates():
    text = Path(".github/workflows/lofi-publish.yml").read_text(encoding="utf-8")
    assert "--templates" in text
    assert "use_grok" in text
    assert "YOUTUBE_REFRESH_TOKEN" in text
    assert "ELEVENLABS_API_KEY" in text


def test_refresh_request_shape():
    from x_automation.lofi.youtube import refresh_access_token

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        assert "grant_type=refresh_token" in body
        assert "refresh_token=refresh" in body
        return httpx.Response(200, json={"access_token": "ya29.access"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert (
            refresh_access_token(
                client_id="cid",
                client_secret="sec",
                refresh_token="refresh",
                http=http,
            )
            == "ya29.access"
        )


def _tone(path: Path, seconds: float = 1.0, rate: int = 8000) -> None:
    import math
    import struct

    count = int(seconds * rate)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        frames = bytearray()
        for index in range(count):
            sample = 0.2 * math.sin(2 * math.pi * 220 * index / rate)
            frames += struct.pack("<h", int(sample * 20000))
        handle.writeframes(frames)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_demo_renders_a_short_video(tmp_path: Path):
    result = run_make(demo=True, output_dir=tmp_path)
    assert result.demo is True
    assert result.uploaded is False
    assert result.video is not None and result.video.exists()
    assert result.short is not None and result.thumbnail is not None
    assert result.thumbnail.read_bytes().startswith(b"\xff\xd8")
    duration = media_duration(result.video)
    assert 1 < duration < 10
    probe = __import__("subprocess").run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0",
            str(result.short),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    width, height = (int(part) for part in probe.stdout.strip().split(","))
    assert height > width
    assert duration < 60


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_long_song_loops_a_short_plate(tmp_path: Path):
    tone = tmp_path / "tone.wav"
    _tone(tone, seconds=3)
    image = Path("assets/lofi/scene.png")
    output = tmp_path / "video.mp4"
    assemble_video(
        audio=tone,
        output=output,
        work=tmp_path / "work",
        image=image,
        video=None,
        width=160,
        height=90,
        fps=8,
        preset="ultrafast",
        plate_seconds=1,
    )
    duration = media_duration(output)
    assert 2.4 < duration < 3.6
