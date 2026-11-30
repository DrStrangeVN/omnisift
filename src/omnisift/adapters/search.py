"""Multi-source zero-login search engine:
- SearXNG JSON (if configured)
- Multi-backend ddgs (auto / bing / brave / yahoo) with strict timeout
- Google News RSS, HackerNews Algolia API, GitHub API, Wikipedia, arXiv, Mastodon
- Social fan-out: X, Facebook, Reddit, Bluesky, Telegram, YouTube
"""

from __future__ import annotations

import asyncio

import feedparser
from ddgs import DDGS

from omnisift.adapters.base import AdapterContext, strip_html
from omnisift.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ScrapeResult,
)


def _ddg_sync(query: str, max_results: int) -> list[dict]:
    for backend in ("auto", "bing", "brave"):
        try:
            with DDGS() as ddgs:
                rows = list(ddgs.text(query, max_results=max_results, backend=backend))
            if rows:
                return rows
        except Exception:
            continue
    return []


async def ddg_search(
    query: str,
    limit: int = 10,
    platform: Platform = Platform.SEARCH,
    strategy: str = "duckduckgo",
) -> list[IntelItem]:
    """Run multi-backend web search via ddgs asynchronously with an 8s guard timeout."""
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_ddg_sync, query, limit), timeout=8.0)
    except Exception:
        return []
    items: list[IntelItem] = []
    for row in rows[:limit]:
        url = str(row.get("href") or row.get("url") or "")
        if not url:
            continue
        items.append(
            IntelItem(
                platform=platform,
                kind="search_hit",
                url=url,
                title=str(row.get("title") or "") or None,
                text=str(row.get("body") or row.get("snippet") or ""),
                strategy_used=strategy,
            )
        )
    return items


async def google_news_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search Google News RSS feed without API keys or login."""
    try:
        resp = await ctx.http.get(
            "https://news.google.com/rss/search",
            params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
            impersonate="chrome",
            retries=1,
        )
        if resp.status_code != 200:
            return []
        feed = feedparser.parse(resp.text)
        items: list[IntelItem] = []
        for entry in feed.entries[:limit]:
            link = str(entry.get("link") or "")
            if not link:
                continue
            source_obj = entry.get("source")
            source_title = source_obj.get("title") if isinstance(source_obj, dict) else None
            items.append(
                IntelItem(
                    platform=Platform.RSS,
                    kind="search_hit",
                    url=link,
                    title=str(entry.get("title") or "") or None,
                    text=strip_html(str(entry.get("summary") or ""))[:1500],
                    author=AuthorInfo(name=str(source_title)) if source_title else None,
                    published_at=str(entry.get("published") or "") or None,
                    strategy_used="google_news_rss",
                )
            )
        return items
    except Exception:
        return []


async def hackernews_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search HackerNews stories via Algolia's open public API without login."""
    try:
        resp = await ctx.http.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": query, "hitsPerPage": limit, "tags": "story"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        hits = resp.json().get("hits") or []
        items: list[IntelItem] = []
        for hit in hits[:limit]:
            obj_id = str(hit.get("objectID") or "")
            hn_url = f"https://news.ycombinator.com/item?id={obj_id}" if obj_id else ""
            target_url = str(hit.get("url") or hn_url)
            if not target_url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.WEB,
                    kind="search_hit",
                    id=obj_id or None,
                    url=target_url,
                    title=hit.get("title"),
                    text=str(hit.get("story_text") or f"HN discussion: {hn_url}"),
                    author=AuthorInfo(handle=hit.get("author")),
                    published_at=hit.get("created_at"),
                    metrics=MetricsInfo(
                        likes=hit.get("points"),
                        replies=hit.get("num_comments"),
                    ),
                    strategy_used="hn_algolia",
                )
            )
        return items
    except Exception:
        return []


