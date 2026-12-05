"""Google Drive inbox via a service account.

Share the folder with the service account email. The JSON key stays in
GOOGLE_SERVICE_ACCOUNT_JSON or a gitignored file. Signing needs the optional
``cryptography`` package (``pip install '.[lofi]'``).
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from x_automation.config import get_env
from x_automation.lofi.config import DRIVE_READONLY_SCOPE
from x_automation.lofi.errors import LofiError

TOKEN_URL = "https://oauth2.googleapis.com/token"
FILES_URL = "https://www.googleapis.com/drive/v3/files"


@dataclass(frozen=True)
class DriveFile:
    file_id: str
    name: str
    size: int


def drive_list_query(folder_id: str) -> str:
    safe = folder_id.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{safe}' in parents and trashed = false"


def load_service_account() -> dict[str, Any]:
    raw = (get_env("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    path = (get_env("GOOGLE_SERVICE_ACCOUNT_FILE") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LofiError("GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON.") from exc
    elif path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LofiError(f"Could not read the service account file {path}.") from exc
    else:
        raise LofiError(
            "Set GOOGLE_SERVICE_ACCOUNT_JSON (or GOOGLE_SERVICE_ACCOUNT_FILE) "
            "and LOFI_DRIVE_FOLDER_ID. Share the folder with the service account email."
        )
    if not isinstance(data, dict) or not data.get("client_email") or not data.get("private_key"):
        raise LofiError("The service account JSON needs client_email and private_key.")
    return data


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_claims(info: dict[str, Any], scope: str, now: int) -> dict[str, Any]:
    return {
        "iss": info["client_email"],
        "scope": scope,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }


def sign_assertion(info: dict[str, Any], scope: str, now: int) -> str:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:
        raise LofiError(
            "Google Drive inbox needs the cryptography package. "
            "Install it with: python -m pip install '.[lofi]'"
        ) from exc
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64url(json.dumps(jwt_claims(info, scope, now), separators=(",", ":")).encode())
    signing = f"{header}.{payload}".encode()
    key = serialization.load_pem_private_key(info["private_key"].encode(), password=None)
    signature = key.sign(signing, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{b64url(signature)}"


def access_token(info: dict[str, Any], http: httpx.Client, now: int | None = None) -> str:
    assertion = sign_assertion(info, DRIVE_READONLY_SCOPE, now if now is not None else int(time.time()))
    response = http.post(
        TOKEN_URL,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
    )
    if response.status_code >= 400:
        raise LofiError(f"Google token exchange failed ({response.status_code}).")
    token = (response.json() or {}).get("access_token")
    if not token:
        raise LofiError("Google token response had no access_token.")
    return str(token)


def list_folder(folder_id: str, token: str, http: httpx.Client) -> list[DriveFile]:
    files: list[DriveFile] = []
    page_token = None
    while True:
        params: dict[str, str] = {
            "q": drive_list_query(folder_id),
            "fields": "nextPageToken,files(id,name,size,mimeType)",
            "pageSize": "100",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        response = http.get(
            FILES_URL,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code >= 400:
            raise LofiError(f"Drive list failed ({response.status_code}).")
        body = response.json() or {}
        for item in body.get("files") or []:
            if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
                continue
            files.append(
                DriveFile(
                    file_id=str(item["id"]),
                    name=str(item["name"]),
                    size=int(item.get("size") or 0),
                )
            )
        page_token = body.get("nextPageToken")
        if not page_token:
            return files


def download_file(file_id: str, token: str, http: httpx.Client) -> bytes:
    response = http.get(
        f"{FILES_URL}/{file_id}",
        params={"alt": "media", "supportsAllDrives": "true"},
        headers={"Authorization": f"Bearer {token}"},
    )
    if response.status_code >= 400:
        raise LofiError(f"Drive download failed ({response.status_code}).")
    return response.content
