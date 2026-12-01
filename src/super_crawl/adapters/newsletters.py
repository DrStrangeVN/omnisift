"""Zero-login Substack & Medium newsletter/article adapters."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import trafilatura

from super_crawl.adapters.base import AdapterContext, extract_meta_tags, strip_html
from super_crawl.adapters.rss import fetch_rss_url
from super_crawl.adapters.web import fetch_via_jina_reader, fetch_via_wayback, fetch_web_url
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ScrapeResult,
)

_SUBSTACK_POST_RE = re.compile(r"/p/(?P<slug>[^/?#]+)")


def _html_to_text(body_html: str, url: str) -> str:
    if not body_html:
        return ""
    md = trafilatura.extract(body_html, url=url, output_format="markdown", include_links=True)
    if md and md.strip():
        return md.strip()
    return strip_html(body_html)


def _author_from_bylines(raw: dict[str, Any]) -> AuthorInfo | None:
    bylines = raw.get("publishedBylines")
    if isinstance(bylines, list) and bylines and isinstance(bylines[0], dict):
        b0 = bylines[0]
        handle = str(b0.get("handle") or "").strip() or None
        name = str(b0.get("name") or "").strip() or None
        if handle or name:
            return AuthorInfo(
                name=name,
                handle=handle,
                url=f"https://substack.com/@{handle}" if handle else None,
                avatar_url=str(b0.get("photo_url") or "") or None,
            )
    return None


def parse_substack_post_json(raw: dict[str, Any], fallback_url: str) -> IntelItem:
    """Normalize a Substack `/api/v1/posts/{slug}` or archive entry JSON object."""
    canonical = str(raw.get("canonical_url") or fallback_url)
    body_html = str(raw.get("body_html") or "")
    text = _html_to_text(body_html, canonical) if body_html else ""
    if not text:
        text = str(
            raw.get("subtitle") or raw.get("description") or raw.get("truncated_body_text") or ""
        ).strip()
    return IntelItem(
        platform=Platform.SUBSTACK,
        kind="article",
        id=str(raw.get("id") or "") or None,
        url=canonical,
        title=str(raw.get("title") or "").strip() or None,
        text=text[:16000],
        author=_author_from_bylines(raw),
        published_at=raw.get("post_date"),
        metrics=MetricsInfo(
            likes=raw.get("reaction_count"),
            comments=raw.get("comment_count"),
            reposts=raw.get("restacks"),
        ),
        strategy_used="substack_api",
    )


def parse_substack_archive_json(payload: Any, base_url: str, *, limit: int = 20) -> list[IntelItem]:
    """Normalize a Substack `/api/v1/archive` list or envelope into IntelItems."""
    rows = (
        payload
        if isinstance(payload, list)
        else (payload.get("posts") if isinstance(payload, dict) else [])
    )
    if not isinstance(rows, list):
        return []
    items: list[IntelItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        slug = str(row.get("slug") or "").strip()
        fallback = f"{base_url.rstrip('/')}/p/{slug}" if slug else base_url
        items.append(parse_substack_post_json(row, fallback))
    return items


async def fetch_substack_url(ctx: AdapterContext, url: str, *, limit: int = 20) -> ScrapeResult:
    """Fetch a Substack post JSON or publication archive/RSS without login."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    post_m = _SUBSTACK_POST_RE.search(parsed.path)

    if post_m:
        slug = post_m.group("slug")
        try:
            resp = await ctx.http.get(
                f"{origin}/api/v1/posts/{slug}", impersonate="chrome", retries=1
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and (data.get("title") or data.get("body_html")):
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.SUBSTACK,
                        query_or_url=url,
                        items=[parse_substack_post_json(data, url)],
                        strategy_used="substack_post_api",
                    )
        except Exception:
            pass

    if not post_m:
        try:
            resp = await ctx.http.get(
                f"{origin}/api/v1/archive",
                params={"sort": "new", "limit": limit},
                impersonate="chrome",
                retries=1,
            )
            if resp.status_code == 200:
                items = parse_substack_archive_json(resp.json(), origin, limit=limit)
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.SUBSTACK,
                        query_or_url=url,
                        items=items,
                        strategy_used="substack_archive_api",
                    )
        except Exception:
            pass

        rss_res = await fetch_rss_url(ctx, f"{origin}/feed", limit=limit)
        if rss_res.ok:
            for it in rss_res.items:
                it.platform = Platform.SUBSTACK
            rss_res.platform = Platform.SUBSTACK
            rss_res.query_or_url = url
            return rss_res

    web_res = await fetch_web_url(ctx, url)
    web_res.platform = Platform.SUBSTACK
    for it in web_res.items:
        it.platform = Platform.SUBSTACK
    return web_res


