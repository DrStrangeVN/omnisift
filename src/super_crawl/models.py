"""Unified data models and structured error codes for super-crawl."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Platform(StrEnum):
    """Supported intelligence platforms."""

    X = "x"
    FACEBOOK = "facebook"
    REDDIT = "reddit"
    BLUESKY = "bluesky"
    THREADS = "threads"
    INSTAGRAM = "instagram"
    TELEGRAM = "telegram"
    YOUTUBE = "youtube"
    TIKTOK = "tiktok"
    SUBSTACK = "substack"
    MEDIUM = "medium"
    LINKEDIN = "linkedin"
    BILIBILI = "bilibili"
    HUGGINGFACE = "huggingface"
    DEVTO = "devto"
    STACKOVERFLOW = "stackoverflow"
    LOBSTERS = "lobsters"
    LEMMY = "lemmy"
    PODCAST = "podcast"
    PACKAGE = "package"
    GITHUB = "github"
    WIKIPEDIA = "wikipedia"
    ARXIV = "arxiv"
    MASTODON = "mastodon"
    RSS = "rss"
    WEB = "web"
    SEARCH = "search"
    OSINT = "osint"


class ErrorCode(StrEnum):
    """Machine-readable error codes for CLI and AI agents."""

    NONE = "NONE"
    NO_RESULTS = "NO_RESULTS"
    AUTH_WALL = "AUTH_WALL"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    BLOCKED = "BLOCKED"
    NOT_FOUND = "NOT_FOUND"
    PARSE_ERROR = "PARSE_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    UNSUPPORTED = "UNSUPPORTED"


class OutputFormat(StrEnum):
    """Output rendering formats."""

    JSON = "json"
    MARKDOWN = "markdown"
    JSONL = "jsonl"
    CSV = "csv"


class ProviderError(BaseModel):
    """Per-provider failure metadata preserved during multi-source or cascade execution."""

    model_config = ConfigDict(extra="ignore")

    provider: str
    code: ErrorCode
    message: str
    retry_after: int | None = None


class AuthorInfo(BaseModel):
    """Normalized author metadata."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    handle: str | None = None
    url: str | None = None
    avatar_url: str | None = None
    verified: bool | None = None


class MetricsInfo(BaseModel):
    """Normalized engagement counters."""

    model_config = ConfigDict(extra="ignore")

    likes: int | None = None
    reposts: int | None = None
    replies: int | None = None
    views: int | None = None
    bookmarks: int | None = None
    comments: int | None = None
    shares: int | None = None


class MediaItem(BaseModel):
    """Normalized media attachment."""

    model_config = ConfigDict(extra="ignore")

    kind: str = Field(description="image, video, gif, link, audio")
    url: str
    alt_text: str | None = None


class IntelItem(BaseModel):
    """Normalized record representing a post, article, video, repo, or search hit."""

    model_config = ConfigDict(extra="ignore")

    platform: Platform
    kind: str = Field(
        default="post",
        description="post, article, video, comment, search_hit, feed_entry, repo, paper",
    )
    id: str | None = None
    url: str
    title: str | None = None
    text: str = ""
    author: AuthorInfo | None = None
    published_at: str | None = None
    metrics: MetricsInfo | None = None
    media: list[MediaItem] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    strategy_used: str = Field(default="direct", description="Backend/strategy that succeeded")
    extra: dict[str, Any] = Field(default_factory=dict)


class ProfileInfo(BaseModel):
    """Normalized profile metadata."""

    model_config = ConfigDict(extra="ignore")

    platform: Platform
    handle: str
    display_name: str | None = None
    url: str
    bio: str | None = None
    followers: int | None = None
    following: int | None = None
    posts_count: int | None = None
    avatar_url: str | None = None
    verified: bool | None = None
    strategy_used: str = "direct"


