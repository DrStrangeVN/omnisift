"""Central URL router, platform detector, crawler/research/watchlist orchestrator, and cached OmniClient."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.bilibili import fetch_bilibili_url
from super_crawl.adapters.bluesky import fetch_bluesky_profile, fetch_bluesky_url
from super_crawl.adapters.crawler import crawl_site, map_site
from super_crawl.adapters.facebook import fetch_facebook_url
from super_crawl.adapters.github import fetch_github_url
from super_crawl.adapters.gnews import decode_google_news_url, is_google_news_article_url
from super_crawl.adapters.instagram import fetch_instagram_profile, fetch_instagram_url
from super_crawl.adapters.knowledge import fetch_wikipedia_url
from super_crawl.adapters.linkedin import fetch_linkedin_url
from super_crawl.adapters.newsletters import (
    fetch_medium_profile,
    fetch_medium_url,
    fetch_substack_profile,
    fetch_substack_url,
)
from super_crawl.adapters.osint import check_username_osint
from super_crawl.adapters.reddit import fetch_reddit_url
from super_crawl.adapters.rss import fetch_rss_url
from super_crawl.adapters.search import multi_search
from super_crawl.adapters.tech_community import (
    fetch_devto_profile,
    fetch_devto_url,
    fetch_huggingface_profile,
    fetch_huggingface_url,
    fetch_lemmy_url,
    fetch_lobsters_url,
    fetch_package_url,
    fetch_stackoverflow_url,
)
from super_crawl.adapters.telegram import fetch_telegram_url
from super_crawl.adapters.threads import fetch_threads_profile, fetch_threads_url
from super_crawl.adapters.tiktok import (
    fetch_tiktok_comments_by_url,
    fetch_tiktok_profile,
    fetch_tiktok_url,
    is_tiktok_url,
)
from super_crawl.adapters.web import extract_structured_url, fetch_web_url
from super_crawl.adapters.x_twitter import fetch_x_profile, fetch_x_url
from super_crawl.adapters.youtube import fetch_youtube_url
from super_crawl.cache import CacheStore
from super_crawl.config import OmniConfig, load_config
from super_crawl.http_client import StealthHttpClient
from super_crawl.models import (
    BatchResult,
    ErrorCode,
    ExtractResult,
    IntelItem,
    OsintReport,
    Platform,
    ResearchReport,
    ScrapeResult,
    SiteMapResult,
)
from super_crawl.watchlist import WatchlistStore, run_watchlist


def detect_platform(url: str) -> Platform:
    """Detect target platform from URL structure."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()

    if any(
        d in host for d in ("x.com", "twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com")
    ):
        return Platform.X
    if "facebook.com" in host or "fb.com" in host or "fb.watch" in host:
        return Platform.FACEBOOK
    if "reddit.com" in host or "redd.it" in host:
        return Platform.REDDIT
    if "bsky.app" in host:
        return Platform.BLUESKY
    if "threads.com" in host or "threads.net" in host:
        return Platform.THREADS
    if "instagram.com" in host or host == "instagr.am":
        return Platform.INSTAGRAM
    if host in ("t.me", "telegram.me") or host.endswith(".t.me"):
        return Platform.TELEGRAM
    if "youtube.com" in host or "youtu.be" in host:
        return Platform.YOUTUBE
    if is_tiktok_url(url):
        return Platform.TIKTOK
    if host.endswith(".substack.com") or host == "substack.com" or host.endswith(".substack.org"):
        return Platform.SUBSTACK
    if host == "medium.com" or host.endswith(".medium.com"):
        return Platform.MEDIUM
    if "linkedin.com" in host:
        return Platform.LINKEDIN
    if "bilibili.com" in host or host == "b23.tv":
        return Platform.BILIBILI
    if "huggingface.co" in host or host == "hf.co":
        return Platform.HUGGINGFACE
    if host == "dev.to":
        return Platform.DEVTO
    if (
        host == "stackoverflow.com"
        or host.endswith(".stackexchange.com")
        or host in ("superuser.com", "serverfault.com", "askubuntu.com")
    ):
        return Platform.STACKOVERFLOW
    if host == "lobste.rs":
        return Platform.LOBSTERS
    if host in (
        "lemmy.world",
        "lemmy.ml",
        "beehaw.org",
        "sh.itjust.works",
        "programming.dev",
    ) or re_lemmy(path):
        return Platform.LEMMY
    if "pypi.org" in host or "npmjs.com" in host or "registry.npmjs.org" in host:
        return Platform.PACKAGE
    if host == "github.com" or host == "www.github.com":
        return Platform.GITHUB
    if host.endswith(".wikipedia.org"):
        return Platform.WIKIPEDIA
    if is_google_news_article_url(url):
        return Platform.WEB
    if (
        path.endswith((".rss", ".xml", ".atom", "/rss", "/rss/", "/feed", "/feed/"))
        or "/rss/search" in path
        or "/rss/topics" in path
    ):
        return Platform.RSS
    return Platform.WEB


