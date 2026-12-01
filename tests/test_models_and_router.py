"""Tests for unified models, SQLite TTL cache, FTS5 archive, exporters, and router."""

from __future__ import annotations

from pathlib import Path

from super_crawl.cache import CacheStore
from super_crawl.exporters import render_items, write_output
from super_crawl.models import AuthorInfo, IntelItem, OutputFormat, Platform, ScrapeResult
from super_crawl.router import detect_platform


def test_detect_platform_urls() -> None:
    assert detect_platform("https://x.com/openai/status/123456") == Platform.X
    assert detect_platform("https://twitter.com/elonmusk") == Platform.X
    assert detect_platform("https://fxtwitter.com/user/status/1") == Platform.X
    assert detect_platform("https://www.facebook.com/nintendo") == Platform.FACEBOOK
    assert detect_platform("https://www.reddit.com/r/Python/top") == Platform.REDDIT
    assert detect_platform("https://bsky.app/profile/bsky.app") == Platform.BLUESKY
    assert detect_platform("https://t.me/s/durov") == Platform.TELEGRAM
    assert detect_platform("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == Platform.YOUTUBE
    assert detect_platform("https://youtu.be/dQw4w9WgXcQ") == Platform.YOUTUBE
    assert detect_platform("https://github.com/astral-sh/uv") == Platform.GITHUB
    assert detect_platform("https://en.wikipedia.org/wiki/Python") == Platform.WIKIPEDIA
    assert (
        detect_platform("https://news.google.com/rss/articles/CBMiTestWrapper?oc=5") == Platform.WEB
    )
    assert detect_platform("https://news.google.com/rss/search?q=ai") == Platform.RSS
    assert detect_platform("https://example.com/blog/feed.xml") == Platform.RSS
    assert detect_platform("https://news.ycombinator.com/") == Platform.WEB


def test_http_client_proxy_and_no_proxy_resolution(monkeypatch: object) -> None:
    from super_crawl.http_client import StealthHttpClient

    monkeypatch.setenv("HTTPS_PROXY", "http://egress.internal:8080")  # type: ignore[attr-defined]
    monkeypatch.setenv("NO_PROXY", "*")  # type: ignore[attr-defined]
    monkeypatch.setenv("no_proxy", "*")  # type: ignore[attr-defined]

    client = StealthHttpClient()
    ext_proxy, ext_bypass = client._resolve_proxy("https://x.com/jack/status/20")
    assert ext_proxy == "http://egress.internal:8080"
    assert ext_bypass is True

    local_proxy, local_bypass = client._resolve_proxy("http://localhost:8000/mcp")
    assert local_proxy is None
    assert local_bypass is True


def test_cache_store_and_fts5_archive(tmp_path: Path) -> None:
    db = tmp_path / "cache.db"
    store = CacheStore(db)
    key = CacheStore.make_key("fetch", "https://example.com", {"limit": 10})

    assert store.get(key) is None
    items = [
        IntelItem(
            platform=Platform.GITHUB,
            kind="repo",
            url="https://github.com/astral-sh/uv",
            title="astral-sh/uv",
            text="An extremely fast Python package and project manager written in Rust.",
            author=AuthorInfo(handle="astral-sh"),
            strategy_used="github_rest_api",
        ),
        IntelItem(
            platform=Platform.X,
            kind="post",
            url="https://x.com/jack/status/20",
            text="just setting up my twttr",
            author=AuthorInfo(handle="jack"),
            strategy_used="fxtwitter_api",
        ),
    ]
    res = ScrapeResult(
        ok=True,
        platform=Platform.GITHUB,
        query_or_url="https://github.com/astral-sh/uv",
        items=items,
        strategy_used="test",
    )
    store.set(
        key,
        "github",
        "https://github.com/astral-sh/uv",
        res.model_dump(mode="json"),
        ttl_seconds=60,
    )
    assert store.index_items(items) == 2

    cached = store.get(key)
    assert cached is not None
    assert cached["items"][0]["title"] == "astral-sh/uv"
    assert store.stats()["archive_items"] == 2

    # FTS5 lookup including punctuation that must be safely sanitized
    hits = store.search_archive("Python package: Rust!")
    assert len(hits) == 1
    assert hits[0].url == "https://github.com/astral-sh/uv"

    x_hits = store.search_archive("twttr", platform="x")
    assert len(x_hits) == 1

    assert store.clear() == 1
    assert store.clear_archive() == 2
    assert store.search_archive("Rust") == []


def test_exporters_jsonl_csv_and_write_output(tmp_path: Path) -> None:
    items = [
        IntelItem(
            platform=Platform.WEB,
            url="https://example.com/1",
            title="Item One",
            text="Line 1\nLine 2",
            author=AuthorInfo(name="Alice", handle="alice"),
        )
    ]
    jsonl_out = render_items(items, OutputFormat.JSONL)
    assert '"Item One"' in jsonl_out
    csv_out = render_items(items, OutputFormat.CSV)
    assert "platform,kind,id,url" in csv_out
    assert "Line 1 Line 2" in csv_out

    dest = tmp_path / "nested" / "out.csv"
    write_output(csv_out, dest)
    assert dest.exists()
    assert "Item One" in dest.read_text(encoding="utf-8")


def test_scrape_result_markdown_renders_errors() -> None:
    err = ScrapeResult(
        ok=False,
        platform=Platform.FACEBOOK,
        query_or_url="https://www.facebook.com/private",
        error_message="Login required",
        hint="Use search fallback",
    )
    md = err.to_markdown()
    assert "ERROR" in md
    assert "Login required" in md
    assert "Use search fallback" in md


async def test_fetch_batch_and_research_orchestration(tmp_path: Path, monkeypatch: object) -> None:
    from super_crawl.config import OmniConfig
    from super_crawl.router import OmniClient

    client = OmniClient(OmniConfig(home_dir=tmp_path))

    async def fake_search(query: str, **kwargs: object) -> ScrapeResult:
        return ScrapeResult(
            ok=True,
            platform=Platform.SEARCH,
            query_or_url=query,
            items=[
                IntelItem(
                    platform=Platform.WEB,
                    url="https://example.com/a",
                    title="Direct Page A",
                    text="Summary A",
                ),
                IntelItem(
                    platform=Platform.RSS,
                    url="https://news.google.com/rss/articles/opaque",
                    title="GNews Wrapper",
                    text="Summary B",
                ),
            ],
            strategy_used="mock_search",
        )

    async def fake_fetch(url: str, **kwargs: object) -> ScrapeResult:
        return ScrapeResult(
            ok=True,
            platform=Platform.WEB,
            query_or_url=url,
            items=[IntelItem(platform=Platform.WEB, url=url, title="Fetched", text="Full text")],
            strategy_used="mock_fetch",
        )

    monkeypatch.setattr(client, "search", fake_search)  # type: ignore[attr-defined]
    monkeypatch.setattr(client, "fetch", fake_fetch)  # type: ignore[attr-defined]

    batch = await client.fetch_batch(["https://example.com/a", "https://example.com/b"])
    assert batch.total == 2 and batch.succeeded == 2

    report = await client.research("MCP", fetch_top=1)
    assert len(report.search_hits) == 2
    assert len(report.fetched_pages) == 1
    assert report.fetched_pages[0].query_or_url == "https://example.com/a"
    assert "Research Briefing: MCP" in report.to_markdown()
