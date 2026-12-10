"""Engagement scoring and the per-category report. No network."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from x_automation.analytics import (  # noqa: E402
    _assemble_engagement,
    next_metric_fields,
    ranked_rows,
    score_post,
)


class ScorePostTests(unittest.TestCase):
    def test_weighted_public_counts(self) -> None:
        score = score_post(
            {
                "like_count": 1,
                "retweet_count": 2,
                "reply_count": 3,
                "quote_count": 4,
            }
        )
        self.assertEqual(score, 1 + 4 + 6 + 12)

    def test_impressions_add_one_point_per_hundred(self) -> None:
        score = score_post({"like_count": 1}, impression_count=250)
        self.assertEqual(score, 3.5)

    def test_missing_counts_and_impressions_add_nothing(self) -> None:
        self.assertEqual(score_post({}), 0)
        self.assertEqual(score_post(None), 0)
        self.assertEqual(score_post({"like_count": 2}, impression_count=None), 2)
        self.assertEqual(score_post({"bookmark_count": 40}), 0)


class ReportTests(unittest.TestCase):
    def test_report_ranks_categories_by_mean_without_weights(self) -> None:
        tweets = {
            "1": {"id": "1", "public_metrics": {"like_count": 4}},
            "2": {"id": "2", "public_metrics": {"like_count": 1}},
        }
        engagement = _assemble_engagement(
            grouped={
                "cnc": [{"x_post_id": "1", "category": "cnc"}],
                "news": [{"x_post_id": "2", "category": "news"}],
            },
            ordered_ids=["1", "2"],
            tweets_by_id=tweets,
            feed_categories=["news", "cnc", "drones"],
            fields_used=["public_metrics"],
            notes=[],
        )
        rows = ranked_rows(engagement)
        self.assertEqual([row["category"] for row in rows], ["cnc", "news", "drones"])
        self.assertEqual(rows[0]["sample_size"], 1)
        self.assertEqual(rows[2]["sample_size"], 0)
        for row in rows:
            self.assertNotIn("weight", row)
            self.assertNotIn("budget", row)
        self.assertNotIn("weight", engagement["categories"]["cnc"])


class MetricFallbackTests(unittest.TestCase):
    def test_named_private_field_is_dropped(self) -> None:
        reduced = next_metric_fields(
            ["public_metrics", "organic_metrics", "non_public_metrics"],
            400,
            '{"detail": "The `non_public_metrics` field is not available"}',
        )
        self.assertEqual(reduced, ["public_metrics", "organic_metrics"])

    def test_unnamed_rejection_falls_back_to_public_metrics(self) -> None:
        reduced = next_metric_fields(
            ["public_metrics", "organic_metrics", "non_public_metrics"],
            403,
            '{"title": "Forbidden", "detail": "Not authorized"}',
        )
        self.assertEqual(reduced, ["public_metrics"])

    def test_auth_failure_is_not_a_field_fallback(self) -> None:
        self.assertIsNone(
            next_metric_fields(
                ["public_metrics", "organic_metrics", "non_public_metrics"],
                401,
                "Unauthorized",
            )
        )

    def test_public_metrics_failure_is_not_retried_as_a_fallback(self) -> None:
        self.assertIsNone(
            next_metric_fields(
                ["public_metrics"],
                400,
                "The `ids` query parameter value is not valid",
            )
        )


if __name__ == "__main__":
    unittest.main()
