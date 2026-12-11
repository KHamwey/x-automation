"""One command: inbox track to a rendered video, then an optional upload.

The default run does not call a paid API. Titles use Grok only when
XAI_API_KEY is set and text_provider is auto or grok. Scenes use free stock
or ffmpeg. ElevenLabs runs only when generate_music is true.
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import httpx

from x_automation.config import get_env
from x_automation.lofi.config import Settings, load_prompts, load_settings
from x_automation.lofi.crosspost import crosspost_text, post_text
from x_automation.lofi.errors import LofiError
from x_automation.lofi.imagine import generate_image, generate_loop
from x_automation.lofi.inbox import Song, collect_songs, file_key
from x_automation.lofi.ledger import (
    TrackCredit,
    load_ledger,
    resolve_credit,
    sample_credit,
    upload_blocker,
    warnings_for,
)
from x_automation.lofi.motion import (
    assemble_video,
    mix_command,
    run_ffmpeg,
    safe_crossfade,
    write_short,
    write_thumbnail,
)
from x_automation.lofi.music import builtin_prompt, compose, should_generate
from x_automation.lofi.state import known_keys, load_state, recent_titles, save_state, used_stock_ids
from x_automation.lofi.stock import (
    StockClip,
    choose_clip,
    download_clip,
    search_pexels,
    search_pixabay,
    stock_keys,
)
from x_automation.lofi.text import (
    Metadata,
    compose_description,
    metadata_from_model,
    render_prompt,
    template_metadata,
)
from x_automation.lofi.vibe import audio_stats, infer_vibe, scene_prompt, stock_query
from x_automation.lofi.youtube import (
    credentials,
    next_publish_at,
    put_video,
    refresh_access_token,
    set_thumbnail,
    start_resumable,
    video_body,
)

_EMPTY = """Inbox is empty, so nothing was uploaded.
Download a track you have the rights to and drop it in inbox/lofi/ (or the cloud folder):
  - YouTube Studio, Creator Music, filter to the No-cost license
  - YouTube Studio, Audio Library
  - Pixabay Music
  - a track you exported from BandLab
