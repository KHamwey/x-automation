"""kwade's LinkedIn dispatcher: repo slug, log line, nonzero on failure."""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "linkedin-dispatch.sh"

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ", re.M)


def _slug(url: str) -> str:
    completed = subprocess.run(
        ["bash", "-c", 'source "$1"; repo_slug_from_url "$2"', "bash", str(SCRIPT), url],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/khamwey/x-automation.git", "khamwey/x-automation"),
        ("https://github.com/khamwey/x-automation/", "khamwey/x-automation"),
        (
            "https://x-access-token:secret@github.com/khamwey/x-automation",
            "khamwey/x-automation",
        ),
        ("git@github.com:khamwey/x-automation.git", "khamwey/x-automation"),
        ("ssh://git@github.com/khamwey/x-automation.git", "khamwey/x-automation"),
    ],
)
def test_repo_slug_drops_userinfo(url, expected):
    assert _slug(url) == expected
    assert "secret" not in _slug(url)
    assert "@" not in _slug(url)


def _origin_userinfo() -> str:
    origin = subprocess.check_output(
        ["git", "remote", "get-url", "origin"], cwd=ROOT, text=True
    ).strip()
    if "://" not in origin or "@" not in origin.split("://", 1)[1]:
        return ""
    return origin.split("://", 1)[1].split("@", 1)[0]


def _run_dispatch(tmp_path: Path, gh_body: str, *, exit_code: str = "0") -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(gh_body, encoding="utf-8")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    log_file = tmp_path / "linkedin-dispatch.log"
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["LINKEDIN_DISPATCH_LOG"] = str(log_file)
    env["GH_ARGS_FILE"] = str(tmp_path / "gh-args")
    env["GH_EXIT"] = exit_code
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def test_dispatch_logs_success_and_targets_origin(tmp_path):
    result = _run_dispatch(
        tmp_path,
        "#!/bin/sh\nprintf '%s\\n' \"$*\" > \"$GH_ARGS_FILE\"\n"
        "echo 'https://github.com/khamwey/x-automation/actions/runs/1'\n"
        "exit \"${GH_EXIT:-0}\"\n",
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "linkedin-dispatch.log").read_text(encoding="utf-8")
    assert TIMESTAMP.search(log)
    assert "dispatched linkedin-autopost.yml dry_run=false repo=" in log
    args = (tmp_path / "gh-args").read_text(encoding="utf-8")
    assert "workflow run linkedin-autopost.yml -f dry_run=false -R " in args
    origin = subprocess.check_output(
        ["git", "remote", "get-url", "origin"], cwd=ROOT, text=True
    ).strip()
    slug = _slug(origin)
    assert slug in args
    assert slug in log
    assert "/" in slug and slug.count("/") == 1
    userinfo = _origin_userinfo()
    if userinfo:
        assert userinfo not in args
        assert userinfo not in log
        assert userinfo not in result.stdout
        assert userinfo not in result.stderr


def test_dispatch_exits_nonzero_and_logs_failure(tmp_path):
    result = _run_dispatch(
        tmp_path,
        "#!/bin/sh\nprintf '%s\\n' \"$*\" > \"$GH_ARGS_FILE\"\n"
        "echo 'workflow dispatch failed' >&2\n"
        "exit \"${GH_EXIT:-1}\"\n",
        exit_code="1",
    )
    assert result.returncode == 1
    log = (tmp_path / "linkedin-dispatch.log").read_text(encoding="utf-8")
    assert TIMESTAMP.search(log)
    assert "dispatch failed" in log
    assert "exit=1" in log
    assert "workflow dispatch failed" in log
