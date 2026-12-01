"""Watchlist management and timezone-filtered monitoring across X, Bluesky, Telegram, Reddit, YouTube, GitHub, and RSS."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING

from super_crawl.models import (
    ErrorCode,
    IntelItem,
    Platform,
    ProviderError,
    ScrapeResult,
    WatchlistEntry,
)
from super_crawl.timefilter import (
    filter_items_by_window,
    parse_item_timestamp,
    resolve_time_window,
)

if TYPE_CHECKING:
    from super_crawl.router import OmniClient


class WatchlistStore:
    """JSON-backed persistence for named watchlists (~/.super-crawl/watchlists.json)."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.file_path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, list[dict]]:
        if not self.file_path.exists():
            return {}
        try:
            raw = json.loads(self.file_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, list[dict]]) -> None:
        self.file_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def list_watchlists(self) -> dict[str, list[WatchlistEntry]]:
        """Return all watchlists and their entries."""
        raw = self._load()
        out: dict[str, list[WatchlistEntry]] = {}
        for name, entries in raw.items():
            parsed: list[WatchlistEntry] = []
            for e in entries:
                try:
                    parsed.append(WatchlistEntry.model_validate(e))
                except Exception:
                    continue
            out[name] = parsed
        return out

    def get_watchlist(self, name: str) -> list[WatchlistEntry]:
        """Return entries for a single named watchlist."""
        return self.list_watchlists().get(name, [])

    def add_entry(
        self,
        name: str,
        platform: Platform,
        target: str,
        label: str | None = None,
    ) -> list[WatchlistEntry]:
        """Add or update an entry in the named watchlist."""
        data = self._load()
        clean_target = target.lstrip("@").strip() if platform != Platform.RSS else target.strip()
        entries = [WatchlistEntry.model_validate(e) for e in data.get(name, [])]
        entries = [
            e
            for e in entries
            if not (e.platform == platform and e.target.lower() == clean_target.lower())
        ]
        entries.append(WatchlistEntry(platform=platform, target=clean_target, label=label))
        data[name] = [e.model_dump(mode="json") for e in entries]
        self._save(data)
        return entries

    def remove_entry(self, name: str, target: str) -> list[WatchlistEntry]:
        """Remove an entry matching target from the named watchlist."""
        data = self._load()
        clean = target.lstrip("@").strip().lower()
        entries = [
            WatchlistEntry.model_validate(e)
            for e in data.get(name, [])
            if e.get("target", "").lstrip("@").strip().lower() != clean
        ]
        if entries:
            data[name] = [e.model_dump(mode="json") for e in entries]
        else:
            data.pop(name, None)
        self._save(data)
        return entries

    def delete_watchlist(self, name: str) -> bool:
        """Delete an entire named watchlist."""
        data = self._load()
        if name not in data:
            return False
        del data[name]
        self._save(data)
        return True


async def run_watchlist(
    client: OmniClient,
    name: str,
    *,
    since: str | None = None,
    until: str | None = None,
    timezone: str = "Asia/Ho_Chi_Minh",
    limit_per_source: int = 15,
    use_cache: bool = True,
) -> ScrapeResult:
    """Fetch all sources in a watchlist, filter by timezone window, deduplicate, and archive."""
    entries = client.watchlists.get_watchlist(name)
    if not entries:
        return ScrapeResult(
            ok=False,
            platform=Platform.SEARCH,
            query_or_url=f"watchlist:{name}",
            error_code=ErrorCode.NOT_FOUND,
            error_message=f"Watchlist '{name}' trống hoặc chưa tồn tại.",
            hint="Thêm nguồn bằng `super-crawl watchlist add <name> x <handle>`.",
            coverage="watchlist",
        )

    sem = asyncio.Semaphore(5)

    async def _fetch_entry(entry: WatchlistEntry) -> tuple[WatchlistEntry, ScrapeResult]:
        async with sem:
            if entry.platform == Platform.RSS:
                res = await client.feed(entry.target, limit=limit_per_source, use_cache=use_cache)
            elif entry.target.startswith(("http://", "https://")):
                res = await client.fetch(entry.target, limit=limit_per_source, use_cache=use_cache)
            else:
                res = await client.profile(
                    entry.platform,
                    entry.target,
                    limit=limit_per_source,
                    use_cache=use_cache,
                )
            return entry, res

    fetched = await asyncio.gather(*(_fetch_entry(e) for e in entries), return_exceptions=True)

    all_items: list[IntelItem] = []
    seen_keys: set[tuple[str, str]] = set()
    provider_errors: list[ProviderError] = []
    strategies: list[str] = []

    for idx, outcome in enumerate(fetched):
        entry = entries[idx]
        if isinstance(outcome, BaseException):
            provider_errors.append(
                ProviderError(
                    provider=f"{entry.platform.value}:{entry.target}",
                    code=ErrorCode.NETWORK_ERROR,
                    message=str(outcome),
                )
            )
            continue
        _, res = outcome
        if not res.ok:
            provider_errors.append(
                ProviderError(
                    provider=f"{entry.platform.value}:{entry.target}",
                    code=res.error_code,
                    message=res.error_message or "Watchlist entry failed",
                )
            )
            continue
        if res.strategy_used and res.strategy_used not in strategies:
            strategies.append(res.strategy_used)
        for item in res.items:
            dedup_key = (item.platform.value, item.id or item.url)
            if dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                all_items.append(item)

    # Sort newest-first when timestamp is parseable
    all_items.sort(
        key=lambda it: (
            (dt := parse_item_timestamp(it.published_at)) is not None and dt.timestamp() or 0.0
        ),
        reverse=True,
    )

    since_dt, until_dt = resolve_time_window(since, until, timezone)
    filtered, missing_ts = filter_items_by_window(all_items, since_dt, until_dt)

    if filtered:
        client.cache.index_items(filtered)

    if not filtered:
        code = (
            ErrorCode.NO_RESULTS
            if all_items or not provider_errors
            else ErrorCode.UPSTREAM_UNAVAILABLE
        )
        return ScrapeResult(
            ok=False,
            platform=Platform.SEARCH,
            query_or_url=f"watchlist:{name}",
            error_code=code,
            error_message=(
                f"Không có bài mới trong watchlist '{name}' thuộc khung giờ đã lọc."
                if code == ErrorCode.NO_RESULTS
                else f"Tất cả nguồn trong watchlist '{name}' đều lỗi."
            ),
            strategy_used=", ".join(strategies) or None,
            coverage="watchlist",
            degraded=bool(provider_errors),
            provider_errors=provider_errors,
            skipped_unverified_time=missing_ts,
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.SEARCH,
        query_or_url=f"watchlist:{name}",
        items=filtered,
        strategy_used=", ".join(strategies) or "watchlist",
        coverage="watchlist",
        degraded=bool(provider_errors),
        provider_errors=provider_errors,
        skipped_unverified_time=missing_ts,
    )
