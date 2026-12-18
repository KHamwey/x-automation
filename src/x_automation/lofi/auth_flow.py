"""One-time local YouTube OAuth. Writes data/youtube_token.json.

GitHub Actions never runs this. It reads YOUTUBE_CLIENT_ID,
YOUTUBE_CLIENT_SECRET, and YOUTUBE_REFRESH_TOKEN.
"""

from __future__ import annotations

import secrets
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import httpx

from x_automation.config import get_env, load_env
from x_automation.lofi.config import YOUTUBE_REDIRECT_URI, YOUTUBE_UPLOAD_SCOPE
from x_automation.lofi.errors import YouTubeAuthError
from x_automation.lofi.youtube import authorization_url, exchange_code, save_token


def parse_callback_url(url: str) -> tuple[str, str | None]:
    query = parse_qs(urlparse(url).query)
    if "error" in query:
        description = (query.get("error_description") or query.get("error") or ["unknown"])[0]
        raise YouTubeAuthError(f"YouTube authorization failed: {description}")
    code = (query.get("code") or [None])[0]
    if not code:
        raise YouTubeAuthError(
            "That URL has no ?code= parameter. Copy the full address bar after approving the app."
        )
    state = (query.get("state") or [None])[0]
    return code, state


def run_youtube_auth() -> None:
    load_env()
    client_id = (get_env("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = (get_env("YOUTUBE_CLIENT_SECRET") or "").strip()
    redirect_uri = (get_env("YOUTUBE_REDIRECT_URI") or YOUTUBE_REDIRECT_URI).strip()
    if not client_id or not client_secret:
        raise YouTubeAuthError(
            "YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET are required in .env. "
            "Create a Web OAuth client and add the redirect URI exactly."
        )
    state = secrets.token_urlsafe(24)
    auth_url = authorization_url(client_id=client_id, redirect_uri=redirect_uri, state=state)
    print("Authorize the YouTube upload scope in your browser.")
    print(f"Scope: {YOUTUBE_UPLOAD_SCOPE}")
    print(f"Redirect URI (must match the Cloud console exactly):\n  {redirect_uri}\n")
    print(f"If the browser does not open, visit:\n{auth_url}\n")
    try:
        callback = _wait_for_callback(redirect_uri, auth_url=auth_url, timeout=300)
        print("Authorization code received.")
    except (OSError, TimeoutError) as exc:
        print(f"\nLocal callback server unavailable ({exc}).")
        print(
            "Approve the app, then paste the full callback URL "
            f"(it looks like {redirect_uri}?code=...&state=...)."
        )
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass
        callback = input("\nPaste the full callback URL here: ").strip()

    code, returned = parse_callback_url(callback)
    if returned != state:
        raise YouTubeAuthError("OAuth state did not match. Run lofi auth again.")
    with httpx.Client(timeout=30.0) as http:
        body = exchange_code(
            code=code,
            redirect_uri=redirect_uri,
            client_id=client_id,
            client_secret=client_secret,
            http=http,
        )
    save_token(
        {
            "refresh_token": body["refresh_token"],
            "client_id": client_id,
            "scope": body.get("scope") or YOUTUBE_UPLOAD_SCOPE,
            "saved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
    )
    print("\nSaved data/youtube_token.json (gitignored). The refresh token was not printed.")
    print("Set the GitHub secrets without putting the token in shell history:")
    print("  gh secret set YOUTUBE_CLIENT_ID")
    print("  gh secret set YOUTUBE_CLIENT_SECRET")
    print(
        "  python -c \"import json; print(json.load(open('data/youtube_token.json'))['refresh_token'])\" "
        "| gh secret set YOUTUBE_REFRESH_TOKEN"
    )
    print("\nWhile the OAuth consent screen is in Testing, refresh tokens expire after 7 days.")
    print("Publish the consent screen before you depend on Actions.")
    print("Do not commit data/youtube_token.json.")


def _wait_for_callback(redirect_uri: str, *, auth_url: str, timeout: float) -> str:
    parsed = urlparse(redirect_uri)
    hostname = parsed.hostname or "127.0.0.1"
    bind_host = "127.0.0.1" if hostname == "localhost" else hostname
    port = parsed.port or 80
    expected_path = parsed.path or "/"
    holder: dict[str, str | None] = {"url": None, "error": None}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib name
            request = urlparse(self.path)
            if request.path != expected_path:
                self.send_error(404)
                return
            query = parse_qs(request.query)
            if "error" in query:
                holder["error"] = (query.get("error_description") or query["error"])[0]
            elif "code" not in query:
                holder["error"] = "No authorization code in the callback."
            else:
                holder["url"] = f"{parsed.scheme}://{hostname}:{port}{self.path}"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            page = (
                "<h1>YouTube authorization failed</h1><p>Return to the terminal.</p>"
                if holder["error"]
                else "<h1>YouTube authorization complete</h1><p>You can close this tab.</p>"
            )
            self.wfile.write(page.encode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer((bind_host, port), Handler)
    server.timeout = 1
    print(f"Waiting for the callback on http://{bind_host}:{port} ...")

    def _open() -> None:
        time.sleep(0.5)
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()
    deadline = time.time() + timeout
    while holder["url"] is None and holder["error"] is None and time.time() < deadline:
        server.handle_request()
    server.server_close()
    if holder["error"]:
        raise YouTubeAuthError(str(holder["error"]))
    if not holder["url"]:
        raise TimeoutError("Timed out waiting for YouTube authorization.")
    return str(holder["url"])