Add a ledger row in inbox/lofi/ledger.yaml with license set to no_cost, pixabay, or own.
When the catalog shows a credit line, put it in the credit column or in a .txt file next to the audio.
A rev_share Creator Music track is allowed, and the log will warn you.
"""


@dataclass
class SceneAsset:
    provider: str
    kind: str
    path: Path
    credit: str = ""
    stock_id: str = ""


@dataclass
class MakeResult:
    title: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()
    video: Path | None = None
    short: Path | None = None
    thumbnail: Path | None = None
    video_id: str | None = None
    url: str | None = None
    publish_at: str | None = None
    skipped: str | None = None
    warnings: list[str] = field(default_factory=list)
    uploaded: bool = False
    dry_run: bool = False
    demo: bool = False


def _note(result: MakeResult, message: str) -> None:
    result.warnings.append(message)
    print(message, file=sys.stderr)


def _want_grok(settings: Settings, templates: bool) -> bool:
    if templates or settings.text_provider == "template":
        return False
    key = (get_env("XAI_API_KEY") or "").strip()
    if settings.text_provider == "grok":
        return True
    return bool(key)


def _group_key(songs: list[Song]) -> str:
    if len(songs) == 1:
        return songs[0].key
    digest = hashlib.sha256()
    for song in songs:
        digest.update(song.key.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _take_new(songs: list[Song], state: dict, limit: int) -> list[Song]:
    known = known_keys(state)
    fresh = [song for song in songs if song.key not in known]
    return fresh[: max(1, limit)]


def _generated_credit(path: Path) -> TrackCredit:
    return TrackCredit(
        file=path.name,
        source="elevenlabs",
        license="elevenlabs",
        credit="Instrumental generated with ElevenLabs.",
        title=path.stem,
        author="ElevenLabs",
        url="",
        tags=("piano", "night"),
        raw_license="elevenlabs",
    )


def _maybe_generate(settings: Settings, http: httpx.Client) -> tuple[Song, TrackCredit] | None:
    api_key = (get_env("ELEVENLABS_API_KEY") or "").strip()
    if not should_generate(enabled=settings.generate_music, inbox_empty=True, api_key=api_key):
        return None
    print("WARNING: generate_music is on. This request spends ElevenLabs credits.", file=sys.stderr)
    dest = settings.work_dir / "generated" / "elevenlabs-instrumental.mp3"
    prompt = builtin_prompt(datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    compose(
        prompt=prompt,
        seconds=settings.music_seconds,
        model=settings.music_model,
        api_key=api_key,
        dest=dest,
        http=http,
    )
    song = Song(path=dest, key=file_key(dest), origin="elevenlabs")
    return song, _generated_credit(dest)


def _grok_metadata(vibe, seed: str, recent: list[str], http: httpx.Client) -> Metadata | None:
    from x_automation.lofi.grok_client import complete

    prompts = load_prompts()
    styles = prompts.get("styles") or {}
    block = styles.get("metadata") if isinstance(styles, dict) else None
    if not isinstance(block, dict):
        return None
    angles = prompts.get("angles") or []
    angle = str(angles[len(recent) % len(angles)]) if angles else ""
    variables = {
        "summary": vibe.summary(),
        "tokens": ", ".join(vibe.tokens) or "night",
        "energy": vibe.energy,
        "recent": "\n".join(f"- {title}" for title in recent) or "(none)",
        "angle": angle,
    }
    system = render_prompt(str(block.get("system") or ""), variables).strip()
    user = render_prompt(str(block.get("user") or ""), variables).strip()
    if not system or not user:
        return None
    raw = complete(
        system=system,
        user=user,
        temperature=float(block.get("temperature", 0.9)),
        max_tokens=int(block.get("max_tokens", 700)),
        http_client=http,
    )
    return metadata_from_model(raw, vibe, seed, recent)


def _find_stock(
    query: str,
    settings: Settings,
    used: set[str],
    seed: str,
    http: httpx.Client,
) -> StockClip | None:
    keys = stock_keys()
    for provider in settings.stock_order:
        api_key = keys.get(provider) or ""
        if not api_key:
            continue
        try:
            if provider == "pixabay":
                clips = search_pixabay(query, api_key, http)
            elif provider == "pexels":
                clips = search_pexels(query, api_key, http)
            else:
                continue
        except LofiError as exc:
            print(f"WARNING: {exc}", file=sys.stderr)
            continue
        fresh = [clip for clip in clips if f"{clip.provider}:{clip.clip_id}" not in used]
        chosen = choose_clip(fresh or clips, seed, set())
        if chosen:
            return chosen
    return None


def _resolve_scene(
    settings: Settings,
    *,
    query: str,
    image_prompt: str,
    motion_prompt: str,
    seed: str,
    used: set[str],
    work: Path,
    http: httpx.Client,
    result: MakeResult,
) -> SceneAsset:
    bundled = settings.samples_dir / "scene.png"
    requested = settings.scene_provider
    if requested in {"xai_image", "xai_video"}:
        image_path = work / "xai-scene.png"
        try:
            generate_image(
                image_prompt,
                model=settings.image_model,
                aspect_ratio=settings.image_aspect_ratio,
                resolution=settings.image_resolution,
                quality=settings.image_quality,
                dest=image_path,
                http=http,
            )
            if requested == "xai_video":
                try:
                    video_path = work / "xai-loop.mp4"
                    generate_loop(
                        image_path,
                        motion_prompt,
                        model=settings.video_model,
                        seconds=settings.video_seconds,
                        resolution=settings.video_resolution,
                        dest=video_path,
                        http=http,
                    )
                    return SceneAsset("xai_video", "video", video_path)
                except (LofiError, httpx.HTTPError, RuntimeError) as exc:
                    _note(result, f"WARNING: xAI video failed ({exc}). Using ffmpeg motion on the still.")
            return SceneAsset("xai_image", "image", image_path)
        except (LofiError, httpx.HTTPError, RuntimeError) as exc:
            _note(result, f"WARNING: xAI image failed ({exc}). Falling back to a free scene.")

    if requested == "stock" or requested in {"xai_image", "xai_video"}:
        keys = stock_keys()
        if not any(keys.get(name) for name in settings.stock_order):
            _note(
                result,
                "WARNING: No PIXABAY_API_KEY or PEXELS_API_KEY. "
                "Using ffmpeg motion on the bundled still. A Pixabay key is free.",
            )
        else:
            clip = _find_stock(query, settings, used, seed, http)
            if clip:
                dest = work / f"{clip.provider}-{clip.clip_id}.mp4"
                try:
                    download_clip(clip, dest, http)
                    return SceneAsset(
                        clip.provider,
                        "video",
                        dest,
                        credit=clip.credit_line(),
                        stock_id=f"{clip.provider}:{clip.clip_id}",
                    )
                except (LofiError, httpx.HTTPError) as exc:
                    _note(result, f"WARNING: stock download failed ({exc}). Using ffmpeg motion.")
            else:
                _note(result, "WARNING: stock search returned nothing. Using ffmpeg motion.")
    if not bundled.exists():
        raise LofiError("The bundled still is missing from assets/lofi/scene.png.")
    return SceneAsset("ffmpeg", "image", bundled)


def _mix(songs: list[Song], dest: Path, crossfade: float) -> Path:
    if len(songs) == 1:
        return songs[0].path
    durations = [audio_stats(song.path).duration_seconds for song in songs]
    fade = safe_crossfade(crossfade, durations) or 0.2
    run_ffmpeg(mix_command([song.path for song in songs], dest, fade))
    return dest


def _synthetic(settings: Settings, provider: str, tracks: list[TrackCredit]) -> bool:
    mode = settings.synthetic_media
    if mode in {"true", "yes", "1"}:
        return True
    if mode in {"false", "no", "0"}:
        return False
    if provider in {"xai_image", "xai_video"}:
        return True
    return any(track.source.lower() in {"elevenlabs", "suno"} for track in tracks)


def run_make(
    *,
    demo: bool = False,
    dry_run: bool = False,
    templates: bool = False,
    song_limit: int | None = None,
    output_dir: Path | None = None,
    http_client: httpx.Client | None = None,
) -> MakeResult:
    settings = load_settings()
    result = MakeResult(dry_run=dry_run or demo, demo=demo)
    if demo:
        return _run_demo(settings, result, output_dir)

    state = load_state(settings.state_path)
    owns_http = http_client is None
    http = http_client or httpx.Client(timeout=300.0, follow_redirects=True)
    try:
        songs, cache = collect_songs(settings, http)
        limit = song_limit or settings.songs_per_video
        chosen = _take_new(songs, state, limit)
        credits: list[TrackCredit]
        if not chosen:
            generated = _maybe_generate(settings, http) if not songs else None
            if generated is None:
                if songs:
                    result.skipped = "no-new-tracks"
                    print("Every inbox track is already in state/lofi_uploads.json. Nothing to upload.")
                else:
                    result.skipped = "empty"
                    print(_EMPTY)
                return result
            song, credit = generated
            chosen = [song]
            credits = [credit]
        else:
            rows = load_ledger(settings.ledger_path)
            if cache is not None:
                rows.extend(load_ledger(cache / "ledger.yaml"))
            credits = [resolve_credit(song.path, rows) for song in chosen]

        for track in credits:
            print(
                f"Track: {track.file}  source={track.source or 'unspecified'}  "
                f"license={track.license or 'missing'}  credit={'yes' if track.credit else 'no'}"
            )
            for warning in warnings_for(track):
                _note(result, warning)

        blockers = [message for message in (upload_blocker(track) for track in credits) if message]
        if blockers and not dry_run:
            raise LofiError("Upload stopped.\n" + "\n".join(blockers))
        for message in blockers:
            _note(result, "WARNING: upload would stop. " + message)

        if not dry_run:
            credentials()

        primary = chosen[0]
        stats = audio_stats(primary.path)
        vibe = infer_vibe(primary.path, stats, credits[0].tags)
        print(
            f"Vibe: {vibe.summary()}  {stats.duration_seconds:.1f}s"
            + (f"  {stats.rms_db:.1f} dB" if stats.rms_db is not None else "")
        )
        seed = _group_key(chosen)
        recent = recent_titles(state)
        meta = template_metadata(vibe, seed, recent)
        query = stock_query(vibe)
        image_prompt = scene_prompt(vibe)
        if _want_grok(settings, templates):
            if settings.text_provider == "auto":
                print("XAI_API_KEY is set, so titles use Grok. Pass --templates to keep the free titles.")
            try:
                grok_meta = _grok_metadata(vibe, seed, recent, http)
                if grok_meta:
                    meta = grok_meta
                    if grok_meta.search_query:
                        query = grok_meta.search_query
                    if grok_meta.scene_prompt:
                        image_prompt = grok_meta.scene_prompt
            except (LofiError, httpx.HTTPError, RuntimeError) as exc:
                _note(result, f"WARNING: Grok titles failed ({exc}). Using templates.")

        out_dir = output_dir or (settings.work_dir / "out" / seed[:12])
        work = out_dir / "work"
        work.mkdir(parents=True, exist_ok=True)
        scene = _resolve_scene(
            settings,
            query=query,
            image_prompt=image_prompt,
            motion_prompt=(
                "Seamless ambient loop. Slow drift, soft rain or dust in the light, "
                "a gentle lamp flicker. No cuts, no people entering, no text. "
                "End on a frame close to the first."
            ),
            seed=seed,
            used=used_stock_ids(state),
            work=work,
            http=http,
            result=result,
        )
        print(f"Scene: {scene.provider}")
        audio = _mix(chosen, work / "mix.wav", settings.mix_crossfade_seconds)
        video_path = out_dir / "video.mp4"
        assemble_video(
            audio=audio,
            output=video_path,
            work=work,
            image=scene.path if scene.kind == "image" else None,
            video=scene.path if scene.kind == "video" else None,
            width=settings.width,
            height=settings.height,
            fps=settings.fps,
            preset=settings.preset,
            plate_seconds=settings.plate_seconds,
        )
        duration = audio_stats(audio).duration_seconds or stats.duration_seconds
        thumb = out_dir / "thumbnail.jpg"
        write_thumbnail(
            scene.path if scene.kind == "image" else video_path,
            thumb,
            width=settings.width,
            height=settings.height,
            title=meta.title,
            still=scene.kind == "image",
        )
        short = out_dir / "short.mp4"
        write_short(
            video_path,
            short,
            seconds=min(settings.short_seconds, duration, 59),
            width=settings.short_width,
            height=settings.short_height,
            preset=settings.preset,
        )
        synthetic = _synthetic(settings, scene.provider, credits)
        description = compose_description(
            meta.description,
            footer=settings.description_footer,
            synthetic_line=settings.synthetic_line if synthetic else "",
            credits=[track.credit for track in credits] + ([scene.credit] if scene.credit else []),
        )
        result.title = meta.title
        result.description = description
        result.tags = meta.tags
        result.video = video_path
        result.short = short
        result.thumbnail = thumb
        _print_package(result)

        if dry_run:
            print("Dry run. Nothing was uploaded and state was not changed.")
            return result

        publish_at = None
        if settings.schedule:
            publish_at = next_publish_at(
                datetime.now(timezone.utc),
                tz_name=settings.timezone,
                hour=settings.publish_hour,
                minute=settings.publish_minute,
                lead_minutes=settings.publish_lead_minutes,
            )
        body = video_body(
            title=meta.title,
            description=description,
            tags=list(meta.tags),
            publish_at=publish_at,
            synthetic=synthetic,
            made_for_kids=settings.made_for_kids,
        )
        client_id, client_secret, refresh = credentials()
        access = refresh_access_token(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=refresh,
            http=http,
        )
        location = start_resumable(http, access, body, video_path.stat().st_size)
        uploaded = put_video(http, location, video_path, access)
        video_id = str(uploaded["id"])
        thumb_warning = set_thumbnail(http, access, video_id, thumb)
        if thumb_warning:
            _note(result, "WARNING: " + thumb_warning)
        url = f"https://youtu.be/{video_id}"
        result.video_id = video_id
        result.url = url
        result.publish_at = publish_at
        result.uploaded = True
        entry = {
            "song_key": seed,
            "files": [song.path.name for song in chosen],
            "sources": [track.source for track in credits],
            "licenses": [track.license for track in credits],
            "credits": [track.credit for track in credits],
            "rev_share": any(track.license == "rev_share" for track in credits),
            "title": meta.title,
            "video_id": video_id,
            "url": url,
            "publish_at": publish_at,
            "uploaded_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "scene_provider": scene.provider,
            "stock_id": scene.stock_id,
            "scene_credit": scene.credit,
            "synthetic": synthetic,
        }
        state.setdefault("uploads", []).append(entry)
        save_state(state, settings.state_path)
        when = publish_at or "now (public)"
        print(f"Uploaded {video_id}  publish={when}")
        print(url)
        _maybe_crosspost(settings, result, publish_at)
        return result
    finally:
        if owns_http:
            http.close()


def _maybe_crosspost(settings: Settings, result: MakeResult, publish_at: str | None) -> None:
    if not settings.crosspost or not result.url:
        return
    if publish_at:
        print(
            f"Cross-post note: the video stays private until {publish_at}. "
            "The X post will link to it anyway because crosspost is on."
        )
    text = crosspost_text(result.title, result.url)
    print("X cross-post:\n" + text)
    try:
        post_id = post_text(text)
    except (LofiError, Exception) as exc:
        _note(result, f"WARNING: X cross-post failed ({exc}). The YouTube upload stands.")
        return
    print(f"Cross-posted to X as {post_id}.")


def _print_package(result: MakeResult) -> None:
    print(f"Title: {result.title}")
    print("Description:")
    print(result.description)
    if result.tags:
        print("Tags: " + ", ".join(result.tags))
    print(f"Video: {result.video}")
    print(f"Short: {result.short}")
    print(f"Thumbnail: {result.thumbnail}")


def _run_demo(settings: Settings, result: MakeResult, output_dir: Path | None) -> MakeResult:
    audio = settings.samples_dir / "tone.wav"
    image = settings.samples_dir / "scene.png"
    if not audio.exists() or not image.exists():
        raise LofiError("Bundled samples are missing from assets/lofi/.")
    settings = replace(
        settings,
        width=426,
        height=240,
        fps=12,
        short_width=240,
        short_height=426,
        preset="ultrafast",
        plate_seconds=30,
    )
    stats = audio_stats(audio)
    credit = sample_credit()
    vibe = infer_vibe(audio, stats, credit.tags)
    meta = template_metadata(vibe, "demo", [])
    out_dir = output_dir or (settings.work_dir / "demo")
    work = out_dir / "work"
    video_path = out_dir / "video.mp4"
    print("Lofi demo. No API keys, no upload.")
    print(f"Vibe: {vibe.summary()}  {stats.duration_seconds:.1f}s")
    assemble_video(
        audio=audio,
        output=video_path,
        work=work,
        image=image,
        video=None,
        width=settings.width,
        height=settings.height,
        fps=settings.fps,
        preset=settings.preset,
        plate_seconds=settings.plate_seconds,
    )
    thumb = out_dir / "thumbnail.jpg"
    write_thumbnail(
        image,
        thumb,
        width=settings.width,
        height=settings.height,
        title=meta.title,
        still=True,
    )
    short = out_dir / "short.mp4"
    write_short(
        video_path,
        short,
        seconds=min(59, stats.duration_seconds),
        width=settings.short_width,
        height=settings.short_height,
        preset=settings.preset,
    )
    description = compose_description(
        meta.description,
        footer="Demo render from the bundled sample. Nothing was uploaded.",
        synthetic_line="",
        credits=[],
    )
    result.title = meta.title
    result.description = description
    result.tags = meta.tags
    result.video = video_path
    result.short = short
    result.thumbnail = thumb
    _print_package(result)
    return result