def re_lemmy(path: str) -> bool:
    """Detect federated Lemmy paths `/c/<community>` or numeric `/post/<id>` without catching blog slugs."""
    if path.startswith("/c/"):
        parts = [part for part in path.split("/") if part]
        return len(parts) >= 2
    return bool(re.match(r"^/post/\d+(?:$|/)", path))


class OmniClient:
    """High-level async client used by CLI, MCP server, and Python callers."""

    def __init__(self, config: OmniConfig | None = None) -> None:
        self.config = config or load_config()
        self.http = StealthHttpClient(
            timeout=self.config.request_timeout_seconds,
            proxy_url=self.config.proxy_url,
        )
        self.ctx = AdapterContext(config=self.config, http=self.http)
        self.cache = CacheStore(self.config.db_path)
        self.watchlists = WatchlistStore(self.config.watchlist_file)

    def _cache_and_archive(
        self,
        key: str,
        query_or_url: str,
        res: ScrapeResult,
        *,
        use_cache: bool,
    ) -> None:
        if not res.ok:
            return
        self.cache.index_items(res.items)
        # Never cache live stateful `os1_` tokens into TTL cache (re-calling without cursor should start fresh or use explicit cursor checkpoint).
        if use_cache and not (res.next_cursor and res.next_cursor.startswith("os1_")):
            self.cache.set(
                key,
                res.platform.value,
                query_or_url,
                res.model_dump(mode="json"),
                self.config.cache_ttl_seconds,
            )

    async def fetch(
        self,
        url: str,
        *,
        limit: int = 20,
        use_cache: bool = True,
        prefer_jina: bool = False,
    ) -> ScrapeResult:
        """Auto-detect platform from URL and extract normalized intel without login."""
        key = CacheStore.make_key("fetch", url, {"limit": limit, "prefer_jina": prefer_jina})
        if use_cache and (cached := self.cache.get(key)):
            res = ScrapeResult.model_validate(cached)
            res.cached = True
            return res

        target_url = url
        if is_google_news_article_url(url):
            decoded = await decode_google_news_url(self.ctx, url)
            if decoded != url:
                target_url = decoded

        platform = detect_platform(target_url)
        if platform == Platform.X:
            res = await fetch_x_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.FACEBOOK:
            res = await fetch_facebook_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.REDDIT:
            res = await fetch_reddit_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.BLUESKY:
            res = await fetch_bluesky_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.THREADS:
            res = await fetch_threads_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.INSTAGRAM:
            res = await fetch_instagram_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.TELEGRAM:
            res = await fetch_telegram_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.YOUTUBE:
            res = await fetch_youtube_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.TIKTOK:
            res = await fetch_tiktok_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.SUBSTACK:
            res = await fetch_substack_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.MEDIUM:
            res = await fetch_medium_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.LINKEDIN:
            res = await fetch_linkedin_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.BILIBILI:
            res = await fetch_bilibili_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.HUGGINGFACE:
            res = await fetch_huggingface_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.DEVTO:
            res = await fetch_devto_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.STACKOVERFLOW:
            res = await fetch_stackoverflow_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.LOBSTERS:
            res = await fetch_lobsters_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.LEMMY:
            res = await fetch_lemmy_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.PACKAGE:
            res = await fetch_package_url(self.ctx, target_url)
        elif platform == Platform.GITHUB:
            res = await fetch_github_url(self.ctx, target_url, limit=limit)
        elif platform == Platform.WIKIPEDIA:
            res = await fetch_wikipedia_url(self.ctx, target_url)
        elif platform == Platform.RSS:
            res = await fetch_rss_url(self.ctx, target_url, limit=limit)
        else:
            res = await fetch_web_url(self.ctx, target_url, prefer_jina=prefer_jina)

        self._cache_and_archive(key, url, res, use_cache=use_cache)
        return res

    async def fetch_batch(
        self,
        urls: list[str],
        *,
        limit: int = 10,
        concurrency: int = 5,
        use_cache: bool = True,
    ) -> BatchResult:
        """Fetch multiple URLs concurrently with bounded semaphore."""
        sem = asyncio.Semaphore(max(1, min(concurrency, 12)))

        async def _one(target: str) -> ScrapeResult:
            async with sem:
                return await self.fetch(target, limit=limit, use_cache=use_cache)

        results = list(await asyncio.gather(*(_one(u) for u in urls)))
        succeeded = sum(1 for r in results if r.ok)
        return BatchResult(
            total=len(results),
            succeeded=succeeded,
            failed=len(results) - succeeded,
            results=results,
        )

    async def profile(
        self,
        platform: Platform,
        handle: str,
        *,
        limit: int = 20,
        cursor: str | None = None,
        max_pages: int = 1,
        use_cache: bool = True,
    ) -> ScrapeResult:
        """Fetch a public profile and recent posts for a given platform + handle."""
        clean = handle.lstrip("@").strip()
        key = CacheStore.make_key(
            "profile",
            f"{platform.value}:{clean}",
            {"limit": limit, "cursor": cursor, "max_pages": max_pages},
        )
        if use_cache and (cached := self.cache.get(key)):
            res = ScrapeResult.model_validate(cached)
            res.cached = True
            return res

        if platform == Platform.X:
            res = await fetch_x_profile(
                self.ctx, clean, limit=limit, cursor=cursor, max_pages=max_pages
            )
        elif platform == Platform.BLUESKY:
            res = await fetch_bluesky_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.TELEGRAM:
            res = await fetch_telegram_url(self.ctx, f"https://t.me/s/{clean}", limit=limit)
        elif platform == Platform.REDDIT:
            res = await fetch_reddit_url(
                self.ctx, f"https://www.reddit.com/user/{clean}/submitted", limit=limit
            )
        elif platform == Platform.FACEBOOK:
            res = await fetch_facebook_url(
                self.ctx, f"https://www.facebook.com/{clean}", limit=limit
            )
        elif platform == Platform.YOUTUBE:
            res = await fetch_youtube_url(
                self.ctx, f"https://www.youtube.com/@{clean}", limit=limit
            )
        elif platform == Platform.TIKTOK:
            res = await fetch_tiktok_profile(
                self.ctx, clean, limit=limit, cursor=cursor, max_pages=max_pages, cache=self.cache
            )
        elif platform == Platform.GITHUB:
            res = await fetch_github_url(self.ctx, f"https://github.com/{clean}", limit=limit)
        elif platform == Platform.THREADS:
            res = await fetch_threads_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.INSTAGRAM:
            res = await fetch_instagram_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.SUBSTACK:
            res = await fetch_substack_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.MEDIUM:
            res = await fetch_medium_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.HUGGINGFACE:
            res = await fetch_huggingface_profile(self.ctx, clean, limit=limit)
        elif platform == Platform.DEVTO:
            res = await fetch_devto_profile(self.ctx, clean, limit=limit)
        else:
            res = ScrapeResult(
                ok=False,
                platform=platform,
                query_or_url=clean,
                error_message=f"Platform '{platform.value}' không hỗ trợ tra profile trực tiếp.",
            )

        self._cache_and_archive(key, clean, res, use_cache=use_cache)
        return res

    async def search(
        self,
        query: str,
        *,
        sources: list[str] | None = None,
        limit_per_source: int = 8,
        sort: str = "latest",
        since: str | None = None,
        until: str | None = None,
        timezone: str = "Asia/Ho_Chi_Minh",
        backend: str | None = None,
        cursor: str | None = None,
        max_pages: int = 1,
        use_cache: bool = True,
    ) -> ScrapeResult:
        """Search across social networks and web without login."""
        norm_sources = sorted(
            s.lower().strip() for s in (sources or ["web", "news", "hn", "x", "reddit", "bluesky"])
        )
        key = CacheStore.make_key(
            "search",
            query,
            {
                "sources": norm_sources,
                "limit": limit_per_source,
                "sort": sort,
                "since": since,
                "until": until,
                "tz": timezone,
                "backend": backend,
                "tiktok_search_backend": self.config.tiktok_search_backend,
                "tiktok_browser_stateful": self.config.tiktok_browser_stateful,
                "x_backend": self.config.x_backend,
                "cursor": cursor,
                "max_pages": max_pages,
            },
        )
        if use_cache and (cached := self.cache.get(key)):
            res = ScrapeResult.model_validate(cached)
            res.cached = True
            return res

        res = await multi_search(
            self.ctx,
            query,
            sources=norm_sources,
            limit_per_source=limit_per_source,
            sort=sort,
            since=since,
            until=until,
            timezone=timezone,
            backend=backend,
            cursor=cursor,
            max_pages=max_pages,
            cache=self.cache,
        )
        self._cache_and_archive(key, query, res, use_cache=use_cache)
        return res

    async def comments(
        self,
        url: str,
        *,
        limit: int = 20,
        cursor: str | None = None,
        include_replies: bool = False,
        max_pages: int = 3,
        use_cache: bool = True,
    ) -> ScrapeResult:
        """Fetch comments for a supported social post/video URL (e.g. TikTok)."""
        key = CacheStore.make_key(
            "comments",
            url,
            {
                "limit": limit,
                "cursor": cursor,
                "include_replies": include_replies,
                "max_pages": max_pages,
            },
        )
        if use_cache and (cached := self.cache.get(key)):
            res = ScrapeResult.model_validate(cached)
            res.cached = True
            return res

        if is_tiktok_url(url):
            res = await fetch_tiktok_comments_by_url(
                self.ctx,
                url,
                limit=limit,
                cursor=cursor,
                include_replies=include_replies,
                max_pages=max_pages,
            )
        else:
            res = ScrapeResult(
                ok=False,
                platform=detect_platform(url),
                query_or_url=url,
                error_code=ErrorCode.UNSUPPORTED,
                error_message="Lệnh `comments` hiện chỉ hỗ trợ URL TikTok video/photo.",
            )
        self._cache_and_archive(key, url, res, use_cache=use_cache)
        return res

    async def research(
        self,
        topic: str,
        *,
        sources: list[str] | None = None,
        limit_per_source: int = 5,
        fetch_top: int = 4,
        use_cache: bool = True,
    ) -> ResearchReport:
        """Search across sources and deep-fetch top relevant URLs into a unified briefing."""
        chosen = sources or ["news", "hn", "github", "wikipedia", "arxiv"]
        search_res = await self.search(
            topic,
            sources=chosen,
            limit_per_source=limit_per_source,
            use_cache=use_cache,
        )
        hits = search_res.items
        preferred = [h for h in hits if "news.google.com/rss/articles" not in h.url]
        fallback = [h for h in hits if "news.google.com/rss/articles" in h.url]
        ordered = (preferred + fallback)[: max(0, fetch_top)]

        fetched_pages: list[ScrapeResult] = []
        if ordered:
            batch = await self.fetch_batch(
                [h.url for h in ordered],
                limit=5,
                concurrency=4,
                use_cache=use_cache,
            )
            fetched_pages = [r for r in batch.results if r.ok]

        return ResearchReport(
            topic=topic,
            sources_used=chosen,
            search_hits=hits,
            fetched_pages=fetched_pages,
            provider_errors=search_res.provider_errors,
        )

    async def run_watchlist(
        self,
        name: str,
        *,
        since: str | None = None,
        until: str | None = None,
        timezone: str = "Asia/Ho_Chi_Minh",
        limit_per_source: int = 15,
        use_cache: bool = True,
    ) -> ScrapeResult:
        """Fetch and filter all sources in a named watchlist."""
        return await run_watchlist(
            self,
            name,
            since=since,
            until=until,
            timezone=timezone,
            limit_per_source=limit_per_source,
            use_cache=use_cache,
        )

    async def map_site(self, url: str, *, limit: int = 100) -> SiteMapResult:
        """Discover URLs on a domain via robots.txt, sitemap.xml, and seed links."""
        return await map_site(self.ctx, url, limit=limit)

    async def crawl(
        self,
        url: str,
        *,
        max_pages: int = 10,
        max_depth: int = 2,
        concurrency: int = 4,
        include_pattern: str | None = None,
    ) -> ScrapeResult:
        """Crawl a website domain politely and extract Markdown per page."""
        res = await crawl_site(
            self.ctx,
            url,
            max_pages=max_pages,
            max_depth=max_depth,
            concurrency=concurrency,
            include_pattern=include_pattern,
        )
        if res.ok:
            self.cache.index_items(res.items)
        return res

    async def extract(
        self,
        url: str,
        *,
        css_selectors: dict[str, str] | None = None,
    ) -> ExtractResult:
        """Extract structured metadata, JSON-LD, links, tables, and CSS selector matches."""
        return await extract_structured_url(self.ctx, url, css_selectors=css_selectors)

    async def feed(
        self,
        url: str,
        *,
        limit: int = 20,
        use_cache: bool = True,
    ) -> ScrapeResult:
        """Fetch and parse any RSS/Atom/RSSHub URL."""
        key = CacheStore.make_key("feed", url, {"limit": limit})
        if use_cache and (cached := self.cache.get(key)):
            res = ScrapeResult.model_validate(cached)
            res.cached = True
            return res
        res = await fetch_rss_url(self.ctx, url, limit=limit)
        self._cache_and_archive(key, url, res, use_cache=use_cache)
        return res

    async def osint(self, username: str) -> OsintReport:
        """Check username presence across 14+ public platforms."""
        return await check_username_osint(self.ctx, username)

    def archive_search(
        self,
        query: str,
        *,
        limit: int = 20,
        platform: str | None = None,
    ) -> ScrapeResult:
        """Full-text search previously scraped items stored offline in SQLite FTS5 archive."""
        items: list[IntelItem] = self.cache.search_archive(query, limit=limit, platform=platform)
        return ScrapeResult(
            ok=bool(items),
            platform=Platform.SEARCH,
            query_or_url=query,
            items=items,
            error_code=ErrorCode.NONE if items else ErrorCode.NO_RESULTS,
            error_message=None if items else "Không có kết quả khớp trong FTS5 archive cục bộ.",
            strategy_used="sqlite_fts5_archive",
            coverage="archive",
            cached=True,
        )

    def health(self) -> list[dict[str, Any]]:
        """Return provider circuit-breaker health records."""
        return self.cache.get_provider_health()

    def reset_health(self) -> int:
        """Clear all provider circuit-breaker cooldowns."""
        return self.cache.reset_provider_health()


SuperCrawlClient = OmniClient
