"""Zero-login open knowledge adapters: Wikipedia, arXiv, and Mastodon/Fediverse."""

from __future__ import annotations

import re
from urllib.parse import quote, urlparse

import feedparser

from super_crawl.adapters.base import AdapterContext, strip_html
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ScrapeResult,
)

WIKI_RE = re.compile(r"https?://(?P<lang>[a-z]{2,8})\.wikipedia\.org/wiki/(?P<title>[^?#]+)")


def parse_wikipedia_opensearch(payload: list) -> list[IntelItem]:
    """Parse Wikipedia opensearch JSON array [query, titles, descs, urls]."""
    if len(payload) < 4:
        return []
    titles, descs, urls = payload[1], payload[2], payload[3]
    items: list[IntelItem] = []
    for title, desc, url in zip(titles, descs, urls, strict=False):
        items.append(
            IntelItem(
                platform=Platform.WIKIPEDIA,
                kind="article",
                url=str(url),
                title=str(title),
                text=str(desc or title),
                strategy_used="wikipedia_opensearch",
            )
        )
    return items


def parse_arxiv_atom(xml_text: str, limit: int = 10) -> list[IntelItem]:
    """Parse arXiv Atom feed into normalized IntelItems."""
    feed = feedparser.parse(xml_text)
    items: list[IntelItem] = []
    for entry in feed.entries[:limit]:
        url = str(entry.get("link") or entry.get("id") or "")
        if not url:
            continue
        authors = [a.get("name") for a in (entry.get("authors") or []) if a.get("name")]
        author_str = ", ".join(str(a) for a in authors[:5])
        pdf_links = [
            MediaItem(kind="pdf", url=str(lk["href"]))
            for lk in (entry.get("links") or [])
            if lk.get("title") == "pdf" and lk.get("href")
        ]
        summary = re.sub(r"\s+", " ", str(entry.get("summary") or "")).strip()
        items.append(
            IntelItem(
                platform=Platform.ARXIV,
                kind="paper",
                id=str(entry.get("id") or "").rsplit("/", 1)[-1] or None,
                url=url,
                title=re.sub(r"\s+", " ", str(entry.get("title") or "")).strip() or None,
                text=summary[:3000],
                author=AuthorInfo(name=author_str) if author_str else None,
                published_at=str(entry.get("published") or "") or None,
                media=pdf_links,
                strategy_used="arxiv_api",
            )
        )
    return items


async def search_wikipedia(
    ctx: AdapterContext,
    query: str,
    limit: int = 8,
    lang: str = "en",
) -> list[IntelItem]:
    """Search Wikipedia via open opensearch API without login."""
    try:
        resp = await ctx.http.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "opensearch",
                "search": query,
                "limit": limit,
                "namespace": 0,
                "format": "json",
            },
            headers={"User-Agent": "super-crawl/0.7"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        return parse_wikipedia_opensearch(resp.json())[:limit]
    except Exception:
        return []


async def fetch_wikipedia_url(ctx: AdapterContext, url: str) -> ScrapeResult:
    """Fetch Wikipedia article summary and extract without login."""
    m = WIKI_RE.search(url)
    if not m:
        parsed = urlparse(url)
        return ScrapeResult(
            ok=False,
            platform=Platform.WIKIPEDIA,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=f"URL Wikipedia không hợp lệ: {parsed.path}",
        )
    lang, title = m.group("lang"), m.group("title")
    try:
        resp = await ctx.http.get(
            f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title, safe='')}",
            headers={"User-Agent": "super-crawl/0.7"},
            impersonate=None,
        )
        if resp.status_code != 200:
            return ScrapeResult(
                ok=False,
                platform=Platform.WIKIPEDIA,
                query_or_url=url,
                error_code=ErrorCode.NOT_FOUND,
                error_message=f"Wikipedia trả mã {resp.status_code}.",
            )
        data = resp.json()
        extract = str(data.get("extract") or "")
        return ScrapeResult(
            ok=True,
            platform=Platform.WIKIPEDIA,
            query_or_url=url,
            items=[
                IntelItem(
                    platform=Platform.WIKIPEDIA,
                    kind="article",
                    url=str((data.get("content_urls") or {}).get("desktop", {}).get("page") or url),
                    title=data.get("title"),
                    text=extract,
                    published_at=data.get("timestamp"),
                    strategy_used="wikipedia_rest_v1",
                )
            ],
            strategy_used="wikipedia_rest_v1",
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.WIKIPEDIA,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )


async def search_arxiv(ctx: AdapterContext, query: str, limit: int = 8) -> list[IntelItem]:
    """Search arXiv research papers via official open Atom API without login."""
    try:
        resp = await ctx.http.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": f"all:{query}", "start": 0, "max_results": limit},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        return parse_arxiv_atom(resp.text, limit=limit)
    except Exception:
        return []


async def search_mastodon(
    ctx: AdapterContext,
    query: str,
    *,
    instance: str = "mastodon.social",
    limit: int = 8,
) -> list[IntelItem]:
    """Search public Mastodon statuses via /api/v2/search without login."""
    try:
        resp = await ctx.http.get(
            f"https://{instance}/api/v2/search",
            params={"q": query, "type": "statuses", "limit": limit},
            impersonate="chrome",
            retries=0,
        )
        if resp.status_code != 200:
            return []
        statuses = resp.json().get("statuses") or []
        items: list[IntelItem] = []
        for st in statuses[:limit]:
            acc = st.get("account") or {}
            items.append(
                IntelItem(
                    platform=Platform.MASTODON,
                    kind="post",
                    id=str(st.get("id") or "") or None,
                    url=str(st.get("url") or ""),
                    text=strip_html(str(st.get("content") or "")),
                    author=AuthorInfo(
                        name=acc.get("display_name"),
                        handle=acc.get("acct"),
                        url=acc.get("url"),
                    ),
                    published_at=st.get("created_at"),
                    metrics=MetricsInfo(
                        likes=st.get("favourites_count"),
                        reposts=st.get("reblogs_count"),
                        replies=st.get("replies_count"),
                    ),
                    strategy_used=f"mastodon_api:{instance}",
                )
            )
        return items
    except Exception:
        return []
