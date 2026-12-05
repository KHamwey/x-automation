"""Optional X post after a YouTube upload.

Uses the existing text publisher. Off by default. A link post is billed by
X at the URL rate, so the $0 channel leaves this disabled. A scheduled
YouTube video is private until publishAt; the log says so.
"""

from __future__ import annotations

from x_automation.config import TOKEN_PATH, ensure_data_dir, get_env
from x_automation.lofi.errors import LofiError


def crosspost_text(title: str, url: str, limit: int = 280) -> str:
    url = url.strip()
    title = " ".join(title.split())
    joiner = "\n\n"
    room = limit - len(joiner) - len(url)
    if room < 1:
        return url[:limit]
    if len(title) > room:
        title = title[: room - 1].rstrip() + "…"
    return f"{title}{joiner}{url}"


def post_text(text: str) -> str:
    """Post text with the repo's X client. Returns the post id."""
    token_json = (get_env("X_TOKEN_JSON") or "").strip()
    if token_json and not TOKEN_PATH.exists():
        ensure_data_dir()
        TOKEN_PATH.write_text(token_json, encoding="utf-8")
        TOKEN_PATH.chmod(0o600)
    from x_automation.config import create_client
    from x_automation.publish import _create_post
    from x_automation.rate_limit import RateLimiter

    try:
        client = create_client()
    except RuntimeError as exc:
        raise LofiError(f"X cross-post skipped: {exc}") from exc
    return _create_post(client, text, RateLimiter())
