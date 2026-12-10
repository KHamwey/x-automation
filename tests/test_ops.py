"""Ops: draft expiry and pruning, seen_rss cap, X 402 handling, cron script
status file and log rotation. No network."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests
import yaml

from x_automation.ingest import _load_seen, _save_seen
from x_automation.maintenance import maintenance_settings, run_maintenance
from x_automation.publish import CREDITS_MARKER, is_credit_error, run_publish

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc)


def _iso(delta: timedelta) -> str:
    return (NOW - delta).replace(microsecond=0).isoformat()


def _draft(draft_id: str, status: str, age: timedelta, **extra: str) -> dict:
    draft = {"id": draft_id, "status": status, "category": "cnc", "created_at": _iso(age)}
    if status in ("approved", "published"):
        draft["approved_at"] = _iso(age)
    if status == "published":
        draft["published_at"] = _iso(age)
    draft.update(extra)
    return draft


class MaintenanceTests(unittest.TestCase):
    def _run(self, drafts: list[dict], **kwargs: float) -> tuple[list[dict], object]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drafts.json"
            path.write_text(json.dumps(drafts), encoding="utf-8")
            with patch("x_automation.drafts.DRAFTS_PATH", path):
                result = run_maintenance(now=NOW, **kwargs)
            return json.loads(path.read_text(encoding="utf-8")), result

    def test_old_approved_drafts_expire_and_fresh_ones_stay(self) -> None:
        drafts = [
            _draft("old", "approved", timedelta(hours=25)),
            _draft("fresh", "approved", timedelta(hours=2)),
            _draft("pending", "pending", timedelta(days=3)),
        ]
        saved, result = self._run(drafts)
        by_id = {d["id"]: d for d in saved}
        self.assertEqual(result.expired_ids, ["old"])
        self.assertEqual(by_id["old"]["status"], "expired")
        self.assertIn("expired_at", by_id["old"])
        self.assertEqual(by_id["fresh"]["status"], "approved")
        self.assertEqual(by_id["pending"]["status"], "pending")

    def test_expiry_age_is_configurable_and_zero_disables(self) -> None:
        drafts = [_draft("a", "approved", timedelta(hours=30))]
        _saved, result = self._run(drafts, approved_max_age_hours=48)
        self.assertEqual(result.expired_ids, [])
        _saved, result = self._run(drafts, approved_max_age_hours=0)
        self.assertEqual(result.expired_ids, [])

    def test_prunes_only_old_finished_drafts(self) -> None:
        drafts = [
            _draft("old-pub", "published", timedelta(days=61)),
            _draft("old-rej", "rejected", timedelta(days=90)),
            _draft("new-pub", "published", timedelta(days=10)),
            _draft("old-pending", "pending", timedelta(days=200)),
        ]
        saved, result = self._run(drafts, approved_max_age_hours=0)
        self.assertEqual(result.pruned, 2)
        self.assertEqual({d["id"] for d in saved}, {"new-pub", "old-pending"})

    def test_retention_zero_keeps_everything(self) -> None:
        drafts = [_draft("old-pub", "published", timedelta(days=400))]
        saved, result = self._run(drafts, retention_days=0)
        self.assertEqual(result.pruned, 0)
        self.assertEqual(len(saved), 1)

    def test_settings_come_from_feeds_defaults(self) -> None:
        self.assertEqual(maintenance_settings({}), (24.0, 60.0))
        config = {"defaults": {"approved_draft_max_age_hours": 6, "draft_retention_days": 0}}
        self.assertEqual(maintenance_settings(config), (6.0, 0.0))


class SeenCapTests(unittest.TestCase):
    def test_keeps_the_newest_keys_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            path.write_text(json.dumps(["a", "b", "c"]), encoding="utf-8")
            with patch("x_automation.ingest.SEEN_RSS_PATH", path):
                seen = _load_seen()
                seen.add("d")
                seen.add("b")  # already known; order unchanged
                _save_seen(seen, 3)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ["b", "c", "d"])
                _save_seen(_load_seen(), 0)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ["b", "c", "d"])


def _http_error(code: int, reason: str) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = code
    return requests.HTTPError(f"{code} Client Error: {reason} for url: https://api.x.com/2/tweets", response=response)


class CreditErrorTests(unittest.TestCase):
    def test_classification(self) -> None:
        self.assertTrue(is_credit_error(_http_error(402, "Payment Required")))
        self.assertFalse(is_credit_error(_http_error(403, "Forbidden")))
        self.assertFalse(is_credit_error(ValueError("nope")))

    def test_402_stops_the_run_and_flags_credits(self) -> None:
        drafts = [
            _draft(f"d{i}", "approved", timedelta(minutes=10 - i)) for i in range(3)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drafts_path = root / "drafts.json"
            drafts_path.write_text(json.dumps(drafts), encoding="utf-8")
            feeds_path = root / "feeds.yaml"
            feeds_path.write_text(yaml.safe_dump({"defaults": {"daily_publish_cap": 9}}), encoding="utf-8")
            calls: list[str] = []

            def fail(_client, text, _limiter):
                calls.append(text)
                raise _http_error(402, "Payment Required")

            buf = io.StringIO()
            with patch("x_automation.drafts.DRAFTS_PATH", drafts_path), patch(
                "x_automation.publish.PUBLISH_LOG_PATH", root / "log.json"
            ), patch("x_automation.ingest.FEEDS_PATH", feeds_path), patch(
                "x_automation.config.get_env", side_effect=lambda name, default=None: default
            ), patch("x_automation.publish._create_post", side_effect=fail), redirect_stdout(buf):
                result = run_publish(client=object(), execute=True)
        self.assertTrue(result.credits_exhausted)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.errors, 1)
        self.assertIn(CREDITS_MARKER, buf.getvalue())


class CronScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "scripts").mkdir()
        for name in ("autopost.sh", "rotate-log.sh"):
            shutil.copy2(ROOT / "scripts" / name, self.tmp / "scripts" / name)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_venv(self, exit_code: int) -> None:
        bin_dir = self.tmp / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        python = bin_dir / "python"
        python.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-c" ]; then exit 0; fi\n'
            f"echo fake autopost; exit {exit_code}\n",
            encoding="utf-8",
        )
        python.chmod(0o755)

    def _run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.tmp / "scripts" / "autopost.sh")],
            capture_output=True,
            text=True,
            env={**os.environ, "AUTOPOST_LOG_MAX_BYTES": "200"},
        )

    def _status(self) -> str:
        return (self.tmp / "data" / "autopost.status").read_text(encoding="utf-8")

    def test_missing_venv_fails_loudly(self) -> None:
        done = self._run()
        self.assertEqual(done.returncode, 2)
        self.assertIn("SETUP_FAILED", self._status())
        self.assertIn("SETUP FAILED", (self.tmp / "data" / "autopost.log").read_text(encoding="utf-8"))

    def test_ok_and_failure_and_credit_statuses(self) -> None:
        self._fake_venv(0)
        self.assertEqual(self._run().returncode, 0)
        self.assertTrue(self._status().rstrip().endswith(" OK"))
        (self.tmp / ".venv" / "bin" / "python").write_text(
            '#!/bin/sh\nif [ "$1" = "-c" ]; then exit 0; fi\nexit 3\n', encoding="utf-8"
        )
        self.assertEqual(self._run().returncode, 3)
        self.assertIn("X_CREDITS_EXHAUSTED", self._status())
        (self.tmp / ".venv" / "bin" / "python").write_text(
            '#!/bin/sh\nif [ "$1" = "-c" ]; then exit 0; fi\nexit 1\n', encoding="utf-8"
        )
        self.assertEqual(self._run().returncode, 1)
        self.assertIn("FAILED exit=1", self._status())

    def test_log_rotates_past_the_size_limit(self) -> None:
        self._fake_venv(0)
        data = self.tmp / "data"
        data.mkdir()
        (data / "autopost.log").write_text("x" * 500, encoding="utf-8")
        self._run()
        self.assertEqual((data / "autopost.log.1").read_text(encoding="utf-8"), "x" * 500)
        self.assertLess((data / "autopost.log").stat().st_size, 500)


class RotateLogTests(unittest.TestCase):
    def test_keeps_at_most_keep_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "x.log"
            for n in range(7):
                log.write_text(str(n) * 20, encoding="utf-8")
                subprocess.run(
                    ["bash", str(ROOT / "scripts" / "rotate-log.sh"), str(log), "10", "3"],
                    check=True,
                )
            names = sorted(p.name for p in Path(tmp).iterdir())
            self.assertEqual(names, ["x.log", "x.log.1", "x.log.2", "x.log.3"])
            self.assertEqual((Path(tmp) / "x.log.1").read_text(encoding="utf-8"), "6" * 20)


if __name__ == "__main__":
    unittest.main()
