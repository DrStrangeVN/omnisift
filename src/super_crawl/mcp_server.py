"""MCP Server for super-crawl (16 tools; Antigravity, Codex, Muse, Claude Code, Cursor, HTTP)."""

from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

import argparse  # noqa: E402
import json  # noqa: E402
from typing import Literal  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

from super_crawl.models import OutputFormat, Platform  # noqa: E402
from super_crawl.router import OmniClient  # noqa: E402

mcp = MCPServer(
    "super_crawl_mcp",
    instructions=(
        "Zero-login-first social & web intelligence engine (super-crawl). "
        "Use super_crawl_fetch for single URLs, super_crawl_fetch_batch for concurrent URLs, "
        "super_crawl_search for multi-source search, super_crawl_research for deep briefings, "
        "super_crawl_watchlist_manage / super_crawl_watchlist_run for timezone-filtered watchlists, "
        "super_crawl_map/super_crawl_crawl/super_crawl_extract for sites, super_crawl_osint for username recon, "
        "super_crawl_archive_search for offline FTS5 lookup, and super_crawl_health for circuit-breaker state."
    ),
)

READ_ONLY_EXTERNAL = ToolAnnotations(
    title="Read-only External Scrape",
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

READ_ONLY_LOCAL = ToolAnnotations(
    title="Read-only Local State",
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

LOCAL_STATE_WRITE = ToolAnnotations(
    title="Local Watchlist/Health Update",
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


class FetchInput(BaseModel):
    """Input parameters for super_crawl_fetch."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(
        ...,
        description="Target URL (X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, RSS, or any website).",
        min_length=5,
    )
    limit: int = Field(default=20, ge=1, le=100, description="Max items to return.")
    prefer_jina: bool = Field(
        default=False,
        description="Prefer r.jina.ai Markdown reader first on general web pages.",
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class BatchFetchInput(BaseModel):
    """Input parameters for super_crawl_fetch_batch."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    urls: list[str] = Field(
        ..., description="List of URLs to fetch concurrently.", min_length=1, max_length=25
    )
    limit: int = Field(default=10, ge=1, le=50)
    concurrency: int = Field(default=5, ge=1, le=12)
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class ProfileInput(BaseModel):
    """Input parameters for super_crawl_profile."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    platform: Literal[
        "x",
        "bluesky",
        "threads",
        "instagram",
        "telegram",
        "reddit",
        "facebook",
        "youtube",
        "tiktok",
        "substack",
        "medium",
        "huggingface",
        "devto",
        "github",
    ] = Field(
        ...,
        description="Target social/developer platform.",
    )
    handle: str = Field(
        ..., description="Username, handle, or page slug (with or without @).", min_length=1
    )
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(
        default=None, description="Pagination cursor returned by FxEmbed v2."
    )
    max_pages: int = Field(default=1, ge=1, le=5, description="Max timeline pages to pull.")
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class SearchInput(BaseModel):
    """Input parameters for super_crawl_search."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(..., description="Search query keywords.", min_length=1)
    sources: list[
        Literal[
            "web",
            "news",
            "hn",
            "github",
            "wikipedia",
            "arxiv",
            "mastodon",
            "huggingface",
            "devto",
            "stackoverflow",
            "lobsters",
            "lemmy",
            "podcasts",
            "packages",
            "substack",
            "medium",
            "threads",
            "instagram",
            "linkedin",
            "bilibili",
            "x",
            "facebook",
            "reddit",
            "bluesky",
            "telegram",
            "youtube",
            "tiktok",
            "all",
        ]
    ] = Field(
        default=["web", "news", "hn", "x", "reddit", "bluesky"],
        description="Platforms to fan out search across without login.",
    )
    limit_per_source: int = Field(default=8, ge=1, le=25)
    sort: Literal["latest", "top"] = Field(default="latest")
    since: str | None = Field(
        default=None,
        description="Optional time window start ('today', 'morning', '24h', '7d', 'YYYY-MM-DD', or ISO).",
    )
    until: str | None = Field(
        default=None, description="Optional window end ('YYYY-MM-DD' or ISO)."
    )
    timezone: str = Field(
        default="Asia/Ho_Chi_Minh", description="IANA timezone for local windows."
    )
    backend: (
        Literal[
            "auto",
            "session",
            "official",
            "public",
            "browser",
            "opencli",
            "service",
            "web",
            "archive",
        ]
        | None
    ) = Field(
        default=None,
        description="Optional backend override for X/TikTok search (default respects config).",
    )
    cursor: str | None = Field(default=None, description="Optional pagination cursor.")
    max_pages: int = Field(
        default=1, ge=1, le=5, description="Max pagination pages (when supported)."
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class ResearchInput(BaseModel):
    """Input parameters for super_crawl_research."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    topic: str = Field(
        ...,
        description="Topic or question to research across sources + deep page fetch.",
        min_length=1,
    )
    sources: list[
        Literal[
            "web",
            "news",
            "hn",
            "github",
            "wikipedia",
            "arxiv",
            "mastodon",
            "x",
            "facebook",
            "reddit",
            "bluesky",
            "telegram",
            "youtube",
            "tiktok",
            "threads",
            "instagram",
            "substack",
            "medium",
            "linkedin",
            "bilibili",
            "huggingface",
            "devto",
            "stackoverflow",
            "lobsters",
            "lemmy",
            "podcasts",
            "packages",
            "all",
        ]
    ] = Field(default=["news", "hn", "github", "wikipedia", "arxiv"])
    limit_per_source: int = Field(default=5, ge=1, le=15)
    fetch_top: int = Field(
        default=3, ge=0, le=8, description="Number of top search hits to fetch in full."
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class WatchlistManageInput(BaseModel):
    """Input parameters for super_crawl_watchlist_manage."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    action: Literal["list", "add", "remove"] = Field(...)
    name: str | None = Field(default=None, description="Watchlist name (required for add/remove).")
    platform: (
        Literal[
            "x",
            "bluesky",
            "threads",
            "instagram",
            "telegram",
            "reddit",
            "youtube",
            "tiktok",
            "substack",
            "medium",
            "huggingface",
            "devto",
            "github",
            "rss",
        ]
        | None
    ) = Field(
        default=None,
        description="Platform (required for add).",
    )
    target: str | None = Field(default=None, description="Handle, channel slug, or RSS URL.")
    label: str | None = Field(default=None, description="Optional human-readable label.")


class WatchlistRunInput(BaseModel):
    """Input parameters for super_crawl_watchlist_run."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(..., description="Watchlist name to fetch.", min_length=1)
    since: str | None = Field(
        default=None,
        description="Window start ('today', 'morning', '24h', '7d', 'YYYY-MM-DD', or ISO).",
    )
    until: str | None = Field(default=None)
    timezone: str = Field(default="Asia/Ho_Chi_Minh")
    limit_per_source: int = Field(default=15, ge=1, le=50)
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class CommentsInput(BaseModel):
    """Input parameters for super_crawl_comments."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(
        ..., description="Target TikTok video/photo URL to read comments from.", min_length=5
    )
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, description="Pagination cursor.")
    include_replies: bool = Field(
        default=False,
        description="Collect root comments and reply threads via stateful Chrome Bridge.",
    )
    max_pages: int = Field(
        default=3,
        ge=1,
        le=20,
        description="Maximum upstream pages per call; resume using next_cursor.",
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class HealthInput(BaseModel):
    """Input parameters for super_crawl_health."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reset: bool = Field(default=False, description="Set True to clear active provider cooldowns.")


class MapInput(BaseModel):
    """Input parameters for super_crawl_map."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(..., description="Base website URL to map.", min_length=5)
    limit: int = Field(default=100, ge=1, le=500)
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)


class CrawlInput(BaseModel):
    """Input parameters for super_crawl_crawl."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(..., description="Seed URL for polite same-domain BFS crawl.", min_length=5)
    max_pages: int = Field(default=10, ge=1, le=50)
    max_depth: int = Field(default=2, ge=0, le=4)
    concurrency: int = Field(default=4, ge=1, le=8)
    include_pattern: str | None = Field(default=None, description="Optional regex filter for URLs.")
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)


class ExtractInput(BaseModel):
    """Input parameters for super_crawl_extract."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(..., description="Target web page URL.", min_length=5)
    css_selectors: dict[str, str] | None = Field(
        default=None,
        description="Optional mapping of field name -> CSS selector (e.g. {'headings': 'h2'}).",
    )
    response_format: OutputFormat = Field(default=OutputFormat.JSON)


class FeedInput(BaseModel):
    """Input parameters for super_crawl_feed."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(..., description="RSS, Atom, or RSSHub feed URL.", min_length=5)
    limit: int = Field(default=20, ge=1, le=100)
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)
    use_cache: bool = Field(default=True)


class OsintInput(BaseModel):
    """Input parameters for super_crawl_osint."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    username: str = Field(
        ..., description="Target username to check across 14+ platforms.", min_length=1
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)


