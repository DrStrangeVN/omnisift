"""Zero-login Reddit adapter using public JSON endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import quote_plus, urlparse

from super_crawl.adapters.base import AdapterContext
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ScrapeResult,
)

REDDIT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; super-crawl/0.7; +https://github.com/DrStrangeVN/super-crawl)",
    "Accept": "application/json",
}


def _iso_from_utc(ts: float | int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(float(ts), tz=UTC).isoformat()


def parse_reddit_listing(payload: dict | list, limit: int = 20) -> list[IntelItem]:
    """Parse Reddit listing JSON (feed, search, or post+comments) into IntelItems."""
    items: list[IntelItem] = []

    if isinstance(payload, list):
        # Post detail + comments array: [post_listing, comment_listing]
        for block in payload:
            items.extend(parse_reddit_listing(block, limit=limit))
        return items[:limit]

    children = payload.get("data", {}).get("children") or []
    for child in children:
        kind = child.get("kind")
        data = child.get("data") or {}
        if kind == "t3":
            permalink = str(data.get("permalink") or "")
            url = f"https://www.reddit.com{permalink}" if permalink else str(data.get("url") or "")
            media: list[MediaItem] = []
            ext_url = str(data.get("url_overridden_by_dest") or "")
            if ext_url and ext_url != url:
                media.append(MediaItem(kind="link", url=ext_url))
            items.append(
                IntelItem(
                    platform=Platform.REDDIT,
                    kind="post",
                    id=str(data.get("id") or "") or None,
                    url=url,
                    title=data.get("title"),
                    text=str(data.get("selftext") or ""),
                    author=AuthorInfo(
                        handle=data.get("author"),
                        url=f"https://www.reddit.com/user/{data['author']}"
                        if data.get("author")
                        else None,
                    ),
                    published_at=_iso_from_utc(data.get("created_utc")),
                    metrics=MetricsInfo(
                        likes=data.get("score"),
                        replies=data.get("num_comments"),
                    ),
                    media=media,
                    tags=[str(data["subreddit"])] if data.get("subreddit") else [],
                    strategy_used="reddit_json",
                )
            )
        elif kind == "t1" and data.get("body"):
            permalink = str(data.get("permalink") or "")
            items.append(
                IntelItem(
                    platform=Platform.REDDIT,
                    kind="comment",
                    id=str(data.get("id") or "") or None,
                    url=f"https://www.reddit.com{permalink}"
                    if permalink
                    else "https://www.reddit.com",
                    text=str(data["body"]),
                    author=AuthorInfo(handle=data.get("author")),
                    published_at=_iso_from_utc(data.get("created_utc")),
                    metrics=MetricsInfo(likes=data.get("score")),
                    strategy_used="reddit_json",
                )
            )
        if len(items) >= limit:
            break
    return items[:limit]


async def fetch_reddit_url(ctx: AdapterContext, url: str, limit: int = 20) -> ScrapeResult:
    """Fetch subreddit, post + comments, or user feed via public .json endpoint."""
    parsed = urlparse(url)
    clean_path = parsed.path.rstrip("/")
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json" if clean_path else "/.json"
    json_url = f"https://www.reddit.com{clean_path}"

    for target in (json_url, json_url.replace("www.reddit.com", "old.reddit.com")):
        try:
            resp = await ctx.http.get(
                target,
                headers=REDDIT_HEADERS,
                params={"limit": limit, "raw_json": 1},
                impersonate="chrome",
            )
            if resp.status_code == 200:
                items = parse_reddit_listing(resp.json(), limit=limit)
                return ScrapeResult(
                    ok=True,
                    platform=Platform.REDDIT,
                    query_or_url=url,
                    items=items,
                    strategy_used="reddit_json",
                )
            if resp.status_code == 429:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.REDDIT,
                    query_or_url=url,
                    error_code=ErrorCode.RATE_LIMITED,
                    error_message="Reddit trả về 429 Too Many Requests.",
                )
        except Exception:
            continue

    return ScrapeResult(
        ok=False,
        platform=Platform.REDDIT,
        query_or_url=url,
        error_code=ErrorCode.BLOCKED,
        error_message="Không lấy được dữ liệu JSON công khai từ Reddit.",
    )


async def search_reddit(ctx: AdapterContext, query: str, limit: int = 15) -> ScrapeResult:
    """Search Reddit posts globally without login."""
    encoded = quote_plus(query)
    try:
        resp = await ctx.http.get(
            f"https://www.reddit.com/search.json?q={encoded}&sort=relevance&limit={limit}&raw_json=1",
            headers=REDDIT_HEADERS,
            impersonate="chrome",
        )
        if resp.status_code == 200:
            items = parse_reddit_listing(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.REDDIT,
                    query_or_url=query,
                    items=items,
                    strategy_used="reddit_search_json",
                )
    except Exception:
        pass

    from super_crawl.adapters.search import ddg_search

    ddg_items = await ddg_search(
        f"site:reddit.com {query}",
        limit=limit,
        platform=Platform.REDDIT,
        strategy="ddg_site_reddit",
    )
    return ScrapeResult(
        ok=bool(ddg_items),
        platform=Platform.REDDIT,
        query_or_url=query,
        items=ddg_items,
        error_code=ErrorCode.NONE if ddg_items else ErrorCode.NOT_FOUND,
        error_message=None if ddg_items else "Không tìm thấy bài Reddit phù hợp.",
        strategy_used="ddg_site_reddit",
    )
