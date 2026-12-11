"""Local inbox plus optional Drive or S3 pull.

Audio stays out of git. Sidecars (``.txt``, ``.yaml``) and ``ledger.yaml``
are downloaded next to the cached audio so credits travel with the file.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import httpx

from x_automation.config import get_env
from x_automation.lofi.config import AUDIO_EXTENSIONS, Settings
from x_automation.lofi.drive import download_file, list_folder, load_service_account, access_token
from x_automation.lofi.errors import LofiError
from x_automation.lofi.s3 import list_is_truncated, object_url, parse_list_objects, signed_get_headers

_SIDECAR_SUFFIXES = {".txt", ".yaml", ".yml"}


@dataclass(frozen=True)
class Song:
    path: Path
    key: str
    origin: str


def is_audio_name(name: str) -> bool:
    return Path(name).suffix.lower() in AUDIO_EXTENSIONS


def file_key(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def list_local(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    files = [
        path
        for path in directory.iterdir()
        if path.is_file() and is_audio_name(path.name) and not path.name.startswith(".")
    ]
    return sorted(files, key=lambda path: path.name.lower())


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def pull_drive(cache: Path, http: httpx.Client) -> list[Path]:
    folder_id = (get_env("LOFI_DRIVE_FOLDER_ID") or "").strip()
    if not folder_id:
        raise LofiError("LOFI_DRIVE_FOLDER_ID is required when the inbox is drive.")
    info = load_service_account()
    token = access_token(info, http)
    files = list_folder(folder_id, token, http)
    by_name = {item.name: item for item in files}
    audio = [item for item in files if is_audio_name(item.name)]
    saved: list[Path] = []
    for item in audio:
        dest = cache / item.name
        if not dest.exists() or dest.stat().st_size != item.size:
            _write(dest, download_file(item.file_id, token, http))
        stem = Path(item.name).stem
        for suffix in _SIDECAR_SUFFIXES:
            sidecar = by_name.get(stem + suffix)
            if sidecar:
                side_path = cache / sidecar.name
                _write(side_path, download_file(sidecar.file_id, token, http))
        saved.append(dest)
    ledger = by_name.get("ledger.yaml")
    if ledger:
        _write(cache / "ledger.yaml", download_file(ledger.file_id, token, http))
    return sorted(saved, key=lambda path: path.name.lower())


def _s3_settings() -> tuple[str, str, str, str, str]:
    endpoint = (get_env("LOFI_S3_ENDPOINT") or "").strip()
    bucket = (get_env("LOFI_S3_BUCKET") or "").strip()
    region = (get_env("LOFI_S3_REGION") or "us-east-1").strip()
    access = (get_env("LOFI_S3_ACCESS_KEY_ID") or "").strip()
    secret = (get_env("LOFI_S3_SECRET_ACCESS_KEY") or "").strip()
    missing = [
        name
        for name, value in (
            ("LOFI_S3_ENDPOINT", endpoint),
            ("LOFI_S3_BUCKET", bucket),
            ("LOFI_S3_ACCESS_KEY_ID", access),
            ("LOFI_S3_SECRET_ACCESS_KEY", secret),
        )
        if not value
    ]
    if missing:
        raise LofiError("Missing " + ", ".join(missing) + " for the S3 inbox.")
    return endpoint, bucket, region, access, secret


def _s3_get(url: str, access: str, secret: str, region: str, http: httpx.Client) -> httpx.Response:
    headers = signed_get_headers(url=url, access_key=access, secret_key=secret, region=region)
    response = http.get(url, headers=headers)
    if response.status_code >= 400:
        raise LofiError(f"S3 request failed ({response.status_code}) for {url.split('?', 1)[0]}.")
    return response


def pull_s3(cache: Path, http: httpx.Client) -> list[Path]:
    endpoint, bucket, region, access, secret = _s3_settings()
    prefix = (get_env("LOFI_S3_PREFIX") or "").strip()
    objects: list[tuple[str, int]] = []
    token: str | None = None
    while True:
        query = [("list-type", "2"), ("prefix", prefix)]
        if token:
            query.append(("continuation-token", token))
        url = object_url(endpoint, bucket, "", query)
        # object_url with empty key uses /bucket. ListObjects wants /bucket?query.
        response = _s3_get(url, access, secret, region, http)
        body = response.text
        objects.extend(parse_list_objects(body))
        token = list_is_truncated(body)
        if not token:
            break
    by_name = {Path(key).name: (key, size) for key, size in objects}
    saved: list[Path] = []
    for name, (key, size) in sorted(by_name.items()):
        if not is_audio_name(name):
            continue
        dest = cache / name
        if not dest.exists() or (size and dest.stat().st_size != size):
            url = object_url(endpoint, bucket, key)
            downloaded = _s3_get(url, access, secret, region, http)
            _write(dest, downloaded.content)
        stem = Path(name).stem
        for suffix in (*_SIDECAR_SUFFIXES,):
            side = by_name.get(stem + suffix)
            if side:
                side_url = object_url(endpoint, bucket, side[0])
                _write(cache / (stem + suffix), _s3_get(side_url, access, secret, region, http).content)
        saved.append(dest)
    ledger = by_name.get("ledger.yaml")
    if ledger:
        ledger_url = object_url(endpoint, bucket, ledger[0])
        _write(cache / "ledger.yaml", _s3_get(ledger_url, access, secret, region, http).content)
    return saved


def collect_songs(settings: Settings, http: httpx.Client | None = None) -> tuple[list[Song], Path | None]:
    """Return songs and the directory that may hold a downloaded ledger."""
    if settings.inbox == "local":
        paths = list_local(settings.inbox_dir)
        cache = None
    else:
        cache = settings.work_dir / "inbox"
        cache.mkdir(parents=True, exist_ok=True)
        owns = http is None
        client = http or httpx.Client(timeout=120.0, follow_redirects=True)
        try:
            if settings.inbox == "drive":
                paths = pull_drive(cache, client)
            elif settings.inbox == "s3":
                paths = pull_s3(cache, client)
            else:
                raise LofiError(f"Unknown inbox {settings.inbox!r}.")
        finally:
            if owns:
                client.close()
    songs = [Song(path=path, key=file_key(path), origin=settings.inbox) for path in paths]
    return songs, cache
