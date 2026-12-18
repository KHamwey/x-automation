"""ffmpeg render: still motion, a looped clip, a thumbnail, and a vertical short.

Long videos are a finite concat plus ``-t``. ``-stream_loop -1`` without a
hard stop buffered until the machine ran out of memory, so it is not used.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import wave
from pathlib import Path

from x_automation.lofi.errors import LofiError

_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)


def even(value: int) -> int:
    value = max(2, int(value))
    return value if value % 2 == 0 else value - 1


def find_font() -> str | None:
    for candidate in _FONTS:
        if Path(candidate).exists():
            return candidate
    return None


def escape_drawtext(text: str) -> str:
    cleaned = text.replace("\\", "").replace(":", " ").replace("'", "").replace("%", "")
    return " ".join(cleaned.split())


def media_duration(path: Path) -> float:
    if path.suffix.lower() == ".wav":
        with wave.open(str(path)) as handle:
            rate = handle.getframerate() or 1
            return handle.getnframes() / float(rate)
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise LofiError("ffprobe is not installed. Install ffmpeg and try again.")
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
    if result.returncode != 0:
        tail = (result.stderr or "").strip()[-400:]
        raise LofiError(f"Could not read the length of {path.name}. {tail}")
    try:
        return float((result.stdout or "").strip())
    except ValueError as exc:
        raise LofiError(f"Could not read the length of {path.name}.") from exc


def run_ffmpeg(args: list[str]) -> None:
    if shutil.which(args[0]) is None:
        raise LofiError(f"{args[0]} is not installed. Install ffmpeg and try again.")
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        tail = ((result.stderr or "") + (result.stdout or "")).strip()[-1200:]
        raise LofiError(f"ffmpeg failed ({result.returncode}): {tail}")


def still_filter(width: int, height: int, frames: int, fps: int, seconds: float) -> str:
    width, height = even(width), even(height)
    src_w = even(int(width * 1.25))
    src_h = even(int(height * 1.25))
    rain_w = even(max(80, width // 4))
    rain_h = even(max(45, height // 4))
    frames = max(1, frames)
    zoom = f"1.0+0.10*on/{frames}"
    pan_x = f"max(0,min(iw-iw/zoom,(iw-iw/zoom)*(0.35+0.3*sin(on/{frames}*PI))))"
    pan_y = f"max(0,min(ih-ih/zoom,(ih-ih/zoom)*(0.40+0.15*cos(on/{frames}*PI))))"
    return (
        f"[0:v]scale={src_w}:{src_h},"
        f"zoompan=z='{zoom}':x='{pan_x}':y='{pan_y}':d={frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p[base];"
        f"color=c=black:s={rain_w}x{rain_h}:r={fps}:d={seconds:.3f},format=yuv420p,"
        "geq=lum='if(lt(random(1),0.04),235,0)':cb=128:cr=128,"
        f"scale={width}:{height}:flags=neighbor,format=yuv420p[drops];"
        "[base][drops]blend=all_mode=screen:all_opacity=0.4,"
        "hue=b='0.04*sin(2*PI*t/3)',noise=alls=4:allf=t,format=yuv420p[v]"
    )


def still_command(
    image: Path,
    output: Path,
    *,
    audio: Path | None,
    width: int,
    height: int,
    fps: int,
    seconds: float,
    preset: str,
) -> list[str]:
    frames = max(1, int(round(seconds * fps)))
    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(image),
    ]
    if audio is not None:
        command.extend(["-i", str(audio)])
    command.extend(
        [
            "-filter_complex",
            still_filter(width, height, frames, fps, seconds),
            "-map",
            "[v]",
        ]
    )
    if audio is not None:
        command.extend(["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        command.append("-an")
    command.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    return command


def pingpong_command(source: Path, dest: Path, preset: str) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-filter_complex",
        "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0[v]",
        "-map",
        "[v]",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-pix_fmt",
        "yuv420p",
        str(dest),
    ]


def seamless_command(source: Path, dest: Path, duration: float, preset: str, fade: float = 0.4) -> list[str]:
    tail = max(0.2, duration - fade)
    offset = max(0.0, tail - fade)
    graph = (
        f"[0:v]split[v1][v2];"
        f"[v1]trim=0:{fade:.3f},setpts=PTS-STARTPTS[head];"
        f"[v2]trim={fade:.3f},setpts=PTS-STARTPTS[tail];"
        f"[tail][head]xfade=transition=fade:duration={fade:.3f}:offset={offset:.3f}[v]"
    )
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-filter_complex",
        graph,
        "-map",
        "[v]",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-pix_fmt",
        "yuv420p",
        str(dest),
    ]


def concat_command(
    list_file: Path,
    audio: Path,
    output: Path,
    *,
    duration: float,
    width: int,
    height: int,
    fps: int,
    preset: str,
) -> list[str]:
    width, height = even(width), even(height)
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps={fps},format=yuv420p"
    )
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-i",
        str(audio),
        "-t",
        f"{duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output),
    ]


def write_concat_list(video: Path, repeats: int, dest: Path) -> None:
    escaped = video.resolve().as_posix().replace("'", "'\\''")
    dest.write_text("".join(f"file '{escaped}'\n" for _ in range(max(1, repeats))), encoding="utf-8")


def short_command(
    source: Path,
    dest: Path,
    *,
    seconds: float,
    width: int,
    height: int,
    preset: str,
) -> list[str]:
    width, height = even(width), even(height)
    seconds = min(59.0, max(1.0, seconds))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},format=yuv420p"
    )
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-t",
        f"{seconds:.3f}",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(dest),
    ]


def thumbnail_command(
    source: Path,
    dest: Path,
    *,
    width: int,
    height: int,
    title: str,
    font: str | None,
    still: bool,
) -> list[str]:
    width, height = even(width), even(height)
    vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
    if font and title.strip():
        safe = escape_drawtext(title)[:80]
        size = max(18, width // 22)
        vf += (
            f",drawtext=fontfile={font}:text='{safe}':fontsize={size}:"
            "fontcolor=white:x=(w-text_w)/2:y=h-th-24:borderw=2:bordercolor=black@0.55"
        )
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if not still:
        command.extend(["-ss", "0.4"])
    command.extend(["-i", str(source), "-frames:v", "1", "-vf", vf, str(dest)])
    return command


def mix_command(inputs: list[Path], dest: Path, crossfade: float) -> list[str]:
    if len(inputs) < 2:
        raise LofiError("A mix needs at least two tracks.")
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for path in inputs:
        command.extend(["-i", str(path)])
    fade = max(0.1, crossfade)
    parts: list[str] = []
    current = "[0:a]"
    for index in range(1, len(inputs)):
        output = "[a]" if index == len(inputs) - 1 else f"[a{index}]"
        parts.append(f"{current}[{index}:a]acrossfade=d={fade:.3f}:c1=tri:c2=tri{output}")
        current = output
    command.extend(
        [
            "-filter_complex",
            ";".join(parts),
            "-map",
            "[a]",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ]
    )
    return command


def safe_crossfade(requested: float, durations: list[float]) -> float:
    if not durations:
        return 0.0
    shortest = min(durations)
    return max(0.0, min(requested, shortest * 0.25))


def assemble_video(
    *,
    audio: Path,
    output: Path,
    work: Path,
    image: Path | None,
    video: Path | None,
    width: int,
    height: int,
    fps: int,
    preset: str,
    plate_seconds: float,
) -> float:
    """Write the horizontal video and return the audio duration in seconds."""
    work.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    duration = media_duration(audio)
    if duration <= 0:
        raise LofiError(f"{audio.name} has no duration.")
    if video is not None:
        source = _try_seamless(video, work, preset)
        _loop_over_audio(
            source,
            audio,
            output,
            duration=duration,
            width=width,
            height=height,
            fps=fps,
            preset=preset,
            work=work,
        )
        return duration
    if image is None:
        raise LofiError("A scene image or video is required.")
    if duration <= plate_seconds + 0.4:
        run_ffmpeg(
            still_command(
                image,
                output,
                audio=audio,
                width=width,
                height=height,
                fps=fps,
                seconds=duration,
                preset=preset,
            )
        )
        return duration
    plate = work / "plate.mp4"
    run_ffmpeg(
        still_command(
            image,
            plate,
            audio=None,
            width=width,
            height=height,
            fps=fps,
            seconds=plate_seconds,
            preset=preset,
        )
    )
    looped = work / "loop.mp4"
    run_ffmpeg(pingpong_command(plate, looped, preset))
    _loop_over_audio(
        looped,
        audio,
        output,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        preset=preset,
        work=work,
    )
    return duration


def _try_seamless(video: Path, work: Path, preset: str) -> Path:
    try:
        duration = media_duration(video)
    except LofiError:
        return video
    if duration < 2:
        return video
    dest = work / "seamless.mp4"
    try:
        run_ffmpeg(seamless_command(video, dest, duration, preset))
    except LofiError:
        return video
    return dest


def _loop_over_audio(
    video: Path,
    audio: Path,
    output: Path,
    *,
    duration: float,
    width: int,
    height: int,
    fps: int,
    preset: str,
    work: Path,
) -> None:
    clip = media_duration(video)
    if clip <= 0:
        raise LofiError(f"{video.name} has no duration.")
    repeats = max(1, math.ceil((duration + 0.25) / clip))
    list_file = work / "concat.txt"
    write_concat_list(video, repeats, list_file)
    run_ffmpeg(
        concat_command(
            list_file,
            audio,
            output,
            duration=duration,
            width=width,
            height=height,
            fps=fps,
            preset=preset,
        )
    )


def write_thumbnail(
    source: Path,
    dest: Path,
    *,
    width: int,
    height: int,
    title: str,
    still: bool,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    font = find_font()
    command = thumbnail_command(
        source,
        dest,
        width=width,
        height=height,
        title=title,
        font=font,
        still=still,
    )
    try:
        run_ffmpeg(command)
    except LofiError:
        if font is None:
            raise
        run_ffmpeg(
            thumbnail_command(
                source,
                dest,
                width=width,
                height=height,
                title="",
                font=None,
                still=still,
            )
        )


def write_short(
    source: Path,
    dest: Path,
    *,
    seconds: float,
    width: int,
    height: int,
    preset: str,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        short_command(
            source,
            dest,
            seconds=seconds,
            width=width,
            height=height,
            preset=preset,
        )
    )
