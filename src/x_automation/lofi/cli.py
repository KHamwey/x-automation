"""``lofi make`` and ``lofi auth``.

``lofi`` is also available as ``python -m x_automation.cli lofi``.
"""

from __future__ import annotations

import argparse
import sys

from x_automation.lofi.auth_flow import run_youtube_auth
from x_automation.lofi.errors import LofiError, YouTubeAuthError
from x_automation.lofi.pipeline import run_make


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "lofi",
        help="Lofi jazz YouTube channel. Default path uses free music and stock or ffmpeg.",
    )
    nested = parser.add_subparsers(dest="lofi_command", required=True)

    make = nested.add_parser(
        "make",
        help="Render the next inbox track and upload it (or just render, with --demo or --dry-run)",
    )
    make.add_argument(
        "--demo",
        action="store_true",
        help="Render a short video from the bundled sample. No keys and no upload.",
    )
    make.add_argument(
        "--dry-run",
        action="store_true",
        help="Render and print the description. Do not upload or record state.",
    )
    make.add_argument(
        "--templates",
        action="store_true",
        help="Write the title from templates even if XAI_API_KEY is set.",
    )
    make.add_argument(
        "--songs",
        type=int,
        default=None,
        help="How many inbox tracks to stitch. Defaults to songs_per_video in lofi.yaml.",
    )
    make.set_defaults(func=cmd_make)

    auth = nested.add_parser(
        "auth",
        help="One-time local YouTube OAuth. Saves a refresh token under data/.",
    )
    auth.set_defaults(func=cmd_auth)


def cmd_make(args: argparse.Namespace) -> int:
    if args.songs is not None and args.songs < 1:
        print("Error: --songs must be at least 1.", file=sys.stderr)
        return 1
    try:
        run_make(
            demo=args.demo,
            dry_run=args.dry_run,
            templates=args.templates,
            song_limit=args.songs,
        )
        return 0
    except YouTubeAuthError as exc:
        print(exc.banner(), file=sys.stderr)
        return 2
    except LofiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def cmd_auth(_args: argparse.Namespace) -> int:
    try:
        run_youtube_auth()
        return 0
    except YouTubeAuthError as exc:
        print(exc.banner(), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    from x_automation.cli import main as root_main

    return root_main(["lofi", *argv])
