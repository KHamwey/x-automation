"""Engagement report per category (``drafts analytics``).

Loads ``data/publish_log.json`` and looks up those post IDs only
(``GET /2/tweets?ids=...``, batches of 100). Does not walk the timeline.
Each lookup is a billed X read.

Score = likes + 2*reposts + 2*replies + 3*quotes, plus impressions/100
when an impression count is present. Category score is the mean of its
post scores. The report is printed only; it does not change how drafts are
fetched or published (per-category caps in feeds.yaml do that).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import yaml
from xdk import Client

from x_automation.config import (
    FEEDS_PATH,
    OWNED_READ_COST,
    PUBLISH_LOG_PATH,
    apply_auth_headers,
)
from x_automation.rate_limit import RateLimiter

LOOKUP_BATCH_SIZE = 100
METRIC_FIELDS = ("public_metrics", "organic_metrics", "non_public_metrics")
PRIVATE_METRIC_FIELDS = ("organic_metrics", "non_public_metrics")
# Prefer owned-tweet metrics for impressions and clicks; public_metrics is the fallback.
IMPRESSION_SOURCES = ("organic_metrics", "non_public_metrics", "public_metrics")


@dataclass
class AnalyticsResult:
    engagement: dict[str, Any]
    owned_reads: int = 0
    posts_requested: int = 0
    estimated_cost: float = 0.0
    fallback_notes: list[str] = field(default_factory=list)


def score_post(
    public_metrics: dict[str, Any] | None,
    *,
    impression_count: int | None = None,
) -> float:
    """Engagement score for one post. Missing counts count as zero."""
    metrics = public_metrics or {}
    score = (
        _as_int(metrics.get("like_count"))
        + 2 * _as_int(metrics.get("retweet_count"))
        + 2 * _as_int(metrics.get("reply_count"))
        + 3 * _as_int(metrics.get("quote_count"))
    )
    if impression_count is not None:
        score += impression_count / 100
    return float(score)


def mean_score(scores: list[float]) -> float:
    if not scores:
        return 0.0
    return sum(scores) / len(scores)


def published_post_ids() -> list[str]:
    _grouped, ordered_ids = _posts_from_log(_load_publish_entries())
    return ordered_ids


def run_analytics(client: Client | None = None) -> AnalyticsResult:
    """Fetch metrics for published posts and score them per category."""
    entries = _load_publish_entries()
    grouped, ordered_ids = _posts_from_log(entries)
    feed_categories = _configured_categories()

    tweets_by_id: dict[str, dict[str, Any]] = {}
    fields_used: list[str] = []
    notes: list[str] = []
    if ordered_ids:
        if client is None:
            raise RuntimeError(
                "No X client available. Run auth before drafts analytics."
            )
        tweets_by_id, fields_used, notes = fetch_post_metrics(client, ordered_ids)
        notes.extend(_missing_metric_notes(tweets_by_id, fields_used))

    engagement = _assemble_engagement(
        grouped=grouped,
        ordered_ids=ordered_ids,
        tweets_by_id=tweets_by_id,
        feed_categories=feed_categories,
        fields_used=fields_used,
        notes=notes,
    )
    owned_reads = len(tweets_by_id)
    return AnalyticsResult(
        engagement=engagement,
        owned_reads=owned_reads,
        posts_requested=len(ordered_ids),
        estimated_cost=owned_reads * OWNED_READ_COST,
        fallback_notes=list(engagement.get("fallback_notes") or []),
    )


def fetch_post_metrics(
    client: Client,
    post_ids: list[str],
    rate_limiter: RateLimiter | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """Look up metrics for explicit post IDs. Returns tweets, fields used, notes."""
    limiter = rate_limiter or RateLimiter()
    tweets_by_id: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    fields = list(METRIC_FIELDS)
    for batch in _batches(post_ids, LOOKUP_BATCH_SIZE):
        batch_tweets, fields, batch_notes = _fetch_batch(client, limiter, batch, fields)
        notes.extend(batch_notes)
        for tweet in batch_tweets:
            tweet_id = str(tweet.get("id") or "")
            if tweet_id:
                tweets_by_id[tweet_id] = tweet
    missing = len(post_ids) - len(tweets_by_id)
    if missing:
        notes.append(
            f"{missing} of {len(post_ids)} posts were not returned and were left unscored."
        )
    return tweets_by_id, fields, notes


def next_metric_fields(
    requested: list[str],
    status_code: int,
    body: str,
) -> list[str] | None:
    """Reduced tweet.fields after a private-metric rejection, or None to raise.

    A 400/403 while organic or non-public metrics are still requested drops
    the named field, or every private field when the body does not name one.
    The caller retries. Unrelated statuses are not treated as a fallback.
    """
    if status_code not in (400, 403):
        return None
    private_requested = [name for name in PRIVATE_METRIC_FIELDS if name in requested]
    if not private_requested:
        return None
    text = _rejection_text(body)
    named = [name for name in private_requested if name in text]
    drop = named or list(private_requested)
    reduced = [name for name in requested if name not in drop]
    if "public_metrics" not in reduced:
        reduced.insert(0, "public_metrics")
    if reduced == list(requested):
        return None
    return reduced


def impression_from_tweet(tweet: dict[str, Any]) -> tuple[int | None, str | None]:
    """Return (impression_count, source field). Owned metrics win over public."""
    for key in IMPRESSION_SOURCES:
        metrics = tweet.get(key)
        if not isinstance(metrics, dict) or metrics.get("impression_count") is None:
            continue
        try:
            return int(metrics["impression_count"]), key
        except (TypeError, ValueError):
            continue
    return None, None


def print_analytics(result: AnalyticsResult) -> None:
    rows = ranked_rows(result.engagement)
    print("\nEngagement by category")
    print(f"{'Category':<14} {'Posts':>5} {'Mean':>8}")
    print("-" * 29)
    if not rows:
        print("  (no categories)")
    for row in rows:
        mean = f"{row['mean_score']:.2f}" if row["sample_size"] else "—"
        print(
            f"{row['category']:<14} "
            f"{row['sample_size']:>5} "
            f"{mean:>8}"
        )

    fields_used = result.engagement.get("metrics_fields_used") or []
    if fields_used:
        print(f"\nMetrics fields: {', '.join(fields_used)}")
    else:
        print("\nNo published posts to score.")
    for note in result.fallback_notes:
        print(f"  {note}")

    print(
        f"Posts scored: {result.engagement.get('posts_scored', 0)} "
        f"of {result.posts_requested} requested"
    )
    print(
        f"Estimated owned-read cost: ${result.estimated_cost:.3f} "
        f"({result.owned_reads} posts × ${OWNED_READ_COST:.3f})"
    )
    print("No posts were published.")


def ranked_rows(engagement: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, info in (engagement.get("categories") or {}).items():
        if not isinstance(info, dict):
            continue
        sample = int(info.get("sample_size") or 0)
        mean = info.get("mean_score")
        rows.append(
            {
                "category": str(name),
                "sample_size": sample,
                "mean_score": float(mean) if mean is not None else 0.0,
            }
        )
    rows.sort(key=lambda row: _category_sort_key(row, row["category"]))
    return rows


def _category_sort_key(info: dict[str, Any], name: str) -> tuple:
    sample = int(info.get("sample_size") or 0)
    mean = info.get("mean_score")
    mean_value = float(mean) if mean is not None else 0.0
    return (sample == 0, -mean_value, name)


def _as_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _load_publish_entries() -> list[dict[str, Any]]:
    if not PUBLISH_LOG_PATH.exists():
        return []
    try:
        with PUBLISH_LOG_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [entry for entry in data if isinstance(entry, dict)]


def _posts_from_log(
    entries: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    ordered_ids: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        post_id = str(entry.get("x_post_id") or "").strip()
        if not post_id or post_id in seen:
            continue
        seen.add(post_id)
        ordered_ids.append(post_id)
        category = str(entry.get("category") or "unknown")
        grouped.setdefault(category, []).append(entry)
    return grouped, ordered_ids


def _configured_categories() -> list[str]:
    """Category names from feeds.yaml, so empty categories still show up."""
    if not FEEDS_PATH.exists():
        return []
    try:
        with FEEDS_PATH.open(encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError):
        return []
    return [str(name) for name in (config.get("categories") or {}).keys()]


def _fetch_batch(
    client: Client,
    rate_limiter: RateLimiter,
    post_ids: list[str],
    fields: list[str],
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    current = list(fields) or ["public_metrics"]
    notes: list[str] = []
    while True:
        response = _lookup_tweets(client, rate_limiter, post_ids, current)
        if response.ok:
            body = response.json()
            if not isinstance(body, dict):
                raise RuntimeError("Unexpected tweets response from GET /2/tweets.")
            tweets = body.get("data") or []
            return [tweet for tweet in tweets if isinstance(tweet, dict)], current, notes
        reduced = next_metric_fields(current, response.status_code, response.text or "")
        if reduced is None:
            response.raise_for_status()
        dropped = [name for name in current if name not in reduced]
        notes.append(
            f"{', '.join(dropped)} rejected (HTTP {response.status_code}); "
            f"fell back to {', '.join(reduced)}."
        )
        current = reduced


def _lookup_tweets(
    client: Client,
    rate_limiter: RateLimiter,
    post_ids: list[str],
    fields: list[str],
):
    apply_auth_headers(client)
    url = f"{client.base_url}/2/tweets"
    params = {
        "ids": ",".join(post_ids),
        "tweet.fields": ",".join(fields),
    }
    return rate_limiter.request(
        client.session,
        "GET",
        url,
        params=params,
        bucket="lookup",
    )


def _rejection_text(body: str) -> str:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body
    parts: list[str] = []
    if isinstance(payload, dict):
        for key in ("detail", "title", "message"):
            value = payload.get(key)
            if isinstance(value, str):
                parts.append(value)
        for error in payload.get("errors") or []:
            if not isinstance(error, dict):
                continue
            for key in ("message", "detail", "title"):
                value = error.get(key)
                if isinstance(value, str):
                    parts.append(value)
    return "\n".join(parts) if parts else body


def _missing_metric_notes(
    tweets_by_id: dict[str, dict[str, Any]],
    fields_used: list[str],
) -> list[str]:
    notes: list[str] = []
    total = len(tweets_by_id)
    if not total:
        return notes
    for name in PRIVATE_METRIC_FIELDS:
        if name not in fields_used:
            continue
        missing = sum(
            1
            for tweet in tweets_by_id.values()
            if not isinstance(tweet.get(name), dict)
        )
        if missing:
            notes.append(
                f"{name} missing on {missing} of {total} posts; "
                "fell back to public_metrics for those posts."
            )
    without_impressions = sum(
        1 for tweet in tweets_by_id.values() if impression_from_tweet(tweet)[0] is None
    )
    if without_impressions:
        notes.append(
            f"impression_count unavailable for {without_impressions} of {total} posts; "
            "those scores omit the impression term."
        )
    return notes


def _click_counts(tweet: dict[str, Any]) -> tuple[int | None, int | None]:
    url_clicks: int | None = None
    profile_clicks: int | None = None
    for key in PRIVATE_METRIC_FIELDS:
        metrics = tweet.get(key)
        if not isinstance(metrics, dict):
            continue
        if url_clicks is None and metrics.get("url_link_clicks") is not None:
            url_clicks = _as_int(metrics.get("url_link_clicks"))
        if profile_clicks is None and metrics.get("user_profile_clicks") is not None:
            profile_clicks = _as_int(metrics.get("user_profile_clicks"))
    return url_clicks, profile_clicks


def _post_record(entry: dict[str, Any], tweet: dict[str, Any]) -> dict[str, Any]:
    public_metrics = tweet.get("public_metrics")
    if not isinstance(public_metrics, dict):
        public_metrics = {}
    impressions, impression_source = impression_from_tweet(tweet)
    url_clicks, profile_clicks = _click_counts(tweet)
    raw_score = score_post(public_metrics, impression_count=impressions)
    return {
        "x_post_id": str(tweet.get("id") or entry.get("x_post_id") or ""),
        "draft_id": entry.get("draft_id"),
        "date_utc": entry.get("date_utc"),
        "score": round(raw_score, 4),
        "like_count": _as_int(public_metrics.get("like_count")),
        "retweet_count": _as_int(public_metrics.get("retweet_count")),
        "reply_count": _as_int(public_metrics.get("reply_count")),
        "quote_count": _as_int(public_metrics.get("quote_count")),
        "impression_count": impressions,
        "impression_source": impression_source,
        "url_link_clicks": url_clicks,
        "user_profile_clicks": profile_clicks,
    }


def _assemble_engagement(
    *,
    grouped: dict[str, list[dict[str, Any]]],
    ordered_ids: list[str],
    tweets_by_id: dict[str, dict[str, Any]],
    feed_categories: list[str],
    fields_used: list[str],
    notes: list[str],
) -> dict[str, Any]:
    posts_by_category: dict[str, list[dict[str, Any]]] = {}
    for category in feed_categories:
        posts_by_category.setdefault(category, [])
    for category, entries in grouped.items():
        bucket = posts_by_category.setdefault(category, [])
        for entry in entries:
            post_id = str(entry.get("x_post_id") or "")
            tweet = tweets_by_id.get(post_id)
            if tweet is None:
                continue
            bucket.append(_post_record(entry, tweet))

    score_lists = {
        category: [float(post["score"]) for post in posts]
        for category, posts in posts_by_category.items()
    }

    categories: dict[str, Any] = {}
    for category, posts in posts_by_category.items():
        sample = len(posts)
        categories[category] = {
            "posts": posts,
            "mean_score": round(mean_score(score_lists[category]), 4) if sample else None,
            "sample_size": sample,
        }

    ranked_names = sorted(
        categories,
        key=lambda name: _category_sort_key(categories[name], name),
    )
    ordered_categories = {name: categories[name] for name in ranked_names}

    return {
        "computed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "posts_requested": len(ordered_ids),
        "posts_scored": sum(len(posts) for posts in posts_by_category.values()),
        "metrics_fields_used": list(fields_used),
        "fallback_notes": notes,
        "categories": ordered_categories,
    }


def _batches(items: list[str], size: int) -> list[list[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]
