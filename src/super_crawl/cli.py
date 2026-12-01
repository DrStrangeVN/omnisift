"""Universal CLI for super-crawl — usable by humans, Antigravity, Codex, Muse, Claude Code, and scripts."""

from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

import asyncio  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import typer  # noqa: E402

from super_crawl.config import load_config  # noqa: E402
from super_crawl.exporters import render_items, write_output  # noqa: E402
from super_crawl.models import IntelItem, OutputFormat, Platform  # noqa: E402
from super_crawl.router import OmniClient  # noqa: E402

app = typer.Typer(
    name="super-crawl",
    help=(
        "Zero-login-first social & web intel scraper "
        "(X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, arXiv, Watchlist, Crawler, OSINT)."
    ),
    no_args_is_help=True,
)

watchlist_app = typer.Typer(
    name="watchlist",
    help="Manage and run timezone-filtered watchlists (X, Bluesky, Telegram, Reddit, YouTube, GitHub, RSS).",
    no_args_is_help=True,
)
app.add_typer(watchlist_app, name="watchlist")


def _emit_scrape(
    payload_json: str,
    payload_md: str,
    items: list[IntelItem],
    fmt: OutputFormat,
    out_path: Path | None,
) -> None:
    if fmt in (OutputFormat.JSONL, OutputFormat.CSV):
        rendered = render_items(items, fmt)
    elif fmt == OutputFormat.JSON:
        rendered = payload_json
    else:
        rendered = payload_md
    write_output(rendered, out_path)
    typer.echo(rendered)