class ScrapeResult(BaseModel):
    """Envelope returned by every super-crawl operation."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    platform: Platform
    query_or_url: str
    items: list[IntelItem] = Field(default_factory=list)
    profile: ProfileInfo | None = None
    error_code: ErrorCode = ErrorCode.NONE
    error_message: str | None = None
    hint: str | None = None
    strategy_used: str | None = None
    cached: bool = False
    degraded: bool = False
    incomplete: bool = False
    coverage: str = Field(default="direct", description="direct | global | watchlist | archive")
    next_cursor: str | None = None
    progress: dict[str, Any] = Field(default_factory=dict)
    provider_errors: list[ProviderError] = Field(default_factory=list)
    skipped_unverified_time: int = 0
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render the result cleanly in Markdown for LLM and human consumption."""
        status_str = "OK" if self.ok else f"ERROR ({self.error_code.value})"
        meta_parts = [
            f"**Status:** {status_str}",
            f"**Strategy:** `{self.strategy_used or 'none'}`",
            f"**Coverage:** `{self.coverage}`",
            f"**Cached:** `{self.cached}`",
        ]
        if self.degraded:
            meta_parts.append("**Degraded:** `True`")
        if self.incomplete:
            meta_parts.append("**Incomplete:** `True`")
        if self.next_cursor:
            meta_parts.append(f"**Next Cursor:** `{self.next_cursor}`")
        if self.progress:
            meta_parts.append(f"**Stop:** `{self.progress.get('stop_reason', 'unknown')}`")
            meta_parts.append(f"**Scope:** `{self.progress.get('scope', 'unknown')}`")
        if self.skipped_unverified_time:
            meta_parts.append(f"**Skipped (no timestamp):** `{self.skipped_unverified_time}`")

        lines: list[str] = [
            f"## [{self.platform.value.upper()}] {self.query_or_url}",
            "- " + " | ".join(meta_parts),
        ]
        if not self.ok:
            if self.error_message:
                lines.append(f"- **Detail:** {self.error_message}")
            if self.hint:
                lines.append(f"- **Hint:** {self.hint}")
            if self.provider_errors:
                lines.append("- **Provider Errors:**")
                for pe in self.provider_errors:
                    ra = f" (retry_after={pe.retry_after}s)" if pe.retry_after else ""
                    lines.append(f"  - `{pe.provider}` [{pe.code.value}]: {pe.message}{ra}")
            return "\n".join(lines)

        if self.provider_errors:
            lines.append("- **Partial Provider Errors:**")
            for pe in self.provider_errors:
                ra = f" (retry_after={pe.retry_after}s)" if pe.retry_after else ""
                lines.append(f"  - `{pe.provider}` [{pe.code.value}]: {pe.message}{ra}")

        if self.profile:
            p = self.profile
            lines.append(
                f"\n### Profile: {p.display_name or p.handle} (`@{p.handle}`)\n"
                f"- URL: {p.url}\n"
                f"- Bio: {p.bio or 'N/A'}\n"
                f"- Followers: {p.followers if p.followers is not None else 'N/A'} | "
                f"Following: {p.following if p.following is not None else 'N/A'}"
            )

        if self.items:
            lines.append(f"\n### Items ({len(self.items)})")
            for idx, item in enumerate(self.items, start=1):
                header = item.title or (item.author.handle if item.author else None) or item.url
                lines.append(f"\n#### {idx}. {header}")
                lines.append(f"- URL: {item.url}")
                if item.author:
                    author_str = item.author.name or ""
                    if item.author.handle:
                        author_str = f"{author_str} (@{item.author.handle})".strip()
                    if author_str:
                        lines.append(f"- Author: {author_str}")
                if item.published_at:
                    lines.append(f"- Published: {item.published_at}")
                if isinstance(item.extra, dict) and (
                    item.extra.get("completeness") == "partial" or item.extra.get("generic_caption")
                ):
                    flags = ["partial"]
                    if item.extra.get("generic_caption"):
                        flags.append("generic_caption")
                    if missing := item.extra.get("missing_fields"):
                        flags.append(f"missing={','.join(str(x) for x in missing)}")
                    lines.append(f"- Completeness: {', '.join(flags)}")
                if item.metrics:
                    m = item.metrics
                    parts = [
                        f"{k}={v}"
                        for k, v in (
                            ("likes", m.likes),
                            ("reposts", m.reposts),
                            ("replies", m.replies),
                            ("comments", m.comments),
                            ("shares", m.shares),
                            ("views", m.views),
                        )
                        if v is not None
                    ]
                    if parts:
                        lines.append(f"- Metrics: {', '.join(parts)}")
                if item.text:
                    lines.append(f"\n{item.text.strip()}")
                if item.media:
                    media_str = ", ".join(f"[{m.kind}]({m.url})" for m in item.media[:5])
                    lines.append(f"- Media: {media_str}")
        elif not self.profile:
            lines.append("\n_No items returned._")

        return "\n".join(lines)


class OsintHit(BaseModel):
    """Single platform hit from cross-platform OSINT username check."""

    model_config = ConfigDict(extra="ignore")

    platform: str
    username: str
    url: str
    exists: bool
    status_code: int | None = None
    title: str | None = None
    error: str | None = None


