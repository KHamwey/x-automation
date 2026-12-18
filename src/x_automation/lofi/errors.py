"""Errors for the lofi channel."""

from __future__ import annotations


class LofiError(RuntimeError):
    """A local or API failure the CLI should print and exit on."""


class YouTubeAuthError(LofiError):
    """The YouTube refresh token is missing or was rejected."""

    def banner(self) -> str:
        return (
            "YOUTUBE AUTH FAILURE\n"
            f"{self}\n"
            "On your machine run: python -m x_automation.cli lofi auth\n"
            "Then update the GitHub secrets (do not commit the token file):\n"
            "  gh secret set YOUTUBE_CLIENT_ID\n"
            "  gh secret set YOUTUBE_CLIENT_SECRET\n"
            "  gh secret set YOUTUBE_REFRESH_TOKEN\n"
        )