@app.command()
def fetch(
    url: str = typer.Argument(
        ...,
        help="Target URL (X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, RSS, or Web).",
    ),
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=100, help="Max items to return."),
    fmt: OutputFormat = typer.Option(
        OutputFormat.JSON, "--format", "-f", help="Output format: json, markdown, jsonl, or csv."
    ),
    out: Path | None = typer.Option(None, "--out", "-o", help="Optional output file path."),
    prefer_jina: bool = typer.Option(
        False, "--jina", help="Prefer r.jina.ai Markdown reader first for web URLs."
    ),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass local SQLite cache."),
) -> None:
    """Fetch a post, repo, profile, channel, feed, or web page without login."""
    client = OmniClient()
    res = asyncio.run(
        client.fetch(url, limit=limit, use_cache=not no_cache, prefer_jina=prefer_jina)
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def batch(
    urls: list[str] = typer.Argument(..., help="Two or more URLs to fetch concurrently."),
    limit: int = typer.Option(10, "--limit", "-n", min=1, max=100),
    concurrency: int = typer.Option(5, "--concurrency", "-c", min=1, max=12),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Fetch multiple URLs concurrently into one normalized batch result."""
    client = OmniClient()
    res = asyncio.run(
        client.fetch_batch(urls, limit=limit, concurrency=concurrency, use_cache=not no_cache)
    )
    all_items = [item for r in res.results for item in r.items]
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), all_items, fmt, out)
    if res.succeeded == 0:
        raise typer.Exit(code=1)


@app.command()
def profile(
    platform: Platform = typer.Argument(
        ...,
        help="Platform: x, bluesky, threads, instagram, telegram, reddit, facebook, youtube, tiktok, substack, medium, huggingface, devto, github.",
    ),
    handle: str = typer.Argument(..., help="Handle or page slug (with or without @)."),
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=100),
    cursor: str | None = typer.Option(None, "--cursor", help="Pagination cursor (FxEmbed v2)."),
    max_pages: int = typer.Option(
        1, "--max-pages", min=1, max=5, help="Max timeline pages to fetch."
    ),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Fetch a public profile and recent posts for a platform."""
    client = OmniClient()
    res = asyncio.run(
        client.profile(
            platform,
            handle,
            limit=limit,
            cursor=cursor,
            max_pages=max_pages,
            use_cache=not no_cache,
        )
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def search(
    query: str = typer.Argument(..., help="Search keywords."),
    sources: str = typer.Option(
        "web,news,hn,x,reddit,bluesky",
        "--sources",
        "-s",
        help="Comma-separated sources (web,news,hn,github,wikipedia,arxiv,mastodon,huggingface,devto,stackoverflow,lobsters,lemmy,podcasts,packages,substack,medium,threads,instagram,linkedin,bilibili,x,facebook,reddit,bluesky,telegram,youtube,tiktok) or 'all'.",
    ),
    limit: int = typer.Option(8, "--limit", "-n", min=1, max=30, help="Max results per source."),
    sort: str = typer.Option(
        "latest", "--sort", help="Sort order for X session backends: latest or top."
    ),
    since: str | None = typer.Option(
        None, "--since", help="Window start: today, morning, 24h, 7d, YYYY-MM-DD, or ISO."
    ),
    until: str | None = typer.Option(
        None, "--until", help="Window end: YYYY-MM-DD or ISO datetime."
    ),
    tz: str = typer.Option(
        "Asia/Ho_Chi_Minh", "--tz", help="Timezone for local date/shortcut resolution."
    ),
    backend: str | None = typer.Option(
        None,
        "--backend",
        help="Explicit backend override (overrides config): auto, session, official, public, browser, opencli, service, web, archive.",
    ),
    cursor: str | None = typer.Option(None, "--cursor", help="Pagination cursor (when supported)."),
    max_pages: int = typer.Option(
        1, "--max-pages", min=1, max=5, help="Max pagination pages (when backend supports it)."
    ),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Search across social platforms, news, tech, and open web without login."""
    src_list = [s.strip() for s in sources.split(",") if s.strip()]
    client = OmniClient()
    res = asyncio.run(
        client.search(
            query,
            sources=src_list,
            limit_per_source=limit,
            sort=sort,
            since=since,
            until=until,
            timezone=tz,
            backend=backend,
            cursor=cursor,
            max_pages=max_pages,
            use_cache=not no_cache,
        )
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def research(
    topic: str = typer.Argument(..., help="Topic to research across search + deep page fetch."),
    sources: str = typer.Option(
        "news,hn,github,wikipedia,arxiv",
        "--sources",
        "-s",
        help="Sources to search before deep-fetching top hits.",
    ),
    limit: int = typer.Option(5, "--limit", "-n", min=1, max=20),
    fetch_top: int = typer.Option(3, "--fetch-top", min=0, max=10, help="Top hits to full-fetch."),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Run multi-source search + concurrent deep fetch into one consolidated research briefing."""
    src_list = [s.strip() for s in sources.split(",") if s.strip()]
    client = OmniClient()
    report = asyncio.run(
        client.research(
            topic,
            sources=src_list,
            limit_per_source=limit,
            fetch_top=fetch_top,
            use_cache=not no_cache,
        )
    )
    all_items = list(report.search_hits) + [
        item for page in report.fetched_pages for item in page.items
    ]
    _emit_scrape(report.model_dump_json(indent=2), report.to_markdown(), all_items, fmt, out)


@watchlist_app.command("list")
def watchlist_list() -> None:
    """List all saved watchlists and tracked targets."""
    client = OmniClient()
    lists = {
        k: [e.model_dump(mode="json") for e in v]
        for k, v in client.watchlists.list_watchlists().items()
    }
    typer.echo(json.dumps(lists, indent=2, ensure_ascii=False))


@watchlist_app.command("add")
def watchlist_add(
    name: str = typer.Argument(..., help="Watchlist name (e.g. 'tech', 'ai')."),
    platform: Platform = typer.Argument(
        ...,
        help=(
            "Platform: x, bluesky, telegram, reddit, facebook, youtube, tiktok, github, "
            "threads, instagram, substack, medium, huggingface, devto, rss."
        ),
    ),
    target: str = typer.Argument(..., help="Handle, channel slug, or RSS URL."),
    label: str | None = typer.Option(None, "--label", "-l", help="Optional display label."),
) -> None:
    """Add an account or feed to a watchlist."""
    client = OmniClient()
    entries = client.watchlists.add_entry(name, platform, target, label=label)
    typer.echo(
        json.dumps(
            {"watchlist": name, "entries": [e.model_dump(mode="json") for e in entries]},
            indent=2,
            ensure_ascii=False,
        )
    )


@watchlist_app.command("remove")
def watchlist_remove(
    name: str = typer.Argument(..., help="Watchlist name."),
    target: str = typer.Argument(..., help="Target handle or URL to remove."),
) -> None:
    """Remove an entry from a watchlist."""
    client = OmniClient()
    entries = client.watchlists.remove_entry(name, target)
    typer.echo(
        json.dumps(
            {"watchlist": name, "entries": [e.model_dump(mode="json") for e in entries]},
            indent=2,
            ensure_ascii=False,
        )
    )


@watchlist_app.command("run")
def watchlist_run(
    name: str = typer.Argument(..., help="Watchlist name to fetch."),
    since: str | None = typer.Option(
        None, "--since", help="today, morning, 24h, 7d, YYYY-MM-DD, or ISO."
    ),
    until: str | None = typer.Option(None, "--until", help="YYYY-MM-DD or ISO datetime."),
    tz: str = typer.Option("Asia/Ho_Chi_Minh", "--tz", help="Timezone for window filtering."),
    limit: int = typer.Option(15, "--limit", "-n", min=1, max=50, help="Max items per source."),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Fetch all sources in a watchlist, filter by timezone window, and archive to FTS5."""
    client = OmniClient()
    res = asyncio.run(
        client.run_watchlist(
            name,
            since=since,
            until=until,
            timezone=tz,
            limit_per_source=limit,
            use_cache=not no_cache,
        )
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command("map")
def map_cmd(
    url: str = typer.Argument(..., help="Base website URL to map."),
    limit: int = typer.Option(100, "--limit", "-n", min=1, max=500),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Discover URLs on a website via robots.txt, sitemap.xml, and seed page links."""
    client = OmniClient()
    res = asyncio.run(client.map_site(url, limit=limit))
    rendered = res.model_dump_json(indent=2) if fmt == OutputFormat.JSON else res.to_markdown()
    write_output(rendered, out)
    typer.echo(rendered)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def crawl(
    url: str = typer.Argument(..., help="Seed URL for same-domain BFS crawl."),
    max_pages: int = typer.Option(10, "--max-pages", "-n", min=1, max=100),
    depth: int = typer.Option(2, "--depth", "-d", min=0, max=5),
    concurrency: int = typer.Option(4, "--concurrency", "-c", min=1, max=8),
    include: str | None = typer.Option(None, "--include", help="Optional regex filter for URLs."),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Crawl a website domain politely and extract clean Markdown per page."""
    client = OmniClient()
    res = asyncio.run(
        client.crawl(
            url,
            max_pages=max_pages,
            max_depth=depth,
            concurrency=concurrency,
            include_pattern=include,
        )
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def extract(
    url: str = typer.Argument(..., help="Target web page URL."),
    css: list[str] = typer.Option(
        [], "--css", help="Custom selector pair 'name=selector' (repeatable)."
    ),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Extract meta tags, JSON-LD, links, tables, and custom CSS selectors."""
    selectors: dict[str, str] = {}
    for pair in css:
        if "=" in pair:
            name, sel = pair.split("=", 1)
            selectors[name.strip()] = sel.strip()
    client = OmniClient()
    res = asyncio.run(client.extract(url, css_selectors=selectors or None))
    rendered = res.model_dump_json(indent=2) if fmt == OutputFormat.JSON else res.to_markdown()
    write_output(rendered, out)
    typer.echo(rendered)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def feed(
    url: str = typer.Argument(..., help="RSS, Atom, or RSSHub feed URL."),
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=100),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Parse an RSS/Atom/RSSHub feed cleanly."""
    client = OmniClient()
    res = asyncio.run(client.feed(url, limit=limit, use_cache=not no_cache))
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command()
def osint(
    username: str = typer.Argument(..., help="Username to check across 14+ public platforms."),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Run zero-login cross-platform username reconnaissance."""
    client = OmniClient()
    report = asyncio.run(client.osint(username))
    rendered = (
        report.model_dump_json(indent=2) if fmt == OutputFormat.JSON else report.to_markdown()
    )
    write_output(rendered, out)
    typer.echo(rendered)


@app.command("archive-search")
def archive_search(
    query: str = typer.Argument(..., help="Full-text query against local SQLite FTS5 archive."),
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=100),
    platform: Platform | None = typer.Option(None, "--platform", "-p"),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
) -> None:
    """Search previously scraped intel stored offline in ~/.super-crawl/cache.db (FTS5)."""
    client = OmniClient()
    res = client.archive_search(query, limit=limit, platform=platform.value if platform else None)
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)


@app.command()
def comments(
    url: str = typer.Argument(..., help="TikTok video/photo URL to read comments from."),
    limit: int = typer.Option(20, "--limit", "-n", min=1, max=100),
    cursor: str | None = typer.Option(None, "--cursor", help="Pagination cursor."),
    include_replies: bool = typer.Option(
        False, "--include-replies", help="Read reply threads as well as root comments."
    ),
    max_pages: int = typer.Option(3, "--max-pages", min=1, max=20),
    fmt: OutputFormat = typer.Option(OutputFormat.JSON, "--format", "-f"),
    out: Path | None = typer.Option(None, "--out", "-o"),
    no_cache: bool = typer.Option(False, "--no-cache"),
) -> None:
    """Fetch comments for a supported video/post URL (read-only)."""
    client = OmniClient()
    res = asyncio.run(
        client.comments(
            url,
            limit=limit,
            cursor=cursor,
            include_replies=include_replies,
            max_pages=max_pages,
            use_cache=not no_cache,
        )
    )
    _emit_scrape(res.model_dump_json(indent=2), res.to_markdown(), res.items, fmt, out)
    if not res.ok:
        raise typer.Exit(code=1)


@app.command("captcha-jobs")
def captcha_jobs(
    run_due: bool = typer.Option(
        False, "--run-due", help="Resume due jobs; may use configured paid providers."
    ),
    watch: bool = typer.Option(False, "--watch", help="Poll due jobs until interrupted."),
) -> None:
    """List paused browser jobs or run bounded recovery retries in the foreground."""
    from super_crawl.captcha.worker import job_summaries
    from super_crawl.captcha.worker import run_due as resume_due

    client = OmniClient()

    async def worker():
        while True:
            data = await resume_due(client) if run_due or watch else job_summaries(client.config)
            typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
            if not watch or (data and data[0].get("status") == "not_ready"):
                return
            await asyncio.sleep(30)

    asyncio.run(worker())


@app.command("captcha-setup")
def captcha_setup(
    provider: str = typer.Option(
        "local", "--provider", help="local (free), sadcaptcha or 2captcha"
    ),
) -> None:
    """Save a provider key privately and enable bounded automatic recovery."""
    import os
    import tempfile

    if provider not in ("local", "sadcaptcha", "2captcha"):
        raise typer.BadParameter("provider must be local, sadcaptcha or 2captcha")
    key = typer.prompt("Provider API key", hide_input=True).strip() if provider != "local" else None
    if provider != "local" and not key:
        raise typer.BadParameter("API key must not be empty")
    config = load_config()
    path = config.config_file
    existing = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(existing, dict):
        raise typer.BadParameter("Existing config must be a JSON object")
    if key:
        existing["sadcaptcha_api_key" if provider == "sadcaptcha" else "twocaptcha_api_key"] = key
    existing["captcha_allow_paid"] = provider != "local"
    if provider == "local":
        existing["captcha_fallback"] = "none"
    existing["captcha_mode"] = "auto"
    existing["captcha_primary"] = provider
    fd, name = tempfile.mkstemp(prefix=".captcha-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(existing, stream, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    typer.echo(
        "Local recovery enabled without API key; paid providers disabled."
        if provider == "local"
        else "Key saved with private permissions. Automatic recovery enabled; no provider request made."
    )


@app.command()
def health(
    reset: bool = typer.Option(
        False, "--reset", help="Reset all provider circuit-breaker cooldowns."
    ),
) -> None:
    """Inspect or reset provider circuit-breaker health states."""
    client = OmniClient()
    if reset:
        cleared = client.reset_health()
        typer.echo(json.dumps({"reset": cleared}, indent=2))
        return
    typer.echo(json.dumps({"providers": client.health()}, indent=2, ensure_ascii=False))


@app.command()
def doctor() -> None:
    """Inspect environment, cache/archive stats, configured endpoints, and MCP readiness."""
    cfg = load_config()
    client = OmniClient(cfg)
    cache_stats = client.cache.stats()
    repo_root = Path(__file__).resolve().parents[2]

    yt_dlp_path = shutil.which(cfg.yt_dlp_bin)
    yt_dlp_ver: str | None = None
    if yt_dlp_path:
        try:
            ver_out = subprocess.run(
                [yt_dlp_path, "--version"], capture_output=True, text=True, timeout=5
            )
            if ver_out.returncode == 0:
                yt_dlp_ver = ver_out.stdout.strip()
        except Exception:
            pass

    opencli_path = shutil.which(cfg.opencli_bin)
    opencli_bridge_connected = False
    opencli_daemon_version: str | None = None
    opencli_extension_version: str | None = None
    if opencli_path:
        try:
            st_out = subprocess.run(
                [opencli_path, "daemon", "status"], capture_output=True, text=True, timeout=3
            )
            if st_out.returncode == 0 and st_out.stdout.strip():
                st_json = json.loads(st_out.stdout)
                st_data = st_json.get("data") if isinstance(st_json.get("data"), dict) else st_json
                if isinstance(st_data, dict):
                    opencli_bridge_connected = bool(st_data.get("extensionConnected"))
                    if st_data.get("daemonVersion"):
                        opencli_daemon_version = str(st_data.get("daemonVersion"))
                    if st_data.get("extensionVersion"):
                        opencli_extension_version = str(st_data.get("extensionVersion"))
                    elif isinstance(st_data.get("profiles"), list) and st_data["profiles"]:
                        p0 = st_data["profiles"][0]
                        if isinstance(p0, dict) and p0.get("extensionVersion"):
                            opencli_extension_version = str(p0.get("extensionVersion"))
        except Exception:
            pass

    storage_state_ok = bool(
        cfg.tiktok_storage_state_path and Path(cfg.tiktok_storage_state_path).expanduser().exists()
    )

    report = {
        "super_crawl_version": "0.7.0",
        "version": "0.7.0",
        "python": sys.version.split()[0],
        "repo_root": str(repo_root),
        "super_crawl_bin": shutil.which("super-crawl") or "run via: uv run super-crawl",
        "super_crawl_mcp_bin": shutil.which("super-crawl-mcp") or "run via: uv run super-crawl-mcp",
        "config_file": str(cfg.config_file),
        "cache_db": str(cfg.db_path),
        "cache_stats": cache_stats,
        "watchlists_count": len(client.watchlists.list_watchlists()),
        "proxy_configured": bool(cfg.proxy_url),
        "searxng_url": cfg.searxng_url,
        "rsshub_url": cfg.rsshub_url,
        "nitter_mirrors": cfg.nitter_mirrors,
        "x_backend": cfg.x_backend,
        "x_session_provider": cfg.x_session_provider,
        "twitter_cli_available": bool(shutil.which(cfg.twitter_cli_bin)),
        "x_bearer_configured": bool(cfg.x_bearer_token),
        "tiktok": {
            "fetch_backend": cfg.tiktok_fetch_backend,
            "search_backend": cfg.tiktok_search_backend,
            "yt_dlp_installed": bool(yt_dlp_path),
            "yt_dlp_version": yt_dlp_ver,
            "opencli_installed": bool(opencli_path),
            "opencli_bridge_connected": opencli_bridge_connected,
            "opencli_daemon_version": opencli_daemon_version,
            "opencli_extension_version": opencli_extension_version,
            "opencli_browser_capture_available": opencli_bridge_connected,
            "tiktok_api_installed": importlib.util.find_spec("TikTokApi") is not None,
            "tiktok_service_configured": bool(cfg.tiktok_service_url),
            "tiktok_service_flavor": cfg.tiktok_service_flavor,
            "tiktok_storage_state_configured": storage_state_ok,
            "tiktok_ms_token_configured": bool(cfg.tiktok_ms_token),
        },
        "optional_cookies_configured": {
            "x_auth_token": bool(cfg.x_auth_token),
            "x_ct0": bool(cfg.x_ct0),
            "facebook_cookie": bool(cfg.facebook_cookie),
        },
    }
    typer.echo(json.dumps(report, indent=2, ensure_ascii=False))


@app.command("mcp-config")
def mcp_config(
    client_name: str = typer.Option(
        "all",
        "--client",
        "-c",
        help="Target app: antigravity, codex, muse, claude, cursor, or all.",
    ),
) -> None:
    """Print copy-paste MCP & CLI config snippets for local and Muse online agents."""
    repo_root = str(Path(__file__).resolve().parents[2])
    local_bin = shutil.which("super-crawl-mcp") or "/Users/steven/.local/bin/super-crawl-mcp"
    uvx_github = "uvx --from git+https://github.com/DrStrangeVN/super-crawl"

    configs = {
        "antigravity_claude_cursor_json": {
            "mcpServers": {
                "super-crawl": {
                    "command": local_bin,
                    "args": ["--transport", "stdio"],
                }
            }
        },
        "codex_toml": (
            f'[mcp_servers.super-crawl]\ncommand = "{local_bin}"\nargs = ["--transport", "stdio"]\n'
        ),
        "muse_local_and_online": {
            "muse_local_mcp_stdio": {
                "command": local_bin,
                "args": ["--transport", "stdio"],
                "env": {"SUPER_CRAWL_TIKTOK_SEARCH_BACKEND": "auto"},
            },
            "muse_online_mcp_stdio": {
                "command": "uvx",
                "args": [
                    "--from",
                    "git+https://github.com/DrStrangeVN/super-crawl",
                    "super-crawl-mcp",
                ],
                "env": {"SUPER_CRAWL_TIKTOK_SEARCH_BACKEND": "web"},
            },
            "muse_online_streamable_http": (
                f"uv --directory {repo_root} run super-crawl-mcp --transport streamable-http --host 0.0.0.0 --port 8000 --stateless"
            ),
            "cli_examples": [
                f'{uvx_github} super-crawl search "AI agents" --sources all --backend web --format markdown',
                f'{uvx_github} super-crawl search "macOS tips" --sources tiktok --backend web --limit 5 --format markdown',
                f'{uvx_github} super-crawl fetch "https://x.com/jack/status/20" --format json',
            ],
        },
    }
    key_map = {
        "antigravity": "antigravity_claude_cursor_json",
        "claude": "antigravity_claude_cursor_json",
        "cursor": "antigravity_claude_cursor_json",
        "codex": "codex_toml",
        "muse": "muse_local_and_online",
    }
    sel = client_name.lower().strip()
    if sel in key_map:
        val = configs[key_map[sel]]
        typer.echo(val if isinstance(val, str) else json.dumps(val, indent=2, ensure_ascii=False))
    else:
        typer.echo(json.dumps(configs, indent=2, ensure_ascii=False))


@app.command("cache-clear")
def cache_clear(
    include_archive: bool = typer.Option(
        False, "--archive", help="Also wipe persistent FTS5 archive."
    ),
) -> None:
    """Clear TTL cache (and optionally FTS5 archive) in ~/.super-crawl/cache.db."""
    client = OmniClient()
    removed = client.cache.clear()
    payload: dict[str, int] = {"cleared_cache": removed}
    if include_archive:
        payload["cleared_archive"] = client.cache.clear_archive()
    typer.echo(json.dumps(payload))


if __name__ == "__main__":
    app()
