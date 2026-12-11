"""Per-category daily publish caps. No network."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from x_automation.ingest import configured_category_caps, get_daily_publish_cap
from x_automation.publish import published_today, run_publish

ROOT = Path(__file__).resolve().parents[1]
FEEDS_EXAMPLE = ROOT / "feeds.yaml.example"


def _env_none(name: str, default: str | None = None) -> str | None:
    return default


def _drafts(*categories: tuple[str, int]) -> list[dict]:
    """Approved drafts in the given category order, oldest first."""
    drafts = []
    stamp_index = 0
    for category, count in categories:
        for index in range(count):
            stamp = f"2026-12-07T12:{stamp_index:02d}:00+00:00"
            stamp_index += 1
            drafts.append(
                {
                    "id": f"{category}-{index}",
                    "status": "approved",
                    "category": category,
                    "text": f"{category} post {index}",
                    "approved_at": stamp,
                    "created_at": stamp,
                }
            )
    return drafts


class CapResolutionTests(unittest.TestCase):
    def test_category_key_beats_the_map_and_the_global_cap(self) -> None:
        config = {
            "defaults": {
                "daily_publish_cap": 3,
                "category_caps": {"cnc": 4, "motocross": 1},
            },
            "categories": {"motocross": {"daily_publish_cap": 2}},
        }
        with patch("x_automation.config.get_env", side_effect=_env_none):
            self.assertEqual(get_daily_publish_cap("motocross", config=config), 2)
            self.assertEqual(get_daily_publish_cap("cnc", config=config), 4)
            self.assertEqual(get_daily_publish_cap("news", config=config), 3)
            self.assertEqual(get_daily_publish_cap(config=config), 3)

    def test_env_sets_the_global_cap_and_leaves_overrides(self) -> None:
        config = {
            "defaults": {
                "daily_publish_cap": 9,
                "category_caps": {"cnc": 4},
            },
            "categories": {"motocross": {"daily_publish_cap": 2}},
        }

        def fake_env(name: str, default: str | None = None) -> str | None:
            if name == "DRAFTS_DAILY_CAP":
                return "3"
            return default

        with patch("x_automation.config.get_env", side_effect=fake_env):
            self.assertEqual(get_daily_publish_cap("news", config=config), 3)
            self.assertEqual(get_daily_publish_cap("printing3d", config=config), 3)
            self.assertEqual(get_daily_publish_cap("cnc", config=config), 4)
            self.assertEqual(get_daily_publish_cap("motocross", config=config), 2)
            self.assertEqual(get_daily_publish_cap(config=config), 3)

    def test_missing_feeds_file_uses_the_default(self) -> None:
        missing = Path(tempfile.gettempdir()) / "x-automation-no-such-feeds.yaml"
        with patch("x_automation.ingest.FEEDS_PATH", missing), patch(
            "x_automation.config.get_env", side_effect=_env_none
        ):
            self.assertEqual(get_daily_publish_cap("cnc"), 3)
            self.assertEqual(get_daily_publish_cap(), 3)
            self.assertEqual(configured_category_caps(), {})

    def test_reads_overrides_from_the_feeds_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feeds.yaml"
            path.write_text(
                yaml.safe_dump(
                    {
                        "defaults": {
                            "daily_publish_cap": 3,
                            "category_caps": {"cnc": 4},
                        },
                        "categories": {
                            "motocross": {
                                "daily_publish_cap": 2,
                                "voice": "sarcastic_sports",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch("x_automation.ingest.FEEDS_PATH", path), patch(
                "x_automation.config.get_env", side_effect=_env_none
            ):
                self.assertEqual(get_daily_publish_cap("cnc"), 4)
                self.assertEqual(get_daily_publish_cap("motocross"), 2)
                self.assertEqual(get_daily_publish_cap("drones"), 3)
                self.assertEqual(
                    configured_category_caps(),
                    {"cnc": 4, "motocross": 2},
                )

    def test_example_matches_the_cnc_niche(self) -> None:
        feeds = yaml.safe_load(FEEDS_EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(feeds["defaults"]["daily_publish_cap"], 3)
        self.assertEqual(
            feeds["defaults"]["category_caps"],
            {
                "cnc": 9,
                "comedy": 1,
                "ufo": 1,
                "drones": 1,
                "news": 0,
                "motocross": 0,
                "printing3d": 0,
            },
        )
        self.assertEqual(feeds["defaults"]["category_draft_caps"], {"cnc": 3})
        self.assertEqual(feeds["categories"]["motocross"]["voice"], "sarcastic_sports")
        self.assertEqual(feeds["categories"]["motocross"]["grok_style"], "race_brief")
        self.assertNotIn("daily_publish_cap", feeds["categories"]["motocross"])
        with patch("x_automation.config.get_env", side_effect=_env_none):
            resolved = {
                name: get_daily_publish_cap(name, config=feeds)
                for name in feeds["categories"]
            }
        self.assertEqual(
            resolved,
            {
                "news": 0,
                "comedy": 1,
                "motocross": 0,
                "printing3d": 0,
                "cnc": 9,
                "ufo": 1,
                "drones": 1,
            },
        )
        # Every per-run draft budget fits inside the run ceiling.
        self.assertGreaterEqual(
            feeds["defaults"]["max_drafts_per_fetch"],
            3 + sum(1 for name, cap in resolved.items() if cap > 0 and name != "cnc"),
        )


class PublishSelectionTests(unittest.TestCase):
    def _publish(
        self,
        drafts: list[dict],
        feeds: dict,
        log: list[dict] | None = None,
        **kwargs: object,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feeds_path = root / "feeds.yaml"
            drafts_path = root / "drafts.json"
            log_path = root / "publish_log.json"
            feeds_path.write_text(yaml.safe_dump(feeds), encoding="utf-8")
            drafts_path.write_text(json.dumps(drafts), encoding="utf-8")
            if log is not None:
                log_path.write_text(json.dumps(log), encoding="utf-8")
            buf = io.StringIO()
            with patch("x_automation.ingest.FEEDS_PATH", feeds_path), patch(
                "x_automation.config.get_env", side_effect=_env_none
            ), patch("x_automation.drafts.DRAFTS_PATH", drafts_path), patch(
                "x_automation.publish.PUBLISH_LOG_PATH", log_path
            ), redirect_stdout(buf):
                result = run_publish(client=object(), execute=False, **kwargs)
            return result, buf.getvalue()

    def test_publish_selects_four_cnc_and_two_motocross(self) -> None:
        feeds = {
            "defaults": {
                "daily_publish_cap": 3,
                "category_caps": {"cnc": 4, "motocross": 2},
            }
        }
        # Motocross is approved first. Filling it must not stop cnc at 3.
        drafts = _drafts(("motocross", 5), ("cnc", 5), ("news", 5))
        result, output = self._publish(drafts, feeds)
        self.assertEqual(result.errors, 0)
        self.assertEqual(result.published, 9)
        self.assertEqual(result.skipped_cap, 6)
        self.assertEqual(_dry_runs(output, "motocross"), 2)
        self.assertEqual(_dry_runs(output, "cnc"), 4)
        self.assertEqual(_dry_runs(output, "news"), 3)
        self.assertEqual(_skips(output, "motocross"), 3)
        self.assertIn("(2/2)", output)
        self.assertIn("(4/4)", output)
        self.assertIn("(3/3)", output)

    def test_posts_already_out_today_count_toward_the_cap(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        log = [
            {"date_utc": today, "category": "cnc", "draft_id": f"old-cnc-{i}"}
            for i in range(3)
        ] + [
            {"date_utc": today, "category": "motocross", "draft_id": f"old-mx-{i}"}
            for i in range(2)
        ]
        feeds = {
            "defaults": {"daily_publish_cap": 3},
            "categories": {
                "cnc": {"daily_publish_cap": 4},
                "motocross": {"daily_publish_cap": 2},
            },
        }
        drafts = _drafts(("cnc", 3), ("motocross", 2), ("ufo", 4))
        result, output = self._publish(drafts, feeds, log)
        self.assertEqual(_dry_runs(output, "cnc"), 1)
        self.assertEqual(_dry_runs(output, "motocross"), 0)
        self.assertEqual(_dry_runs(output, "ufo"), 3)
        self.assertEqual(result.published, 4)
        self.assertEqual(result.skipped_cap, 5)

    def test_run_override_replaces_every_category_cap(self) -> None:
        feeds = {
            "defaults": {"daily_publish_cap": 3, "category_caps": {"cnc": 4}},
        }
        result, output = self._publish(
            _drafts(("cnc", 3)),
            feeds,
            daily_cap_override=1,
        )
        self.assertEqual(result.published, 1)
        self.assertEqual(result.skipped_cap, 2)
        self.assertEqual(_dry_runs(output, "cnc"), 1)

    def test_category_cap_leaves_room_per_category(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        # Three cnc posts would fill a global cap of 3 and still leave room at 4.
        log = [
            {"date_utc": today, "category": "cnc", "draft_id": f"cnc-{i}"}
            for i in range(3)
        ] + [
            {"date_utc": today, "category": "motocross", "draft_id": f"mx-{i}"}
            for i in range(2)
        ]
        feeds = {
            "defaults": {
                "daily_publish_cap": 3,
                "category_caps": {"cnc": 4, "motocross": 2},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feeds_path = root / "feeds.yaml"
            log_path = root / "publish_log.json"
            feeds_path.write_text(yaml.safe_dump(feeds), encoding="utf-8")
            log_path.write_text(json.dumps(log), encoding="utf-8")
            with patch("x_automation.ingest.FEEDS_PATH", feeds_path), patch(
                "x_automation.publish.PUBLISH_LOG_PATH", log_path
            ), patch("x_automation.config.get_env", side_effect=_env_none):
                def has_room(category: str) -> bool:
                    return published_today(category) < get_daily_publish_cap(category)

                self.assertTrue(has_room("cnc"))
                self.assertFalse(has_room("motocross"))
                self.assertTrue(has_room("news"))


def _dry_runs(output: str, category: str) -> int:
    return sum(
        1
        for line in output.splitlines()
        if "[dry-run]" in line and f"[{category}]" in line
    )


def _skips(output: str, category: str) -> int:
    return sum(
        1
        for line in output.splitlines()
        if "[skip]" in line and f"'{category}'" in line
    )


if __name__ == "__main__":
    unittest.main()
