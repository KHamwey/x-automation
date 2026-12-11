"""Keep data/drafts.json small and the approved queue fresh.

Two jobs run from ``drafts autopost`` (cron):

* Expire approved drafts that have waited longer than
  ``defaults.approved_draft_max_age_hours`` (feeds.yaml, default 24). Their
  status becomes ``expired`` so a stale story never posts late, for example
  after a paused category is turned back on. 0 turns expiry off.
* Prune published, rejected, and expired drafts older than
  ``defaults.draft_retention_days`` (default 60). 0 keeps everything.
  Pending and approved drafts are never pruned.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from x_automation.drafts import _load_all, _save_all

DEFAULT_APPROVED_MAX_AGE_HOURS = 24
DEFAULT_RETENTION_DAYS = 60
PRUNABLE_STATUSES = ("published", "rejected", "expired")


@dataclass
class MaintenanceResult:
    expired_ids: list[str] = field(default_factory=list)
    pruned: int = 0


def maintenance_settings(config: dict[str, Any] | None) -> tuple[float, float]:
    """(approved max age in hours, retention in days) from feeds.yaml defaults."""
    defaults = (config or {}).get("defaults") or {}
    return (
        _number(defaults.get("approved_draft_max_age_hours"), DEFAULT_APPROVED_MAX_AGE_HOURS),
        _number(defaults.get("draft_retention_days"), DEFAULT_RETENTION_DAYS),
    )


def run_maintenance(
    *,
    approved_max_age_hours: float = DEFAULT_APPROVED_MAX_AGE_HOURS,
    retention_days: float = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
) -> MaintenanceResult:
    moment = now or datetime.now(timezone.utc)
    result = MaintenanceResult()
    drafts = _load_all()
    if not drafts:
        return result

    if approved_max_age_hours > 0:
        cutoff = moment - timedelta(hours=approved_max_age_hours)
        stamp = moment.replace(microsecond=0).isoformat()
        for draft in drafts:
            if draft.get("status") != "approved":
                continue
            approved = _parse(draft.get("approved_at") or draft.get("created_at"))
            if approved is not None and approved < cutoff:
                draft["status"] = "expired"
                draft["expired_at"] = stamp
                result.expired_ids.append(str(draft.get("id")))

    kept = drafts
    if retention_days > 0:
        cutoff = moment - timedelta(days=retention_days)
        kept = [draft for draft in drafts if not _prunable(draft, cutoff)]
        result.pruned = len(drafts) - len(kept)

    if result.expired_ids or result.pruned:
        _save_all(kept)
    return result


def print_maintenance_summary(result: MaintenanceResult) -> None:
    for draft_id in result.expired_ids:
        print(f"  [expire] {draft_id}: approved too long ago; it will not be posted")
    if result.pruned:
        print(f"  [prune] Removed {result.pruned} old published/rejected/expired drafts")


def _prunable(draft: dict[str, Any], cutoff: datetime) -> bool:
    if draft.get("status") not in PRUNABLE_STATUSES:
        return False
    last = None
    for key in ("published_at", "expired_at", "approved_at", "created_at"):
        last = _parse(draft.get(key))
        if last is not None:
            break
    return last is not None and last < cutoff


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _number(value: Any, default: float) -> float:
    if value is None:
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