async def fetch_substack_profile(
    ctx: AdapterContext, handle: str, *, limit: int = 20
) -> ScrapeResult:
    """Fetch a Substack publication archive by subdomain handle without login."""
    clean = handle.lstrip("@").strip()
    return await fetch_substack_url(ctx, f"https://{clean}.substack.com", limit=limit)


async def search_substack(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public Substack essays via web index."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"site:substack.com {query}",
        limit=limit,
        platform=Platform.SUBSTACK,
        strategy="ddg_site_substack",
    )
    if not hits:
        return ScrapeResult(
            ok=False,
            platform=Platform.SUBSTACK,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không tìm thấy bài Substack công khai khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.SUBSTACK,
        query_or_url=query,
        items=hits[:limit],
        strategy_used="ddg_site_substack",
    )


async def fetch_medium_url(ctx: AdapterContext, url: str, *, limit: int = 20) -> ScrapeResult:
    """Fetch a Medium author RSS feed, publication feed, or article (TLS -> Jina -> Wayback)."""
    parsed = urlparse(url)
    path = parsed.path.strip("/")

    # Author profile /@handle or publication slug -> try RSS feed first
    if path.startswith("@") and "/" not in path:
        feed_url = f"https://medium.com/feed/{path}"
        rss_res = await fetch_rss_url(ctx, feed_url, limit=limit)
        if rss_res.ok:
            for it in rss_res.items:
                it.platform = Platform.MEDIUM
            rss_res.platform = Platform.MEDIUM
            rss_res.profile = ProfileInfo(
                platform=Platform.MEDIUM,
                handle=path.lstrip("@"),
                url=url,
                strategy_used="medium_rss",
            )
            return rss_res

    try:
        resp = await ctx.http.get(url, impersonate="chrome", retries=0)
        if resp.status_code == 200:
            meta = extract_meta_tags(resp.text)
            txt = _html_to_text(resp.text, resp.url)
            if len(txt) >= 150:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.MEDIUM,
                    query_or_url=url,
                    items=[
                        IntelItem(
                            platform=Platform.MEDIUM,
                            kind="article",
                            url=resp.url,
                            title=meta.get("og:title") or meta.get("title"),
                            text=txt[:16000],
                            author=AuthorInfo(name=meta.get("author"))
                            if meta.get("author")
                            else None,
                            published_at=meta.get("article:published_time"),
                            strategy_used="medium_html",
                        )
                    ],
                    strategy_used="medium_html",
                )
    except Exception:
        pass

    if jina := await fetch_via_jina_reader(ctx, url, platform=Platform.MEDIUM):
        return jina
    if wb := await fetch_via_wayback(ctx, url, platform=Platform.MEDIUM):
        return wb

    return ScrapeResult(
        ok=False,
        platform=Platform.MEDIUM,
        query_or_url=url,
        error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
        error_message="Không tải được bài Medium (Cloudflare/paywall).",
    )


async def fetch_medium_profile(
    ctx: AdapterContext, handle: str, *, limit: int = 20
) -> ScrapeResult:
    """Fetch public Medium writer stories via RSS / Jina fallback."""
    clean = handle.lstrip("@").strip()
    return await fetch_medium_url(ctx, f"https://medium.com/@{clean}", limit=limit)


async def search_medium(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public Medium articles via web index."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"site:medium.com {query}",
        limit=limit,
        platform=Platform.MEDIUM,
        strategy="ddg_site_medium",
    )
    if not hits:
        return ScrapeResult(
            ok=False,
            platform=Platform.MEDIUM,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không tìm thấy bài Medium nào khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.MEDIUM,
        query_or_url=query,
        items=hits[:limit],
        strategy_used="ddg_site_medium",
    )
