"""Universal RSS / Atom / RSSHub feed adapter."""

from __future__ import annotations

import feedparser

from super_crawl.adapters.base import AdapterContext, strip_html
from super_crawl.models import AuthorInfo, ErrorCode, IntelItem, Platform, ScrapeResult


def parse_rss_xml(
    xml_text: str,
    feed_url: str,
    platform: Platform = Platform.RSS,
    limit: int = 20,
    strategy: str = "feedparser",
) -> list[IntelItem]:
    """Parse RSS or Atom XML into normalized IntelItems."""
    feed = feedparser.parse(xml_text)
    items: list[IntelItem] = []
    for entry in feed.entries[:limit]:
        summary_raw = str(
            entry.get("summary")
            or (entry.get("content")[0].get("value") if entry.get("content") else "")
            or entry.get("description")
            or ""
        )
        author = str(entry.get("author") or "") or None
        items.append(
            IntelItem(
                platform=platform,
                kind="feed_entry",
                id=str(entry.get("id") or "") or None,
                url=str(entry.get("link") or feed_url),
                title=str(entry.get("title") or "") or None,
                text=strip_html(summary_raw)[:4000],
                author=AuthorInfo(name=author) if author else None,
                published_at=str(entry.get("published") or entry.get("updated") or "") or None,
                strategy_used=strategy,
            )
        )
    return items


async def fetch_rss_url(
    ctx: AdapterContext,
    url: str,
    limit: int = 20,
    platform: Platform = Platform.RSS,
) -> ScrapeResult:
    """Fetch and parse any RSS/Atom feed (including RSSHub routes) via StealthHttpClient."""
    try:
        resp = await ctx.http.get(url, impersonate="chrome")
        if resp.status_code >= 400:
            return ScrapeResult(
                ok=False,
                platform=platform,
                query_or_url=url,
                error_code=ErrorCode.NOT_FOUND if resp.status_code == 404 else ErrorCode.BLOCKED,
                error_message=f"Feed trả HTTP {resp.status_code}.",
            )
        items = parse_rss_xml(resp.text, url, platform=platform, limit=limit)
        if not items:
            return ScrapeResult(
                ok=False,
                platform=platform,
                query_or_url=url,
                error_code=ErrorCode.PARSE_ERROR,
                error_message="Không có entry nào trong RSS/Atom feed.",
            )
        return ScrapeResult(
            ok=True,
            platform=platform,
            query_or_url=url,
            items=items,
            strategy_used="feedparser",
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=platform,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