async def github_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search public GitHub repositories without login."""
    try:
        resp = await ctx.http.get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "per_page": limit},
            headers={"Accept": "application/vnd.github+json", "User-Agent": "omnisift/0.2"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        repos = resp.json().get("items") or []
        items: list[IntelItem] = []
        for repo in repos[:limit]:
            url = str(repo.get("html_url") or "")
            if not url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.GITHUB,
                    kind="repo",
                    id=str(repo.get("id") or "") or None,
                    url=url,
                    title=repo.get("full_name"),
                    text=str(repo.get("description") or ""),
                    author=AuthorInfo(handle=(repo.get("owner") or {}).get("login")),
                    published_at=repo.get("pushed_at"),
                    metrics=MetricsInfo(likes=repo.get("stargazers_count")),
                    tags=list(repo.get("topics") or [])[:5],
                    strategy_used="github_public_api",
                )
            )
        return items
    except Exception:
        return []


async def searxng_search(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 10,
    categories: str = "general",
) -> list[IntelItem]:
    """Query user's self-hosted SearXNG JSON API if OMNISIFT_SEARXNG_URL is configured."""
    if not ctx.config.searxng_url:
        return []
    base = ctx.config.searxng_url.rstrip("/")
    try:
        resp = await ctx.http.get(
            f"{base}/search",
            params={"q": query, "format": "json", "categories": categories},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("results") or []
        items: list[IntelItem] = []
        for row in results[:limit]:
            url = str(row.get("url") or "")
            if not url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.SEARCH,
                    kind="search_hit",
                    url=url,
                    title=row.get("title"),
                    text=str(row.get("content") or ""),
                    published_at=row.get("publishedDate"),
                    strategy_used="searxng_json",
                    extra={"engines": row.get("engines", [])},
                )
            )
        return items
    except Exception:
        return []


async def multi_search(
    ctx: AdapterContext,
    query: str,
    sources: list[str] | None = None,
    limit_per_source: int = 8,
) -> ScrapeResult:
    """Fan out search concurrently across chosen sources without requiring login."""
    from omnisift.adapters.bluesky import search_bluesky
    from omnisift.adapters.facebook import search_facebook
    from omnisift.adapters.knowledge import search_arxiv, search_mastodon, search_wikipedia
    from omnisift.adapters.reddit import search_reddit
    from omnisift.adapters.x_twitter import search_x

    chosen = [
        s.lower().strip() for s in (sources or ["web", "news", "hn", "x", "reddit", "bluesky"])
    ]
    if "all" in chosen:
        chosen = [
            "web",
            "news",
            "hn",
            "github",
            "wikipedia",
            "arxiv",
            "x",
            "facebook",
            "reddit",
            "bluesky",
            "telegram",
            "youtube",
        ]

    async def _run_source(src: str) -> list[IntelItem]:
        if src == "x":
            return (await search_x(ctx, query, limit=limit_per_source)).items
        if src == "facebook":
            return (await search_facebook(ctx, query, limit=limit_per_source)).items
        if src == "reddit":
            return (await search_reddit(ctx, query, limit=limit_per_source)).items
        if src == "bluesky":
            return (await search_bluesky(ctx, query, limit=limit_per_source)).items
        if src == "news":
            return await google_news_search(ctx, query, limit=limit_per_source)
        if src == "hn":
            return await hackernews_search(ctx, query, limit=limit_per_source)
        if src == "github":
            return await github_search(ctx, query, limit=limit_per_source)
        if src == "wikipedia":
            return await search_wikipedia(ctx, query, limit=limit_per_source)
        if src == "arxiv":
            return await search_arxiv(ctx, query, limit=limit_per_source)
        if src == "mastodon":
            return await search_mastodon(ctx, query, limit=limit_per_source)
        if src == "telegram":
            return await ddg_search(
                f"site:t.me {query}",
                limit=limit_per_source,
                platform=Platform.TELEGRAM,
                strategy="ddg_site_telegram",
            )
        if src == "youtube":
            return await ddg_search(
                f"site:youtube.com {query}",
                limit=limit_per_source,
                platform=Platform.YOUTUBE,
                strategy="ddg_site_youtube",
            )
        sx = await searxng_search(ctx, query, limit=limit_per_source)
        if sx:
            return sx
        return await ddg_search(query, limit=limit_per_source, platform=Platform.WEB)

    batches = await asyncio.gather(*(_run_source(s) for s in chosen), return_exceptions=True)
    merged: list[IntelItem] = []
    seen_urls: set[str] = set()
    used_strategies: list[str] = []

    for batch in batches:
        if isinstance(batch, BaseException) or not isinstance(batch, list):
            continue
        for item in batch:
            if item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            merged.append(item)
            if item.strategy_used not in used_strategies:
                used_strategies.append(item.strategy_used)

    if not merged:
        return ScrapeResult(
            ok=False,
            platform=Platform.SEARCH,
            query_or_url=query,
            error_code=ErrorCode.NOT_FOUND,
            error_message="Không tìm thấy kết quả từ các nguồn đã chọn.",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.SEARCH,
        query_or_url=query,
        items=merged,
        strategy_used=", ".join(used_strategies),
    )