class OsintReport(BaseModel):
    """Aggregated cross-platform OSINT report."""

    model_config = ConfigDict(extra="ignore")

    username: str
    found_count: int
    checked_count: int
    hits: list[OsintHit]
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render OSINT hits cleanly."""
        lines = [
            f"## OSINT Username Check: `{self.username}`",
            f"- **Found:** {self.found_count}/{self.checked_count} platforms",
            "",
        ]
        for h in self.hits:
            if h.exists:
                title_part = f" — {h.title}" if h.title else ""
                lines.append(f"- [FOUND] **{h.platform}**: {h.url}{title_part}")
        missing = [h.platform for h in self.hits if not h.exists]
        if missing:
            lines.append(f"\n- **Not found / blocked:** {', '.join(missing)}")
        return "\n".join(lines)


class SiteMapResult(BaseModel):
    """Discovered URLs from robots.txt, sitemap.xml, and seed page links."""

    model_config = ConfigDict(extra="ignore")

    ok: bool = True
    base_url: str
    urls: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    total: int = 0
    error_message: str | None = None
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render discovered site URLs cleanly."""
        lines = [
            f"## [MAP] {self.base_url}",
            f"- **Total URLs:** {self.total} | **Sources:** {', '.join(self.sources) or 'none'}",
        ]
        if not self.ok and self.error_message:
            lines.append(f"- **Error:** {self.error_message}")
        for idx, u in enumerate(self.urls, start=1):
            lines.append(f"{idx}. {u}")
        return "\n".join(lines)


class ExtractResult(BaseModel):
    """Structured metadata, JSON-LD, links, tables, and CSS selector matches."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    url: str
    title: str | None = None
    meta: dict[str, str] = Field(default_factory=dict)
    json_ld: list[dict[str, Any]] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    matches: dict[str, list[str]] = Field(default_factory=dict)
    tables: list[list[list[str]]] = Field(default_factory=list)
    error_message: str | None = None
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render structured extraction cleanly."""
        lines = [f"## [EXTRACT] {self.url}"]
        if not self.ok:
            lines.append(f"- **Error:** {self.error_message or 'Unknown error'}")
            return "\n".join(lines)
        if self.title:
            lines.append(f"- **Title:** {self.title}")
        lines.append(
            f"- **Meta:** {len(self.meta)} | **JSON-LD:** {len(self.json_ld)} | "
            f"**Links:** {len(self.links)} | **Tables:** {len(self.tables)}"
        )
        if self.matches:
            lines.append("\n### Selector Matches")
            for k, vals in self.matches.items():
                lines.append(f"- **{k}** ({len(vals)}): " + "; ".join(vals[:10]))
        if self.json_ld:
            lines.append(f"\n### JSON-LD Blocks ({len(self.json_ld)})")
            for block in self.json_ld[:3]:
                lines.append(f"- `@type`: `{block.get('@type', 'unknown')}`")
        if self.links:
            lines.append(f"\n### Top Links ({min(len(self.links), 15)}/{len(self.links)})")
            for link in self.links[:15]:
                lines.append(f"- {link}")
        return "\n".join(lines)


class BatchResult(BaseModel):
    """Aggregated result from concurrent multi-URL fetch."""

    model_config = ConfigDict(extra="ignore")

    total: int
    succeeded: int
    failed: int
    results: list[ScrapeResult] = Field(default_factory=list)
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render batch fetch results."""
        lines = [f"## [BATCH] {self.succeeded}/{self.total} succeeded ({self.failed} failed)\n"]
        for res in self.results:
            lines.append(res.to_markdown())
            lines.append("\n---")
        return "\n".join(lines)


class ResearchReport(BaseModel):
    """End-to-end topic research bundle combining search hits and full fetched pages."""

    model_config = ConfigDict(extra="ignore")

    topic: str
    sources_used: list[str] = Field(default_factory=list)
    search_hits: list[IntelItem] = Field(default_factory=list)
    fetched_pages: list[ScrapeResult] = Field(default_factory=list)
    provider_errors: list[ProviderError] = Field(default_factory=list)
    fetched_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_markdown(self) -> str:
        """Render consolidated research briefing."""
        lines = [
            f"# Research Briefing: {self.topic}",
            f"- **Sources:** {', '.join(self.sources_used) or 'none'} | "
            f"**Search Hits:** {len(self.search_hits)} | **Deep Fetched Pages:** {len(self.fetched_pages)}",
            "\n## Top Search Hits",
        ]
        for idx, hit in enumerate(self.search_hits, start=1):
            title = hit.title or hit.url
            lines.append(f"{idx}. **{title}** ({hit.platform.value}) — {hit.url}")
            if hit.text:
                lines.append(f"   > {hit.text.strip()[:300]}")
        if self.fetched_pages:
            lines.append("\n## Full Extracted Content")
            for page in self.fetched_pages:
                lines.append(page.to_markdown())
                lines.append("\n---")
        return "\n".join(lines)


class WatchlistEntry(BaseModel):
    """Single account or feed tracked inside a named watchlist."""

    model_config = ConfigDict(extra="ignore")

    platform: Platform
    target: str = Field(description="Handle, channel slug, subreddit, or RSS URL")
    label: str | None = None