class ArchiveSearchInput(BaseModel):
    """Input parameters for super_crawl_archive_search."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(
        ..., description="Full-text query against local SQLite FTS5 archive.", min_length=1
    )
    limit: int = Field(default=20, ge=1, le=100)
    platform: str | None = Field(
        default=None, description="Optional platform filter (e.g. 'x', 'github')."
    )
    response_format: OutputFormat = Field(default=OutputFormat.MARKDOWN)


@mcp.tool(name="super_crawl_fetch", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_fetch(params: FetchInput) -> str:
    """Fetch a post, GitHub repo/issue, Wikipedia article, profile, feed, or web page without login."""
    client = OmniClient()
    res = await client.fetch(
        params.url,
        limit=params.limit,
        use_cache=params.use_cache,
        prefer_jina=params.prefer_jina,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_fetch_batch", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_fetch_batch(params: BatchFetchInput) -> str:
    """Fetch multiple URLs concurrently without login into one combined report."""
    client = OmniClient()
    res = await client.fetch_batch(
        params.urls,
        limit=params.limit,
        concurrency=params.concurrency,
        use_cache=params.use_cache,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_profile", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_profile(params: ProfileInput) -> str:
    """Fetch a public profile and timeline (FxEmbed v2 on X with cursor pagination) without login."""
    client = OmniClient()
    res = await client.profile(
        Platform(params.platform),
        params.handle,
        limit=params.limit,
        cursor=params.cursor,
        max_pages=params.max_pages,
        use_cache=params.use_cache,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_search", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_search(params: SearchInput) -> str:
    """Search across social networks, news, HN, GitHub, Wikipedia, arXiv, and web with optional time windows."""
    client = OmniClient()
    res = await client.search(
        params.query,
        sources=list(params.sources),
        limit_per_source=params.limit_per_source,
        sort=params.sort,
        since=params.since,
        until=params.until,
        timezone=params.timezone,
        backend=params.backend,
        cursor=params.cursor,
        max_pages=params.max_pages,
        use_cache=params.use_cache,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_research", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_research(params: ResearchInput) -> str:
    """Run multi-source search plus concurrent full-page fetching into one consolidated briefing."""
    client = OmniClient()
    report = await client.research(
        params.topic,
        sources=list(params.sources),
        limit_per_source=params.limit_per_source,
        fetch_top=params.fetch_top,
        use_cache=params.use_cache,
    )
    return (
        report.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else report.to_markdown()
    )


@mcp.tool(name="super_crawl_watchlist_manage", annotations=LOCAL_STATE_WRITE)
async def super_crawl_watchlist_manage(params: WatchlistManageInput) -> str:
    """List, add, or remove tracked social/feed accounts inside persistent watchlists."""
    client = OmniClient()
    if params.action == "list":
        lists = {
            k: [e.model_dump(mode="json") for e in v]
            for k, v in client.watchlists.list_watchlists().items()
        }
        return json.dumps(lists, indent=2, ensure_ascii=False)
    if not params.name or not params.target:
        return json.dumps(
            {"ok": False, "error": "'name' and 'target' are required for add/remove."}
        )
    if params.action == "add":
        if not params.platform:
            return json.dumps({"ok": False, "error": "'platform' is required for add."})
        entries = client.watchlists.add_entry(
            params.name, Platform(params.platform), params.target, label=params.label
        )
        return json.dumps(
            {
                "ok": True,
                "watchlist": params.name,
                "entries": [e.model_dump(mode="json") for e in entries],
            },
            indent=2,
            ensure_ascii=False,
        )
    entries = client.watchlists.remove_entry(params.name, params.target)
    return json.dumps(
        {
            "ok": True,
            "watchlist": params.name,
            "entries": [e.model_dump(mode="json") for e in entries],
        },
        indent=2,
        ensure_ascii=False,
    )


@mcp.tool(name="super_crawl_watchlist_run", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_watchlist_run(params: WatchlistRunInput) -> str:
    """Fetch all sources in a watchlist, filter by UTC+7/IANA time window, and archive to FTS5."""
    client = OmniClient()
    res = await client.run_watchlist(
        params.name,
        since=params.since,
        until=params.until,
        timezone=params.timezone,
        limit_per_source=params.limit_per_source,
        use_cache=params.use_cache,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_map", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_map(params: MapInput) -> str:
    """Discover URLs across a website via robots.txt, sitemap.xml, /llms.txt, and seed page links."""
    client = OmniClient()
    res = await client.map_site(params.url, limit=params.limit)
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_crawl", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_crawl(params: CrawlInput) -> str:
    """Crawl a website domain politely via BFS and extract clean Markdown per page."""
    client = OmniClient()
    res = await client.crawl(
        params.url,
        max_pages=params.max_pages,
        max_depth=params.max_depth,
        concurrency=params.concurrency,
        include_pattern=params.include_pattern,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_extract", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_extract(params: ExtractInput) -> str:
    """Extract meta tags, JSON-LD, normalized links, HTML tables, and custom CSS selectors from a URL."""
    client = OmniClient()
    res = await client.extract(params.url, css_selectors=params.css_selectors)
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_feed", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_feed(params: FeedInput) -> str:
    """Parse any RSS, Atom, or RSSHub feed URL into normalized posts."""
    client = OmniClient()
    res = await client.feed(params.url, limit=params.limit, use_cache=params.use_cache)
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_osint", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_osint(params: OsintInput) -> str:
    """Check whether a username exists across 22 public platforms without login."""
    client = OmniClient()
    report = await client.osint(params.username)
    return (
        report.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else report.to_markdown()
    )


@mcp.tool(name="super_crawl_archive_search", annotations=READ_ONLY_LOCAL)
async def super_crawl_archive_search(params: ArchiveSearchInput) -> str:
    """Full-text search previously scraped items stored offline in local SQLite FTS5 archive."""
    client = OmniClient()
    res = client.archive_search(params.query, limit=params.limit, platform=params.platform)
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_comments", annotations=READ_ONLY_EXTERNAL)
async def super_crawl_comments(params: CommentsInput) -> str:
    """Read comments for a supported social video/post URL (e.g. TikTok) without posting."""
    client = OmniClient()
    res = await client.comments(
        params.url,
        limit=params.limit,
        cursor=params.cursor,
        include_replies=params.include_replies,
        max_pages=params.max_pages,
        use_cache=params.use_cache,
    )
    return (
        res.model_dump_json(indent=2)
        if params.response_format == OutputFormat.JSON
        else res.to_markdown()
    )


@mcp.tool(name="super_crawl_health", annotations=LOCAL_STATE_WRITE)
async def super_crawl_health(params: HealthInput) -> str:
    """Inspect or reset provider circuit-breaker cooldowns."""
    client = OmniClient()
    if params.reset:
        cleared = client.reset_health()
        return json.dumps({"reset": cleared}, indent=2)
    return json.dumps({"providers": client.health()}, indent=2, ensure_ascii=False)


@mcp.tool(name="super_crawl_status", annotations=READ_ONLY_LOCAL)
async def super_crawl_status() -> str:
    """Return local cache/FTS5 archive statistics, runtime readiness, and active zero-login configuration."""
    import shutil

    from super_crawl.adapters.tiktok_browser import get_opencli_bridge_info
    from super_crawl.captcha.store import captcha_status

    client = OmniClient()
    bridge = await get_opencli_bridge_info(client.ctx)
    bridge_ready = bool(bridge.get("bridge_connected") is True)
    return json.dumps(
        {
            "name": "super-crawl",
            "version": "0.7.0",
            "tools_count": 16,
            "supported_platforms_count": len(Platform) - 2,
            "searchable_sources_count": 27,
            "mode": "local-bridge" if bridge_ready else "cloud-zero-login",
            "cache": client.cache.stats(),
            "watchlists_count": len(client.watchlists.list_watchlists()),
            "searxng_url": client.config.searxng_url,
            "rsshub_url": client.config.rsshub_url,
            "nitter_mirrors": client.config.nitter_mirrors,
            "x_backend": client.config.x_backend,
            "x_session_provider": client.config.x_session_provider,
            "tiktok_fetch_backend": client.config.tiktok_fetch_backend,
            "tiktok_search_backend": client.config.tiktok_search_backend,
            "tiktok": {
                "yt_dlp_installed": bool(shutil.which(client.config.yt_dlp_bin)),
                "opencli_installed": bool(bridge.get("installed")),
                "opencli_bridge_connected": bridge_ready,
                "opencli_daemon_version": bridge.get("daemon_version"),
                "opencli_extension_version": bridge.get("extension_version"),
                "tiktok_service_configured": bool(client.config.tiktok_service_url),
            },
            "proxy_configured": bool(client.config.proxy_url),
            "captcha": captcha_status(client.config),
        },
        indent=2,
    )


def main() -> None:
    """Run the super-crawl MCP server over stdio, streamable-http, or sse."""
    parser = argparse.ArgumentParser(description="super-crawl MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse"),
        default="stdio",
        help="MCP transport mode.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for HTTP/SSE transport.")
    parser.add_argument("--port", type=int, default=8000, help="Bind port for HTTP/SSE transport.")
    parser.add_argument(
        "--stateless",
        action="store_true",
        help="Enable stateless JSON responses for streamable-http cloud deployments.",
    )
    args = parser.parse_args()
    if args.transport == "streamable-http":
        mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            stateless_http=args.stateless,
            json_response=args.stateless,
        )
    elif args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
