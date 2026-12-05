"""YouTube Data API v3 upload using a refresh token.

Videos are category Music (10). A scheduled upload is private until
``publishAt``. ``containsSyntheticMedia`` is set when the picture or the
music was generated.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from x_automation.config import get_env
from x_automation.lofi.config import (
    YOUTUBE_CATEGORY_MUSIC,
    YOUTUBE_TOKEN_PATH,
    YOUTUBE_UPLOAD_SCOPE,
)
from x_automation.lofi.errors import LofiError, YouTubeAuthError

TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"

_BEARER = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_REFRESH = re.compile(r"1//[0-9A-Za-z_\-]+")


def redact(text: str) -> str:
    text = _BEARER.sub("Bearer [redacted]", text)
    text = _REFRESH.sub("[redacted]", text)
    return text


def next_publish_at(
    now: datetime,
    *,
    tz_name: str,
    hour: int,
    minute: int,
    lead_minutes: int,
) -> str:
    timezone_info = ZoneInfo(tz_name)
    local_now = now.astimezone(timezone_info)
    slot = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot - local_now < timedelta(minutes=lead_minutes):
        slot += timedelta(days=1)
    return slot.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def video_body(
    *,
    title: str,
    description: str,
    tags: list[str],
    publish_at: str | None,
    synthetic: bool,
    made_for_kids: bool,
) -> dict[str, Any]:
    status: dict[str, Any] = {
        "privacyStatus": "private" if publish_at else "public",
        "selfDeclaredMadeForKids": made_for_kids,
        "containsSyntheticMedia": synthetic,
    }
    if publish_at:
        status["publishAt"] = publish_at
    return {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": YOUTUBE_CATEGORY_MUSIC,
            "defaultLanguage": "en",
        },
        "status": status,
    }


def load_saved_token() -> dict[str, Any]:
    if not YOUTUBE_TOKEN_PATH.exists():
        return {}
    data = json.loads(YOUTUBE_TOKEN_PATH.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save_token(token: dict[str, Any]) -> None:
    YOUTUBE_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    YOUTUBE_TOKEN_PATH.write_text(json.dumps(token, indent=2) + "\n", encoding="utf-8")
    YOUTUBE_TOKEN_PATH.chmod(0o600)


def credentials() -> tuple[str, str, str]:
    """Return client id, client secret, and refresh token, or raise."""
    saved = load_saved_token()
    client_id = (get_env("YOUTUBE_CLIENT_ID") or saved.get("client_id") or "").strip()
    client_secret = (get_env("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh = (get_env("YOUTUBE_REFRESH_TOKEN") or saved.get("refresh_token") or "").strip()
    missing = [
        name
        for name, value in (
            ("YOUTUBE_CLIENT_ID", client_id),
            ("YOUTUBE_CLIENT_SECRET", client_secret),
            ("YOUTUBE_REFRESH_TOKEN", refresh),
        )
        if not value
    ]
    if missing:
        raise YouTubeAuthError(
            "Missing " + ", ".join(missing) + ". Run lofi auth locally, then set the GitHub secrets."
        )
    return client_id, client_secret, refresh


def refresh_access_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    http: httpx.Client,
) -> str:
    response = http.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    if response.status_code >= 400:
        raise YouTubeAuthError(
            "YouTube rejected the refresh token "
            f"({response.status_code}): {redact(response.text[:300])}"
        )
    token = (response.json() or {}).get("access_token")
    if not token:
        raise YouTubeAuthError("YouTube token response had no access_token.")
    return str(token)


def authorization_url(*, client_id: str, redirect_uri: str, state: str) -> str:
    from urllib.parse import urlencode

    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": YOUTUBE_UPLOAD_SCOPE,
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
    )
    return f"{AUTH_URL}?{query}"


def exchange_code(
    *,
    code: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
    http: httpx.Client,
) -> dict[str, Any]:
    response = http.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    if response.status_code >= 400:
        raise YouTubeAuthError(
            f"YouTube token exchange failed ({response.status_code}): {redact(response.text[:300])}"
        )
    body = response.json()
    if not body.get("refresh_token"):
        raise YouTubeAuthError(
            "Google did not return a refresh token. Run lofi auth again and approve every prompt."
        )
    return body


def start_resumable(http: httpx.Client, access_token: str, body: dict[str, Any], size: int) -> str:
    response = http.post(
        UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(size),
        },
        json=body,
    )
    if response.status_code >= 400:
        raise LofiError(
            f"YouTube upload start failed ({response.status_code}): {redact(response.text[:400])}"
        )
    location = response.headers.get("location")
    if not location:
        raise LofiError("YouTube did not return an upload URL.")
    return location


def put_video(http: httpx.Client, location: str, path: Path, access_token: str) -> dict[str, Any]:
    data = path.read_bytes()
    response = None
    for _attempt in range(2):
        response = http.put(
            location,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(data)),
            },
            content=data,
        )
        if response.status_code not in {500, 502, 503}:
            break
    if response is None or response.status_code >= 400:
        detail = "" if response is None else redact(response.text[:400])
        code = 0 if response is None else response.status_code
        raise LofiError(f"YouTube upload failed ({code}): {detail}")
    body = response.json()
    if not isinstance(body, dict) or not body.get("id"):
        raise LofiError("YouTube upload response had no video id.")
    return body


def set_thumbnail(http: httpx.Client, access_token: str, video_id: str, thumb: Path) -> str | None:
    """Return a warning string when the thumbnail is refused, else None."""
    response = http.post(
        THUMB_URL,
        params={"videoId": video_id, "uploadType": "media"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "image/jpeg",
        },
        content=thumb.read_bytes(),
    )
    if response.status_code in {403, 400}:
        return (
            "YouTube refused the custom thumbnail "
            f"({response.status_code}). The video is still up. "
            "Custom thumbnails need a verified channel."
        )
    if response.status_code >= 400:
        return f"Thumbnail upload failed ({response.status_code}). The video is still up."
    return None
