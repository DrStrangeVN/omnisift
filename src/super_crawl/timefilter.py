"""Timezone-aware timestamp parsing and time-window filtering for social & news feeds."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from super_crawl.models import IntelItem

_REL_RE = re.compile(r"^(?P<val>\d+)(?P<unit>[hdm])$")


def parse_item_timestamp(raw: str | int | float | None) -> datetime | None:
    """Parse ISO-8601, RFC 2822, or Unix epoch timestamp into a UTC datetime."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=UTC)

    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return datetime.fromtimestamp(float(text), tz=UTC)

    # ISO-8601 (with Z or explicit offset)
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    # RFC 2822 (e.g. "Tue Nov 17 02:03:00 +0000 2026" or RSS pubDate)
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return None


def _parse_bound(
    expr: str | None,
    *,
    tz: ZoneInfo,
    now_local: datetime,
    is_until: bool,
) -> datetime | None:
    if not expr or not expr.strip():
        return None
    low = expr.strip().lower()

    if low == "today":
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        return (now_local if is_until else start).astimezone(UTC)
    if low == "morning":
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        noon = now_local.replace(hour=12, minute=0, second=0, microsecond=0)
        return (min(now_local, noon) if is_until else start).astimezone(UTC)

    if m := _REL_RE.match(low):
        val = int(m.group("val"))
        unit = m.group("unit")
        delta = (
            timedelta(hours=val)
            if unit == "h"
            else timedelta(days=val)
            if unit == "d"
            else timedelta(minutes=val)
        )
        return (now_local - delta).astimezone(UTC)

    iso_candidate = expr.strip()
    if iso_candidate.endswith("Z"):
        iso_candidate = iso_candidate[:-1] + "+00:00"
    dt = datetime.fromisoformat(iso_candidate)
    if dt.tzinfo is None:
        if len(expr.strip()) == 10 and is_until:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def resolve_time_window(
    since: str | None,
    until: str | None,
    timezone_name: str = "Asia/Ho_Chi_Minh",
    *,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Resolve human shortcuts ('today', 'morning', '24h', '7d') or ISO strings into UTC bounds."""
    tz = ZoneInfo(timezone_name)
    now_local = now.astimezone(tz) if now else datetime.now(tz)

    if since and since.strip().lower() == "morning" and not until:
        since_dt = _parse_bound("morning", tz=tz, now_local=now_local, is_until=False)
        until_dt = _parse_bound("morning", tz=tz, now_local=now_local, is_until=True)
        return since_dt, until_dt

    since_dt = _parse_bound(since, tz=tz, now_local=now_local, is_until=False)
    until_dt = _parse_bound(until, tz=tz, now_local=now_local, is_until=True)
    return since_dt, until_dt


def filter_items_by_window(
    items: list[IntelItem],
    since_dt: datetime | None,
    until_dt: datetime | None,
) -> tuple[list[IntelItem], int]:
    """Filter items by UTC window, separating items lacking verifiable timestamps."""
    if since_dt is None and until_dt is None:
        return items, 0

    matched: list[IntelItem] = []
    missing_ts = 0
    for item in items:
        ts = parse_item_timestamp(item.published_at)
        if ts is None:
            missing_ts += 1
            continue
        if since_dt is not None and ts < since_dt:
            continue
        if until_dt is not None and ts > until_dt:
            continue
        matched.append(item)
    return matched, missing_ts
