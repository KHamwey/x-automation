"""Per-category draft budgets and skipping capped categories in ingest. No network."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from x_automation.ingest import (
    _explicit_category_draft_cap,
    category_publish_room,
    run_ingest,
)
from x_automation.rss import FeedItem

TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _feeds(defaults: dict | None = None, categories: dict | None = None) -> dict:
    base = {"max_drafts_per_fetch": 20, "max_drafts_per_category": 1}
    base.update(defaults or {})
    cats = categories or {
        name: {"tag": "", "feeds": [{"url": f"https://example.com/{name}.xml"}]}
        for name in ("news", "cnc", "comedy")
    }
    return {"defaults": base, "categories": cats}


def _items(feed_url: str, *, max_items: int = 10) -> list[FeedItem]:
    return [
        FeedItem(
            title=f"Story {n} from {feed_url}",
            link=f"{feed_url}/{n}",
            summary="summary",
            guid=f"{feed_url}/{n}",
            feed_url=feed_url,
        )
        for n in range(12)
    ]


class _Env:
    """Temp data dir with feeds, drafts, seen and publish log patched in."""

    def __init__(self, feeds: dict, drafts: list[dict] | None = None, log: list[dict] | None = None):
        self.feeds = feeds
        self.drafts = drafts or []
        self.log = log or []

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.feeds_path = root / "feeds.yaml"
        self.drafts_path = root / "drafts.json"
        self.feeds_path.write_text(yaml.safe_dump(self.feeds), encoding="utf-8")
        self.drafts_path.write_text(json.dumps(self.drafts), encoding="utf-8")
        log_path = root / "publish_log.json"
        log_path.write_text(json.dumps(self.log), encoding="utf-8")
        self.stack = ExitStack()
        for target, value in (
            ("x_automation.ingest.SEEN_RSS_PATH", root / "seen.json"),
            ("x_automation.drafts.DRAFTS_PATH", self.drafts_path),
            ("x_automation.publish.PUBLISH_LOG_PATH", log_path),
            ("x_automation.analytics.ENGAGEMENT_PATH", root / "engagement.json"),
        ):
            self.stack.enter_context(patch(target, value))
        self.stack.enter_context(
            patch("x_automation.ingest.fetch_feed_items", side_effect=_items)
        )
        self.stack.enter_context(
            patch("x_automation.ingest.transform_item", side_effect=lambda **kw: "A joke about " + kw["title"])
        )
        self.stack.enter_context(patch("x_automation.config.get_env", return_value=None))
        return self

    def __exit__(self, *exc):
        self.stack.close()
        self._tmp.cleanup()

    def run(self):
        return run_ingest(use_grok=True, feeds_path=self.feeds_path)

    def created_by_category(self) -> dict[str, int]:
        drafts = json.loads(self.drafts_path.read_text(encoding="utf-8"))
        counts: dict[str, int] = {}
        for d in drafts:
            if d.get("status") == "pending":
                counts[d["category"]] = counts.get(d["category"], 0) + 1
        return counts


def _approved(category: str, n: int) -> list[dict]:
    return [
        {"id": f"{category}-a{i}", "status": "approved", "category": category, "text": "x"}
        for i in range(n)
    ]


def _published(category: str, n: int, date: str = TODAY) -> list[dict]:
    return [{"date_utc": date, "category": category, "draft_id": f"p{i}"} for i in range(n)]


class DraftCapResolutionTests(unittest.TestCase):
    def test_none_when_not_configured(self) -> None:
        self.assertIsNone(_explicit_category_draft_cap(_feeds(), "cnc"))

    def test_map_then_category_key_wins(self) -> None:
        config = _feeds({"category_draft_caps": {"cnc": 3}})
        self.assertEqual(_explicit_category_draft_cap(config, "cnc"), 3)
        config["categories"]["cnc"]["max_drafts_per_run"] = 2
        self.assertEqual(_explicit_category_draft_cap(config, "cnc"), 2)


class PublishRoomTests(unittest.TestCase):
    def test_cap_zero_has_no_room(self) -> None:
        with _Env(_feeds({"category_caps": {"news": 0}})) as env:
            self.assertEqual(category_publish_room("news", config=env.feeds), 0)

    def test_published_and_backlog_reduce_room(self) -> None:
        feeds = _feeds({"category_caps": {"cnc": 5}})
        with _Env(feeds, drafts=_approved("cnc", 1), log=_published("cnc", 2)) as env:
            self.assertEqual(category_publish_room("cnc", config=env.feeds), 2)

    def test_other_days_do_not_count(self) -> None:
        feeds = _feeds({"category_caps": {"cnc": 3}})
        with _Env(feeds, log=_published("cnc", 3, date="2000-01-01")) as env:
            self.assertEqual(category_publish_room("cnc", config=env.feeds), 3)


class IngestBudgetTests(unittest.TestCase):
    def test_default_is_one_draft_per_category(self) -> None:
        with _Env(_feeds()) as env:
            result = env.run()
            self.assertEqual(result.errors, 0, result.error_details)
            self.assertEqual(env.created_by_category(), {"news": 1, "cnc": 1, "comedy": 1})

    def test_explicit_draft_cap_allows_more_drafts_for_one_category(self) -> None:
        with _Env(_feeds({"category_draft_caps": {"cnc": 3}})) as env:
            env.run()
            self.assertEqual(env.created_by_category(), {"news": 1, "cnc": 3, "comedy": 1})

    def test_category_key_sets_draft_cap(self) -> None:
        feeds = _feeds()
        feeds["categories"]["cnc"]["max_drafts_per_run"] = 2
        with _Env(feeds) as env:
            env.run()
            self.assertEqual(env.created_by_category()["cnc"], 2)

    def test_fetch_cap_still_limits_the_whole_run(self) -> None:
        feeds = _feeds({"category_draft_caps": {"cnc": 3}, "max_drafts_per_fetch": 2})
        with _Env(feeds) as env:
            env.run()
            # The run stops at max_drafts_per_fetch even though cnc may make 3.
            self.assertEqual(sum(env.created_by_category().values()), 2)


class IngestSkipCappedTests(unittest.TestCase):
    def test_cap_zero_category_creates_no_drafts(self) -> None:
        with _Env(_feeds({"category_caps": {"news": 0}})) as env:
            result = env.run()
            self.assertNotIn("news", env.created_by_category())
            self.assertEqual(result.skipped_capped, 1)

    def test_category_that_hit_its_cap_today_creates_no_drafts(self) -> None:
        feeds = _feeds({"category_caps": {"comedy": 1}})
        with _Env(feeds, log=_published("comedy", 1)) as env:
            result = env.run()
            self.assertNotIn("comedy", env.created_by_category())
            self.assertEqual(result.skipped_capped, 1)

    def test_approved_backlog_covering_remaining_slots_creates_no_drafts(self) -> None:
        feeds = _feeds({"category_caps": {"comedy": 2}})
        with _Env(feeds, drafts=_approved("comedy", 1), log=_published("comedy", 1)) as env:
            env.run()
            self.assertNotIn("comedy", env.created_by_category())

    def test_draft_budget_is_trimmed_to_remaining_room(self) -> None:
        feeds = _feeds({"category_caps": {"cnc": 9}, "category_draft_caps": {"cnc": 3}})
        with _Env(feeds, log=_published("cnc", 7)) as env:
            env.run()
            self.assertEqual(env.created_by_category()["cnc"], 2)

    def test_cnc_can_get_three_drafts_while_paused_categories_are_skipped(self) -> None:
        feeds = _feeds(
            {
                "category_caps": {"cnc": 9, "news": 0, "comedy": 1},
                "category_draft_caps": {"cnc": 3},
                "max_drafts_per_fetch": 12,
            }
        )
        with _Env(feeds) as env:
            env.run()
            self.assertEqual(env.created_by_category(), {"cnc": 3, "comedy": 1})


if __name__ == "__main__":
    unittest.main()
