"""Stealth web scraper (curl_cffi + trafilatura + Jina Reader fallback) and structured extractor."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    ExtractResult,
    IntelItem,
    Platform,
    ScrapeResult,
)

CF_CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
)


def extract_web_markdown(html: str, url: str) -> tuple[str | None, str, dict[str, str]]:
    """Extract clean article/page Markdown and metadata from raw HTML."""
    meta = extract_meta_tags(html)
    title = meta.get("og:title") or meta.get("twitter:title") or meta.get("title")

    extracted = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_links=True,
        include_formatting=True,
        favor_recall=True,
    )
    if extracted and extracted.strip():
        return title, extracted.strip(), meta

    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()
    return title, text, meta


def parse_jina_response(raw_text: str, url: str) -> tuple[str | None, str, str | None]:
    """Parse r.jina.ai text output into (title, markdown_body, published_at)."""
    title: str | None = None
    published: str | None = None
    body = raw_text.strip()

    marker = "Markdown Content:"
    if marker in raw_text:
        head, tail = raw_text.split(marker, 1)
        body = tail.strip()
        for line in head.splitlines():
            if line.startswith("Title:"):
                title = line.split(":", 1)[1].strip() or None
            elif line.startswith("Published Time:"):
                published = line.split(":", 1)[1].strip() or None

    return title, body, published


async def fetch_via_jina_reader(
    ctx: AdapterContext,
    url: str,
    *,
    max_chars: int = 16000,
    platform: Platform = Platform.WEB,
) -> ScrapeResult | None:
    """Fetch clean LLM-ready Markdown via https://r.jina.ai/{url} without login."""
    jina_url = f"https://r.jina.ai/{url}"
    try:
        resp = await ctx.http.get(
            jina_url,
            headers={"Accept": "text/plain", "User-Agent": "super-crawl/0.7"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return None
        title, body, published = parse_jina_response(resp.text, url)
        if not body or len(body) < 20:
            return None
        return ScrapeResult(
            ok=True,
            platform=platform,
            query_or_url=url,
            items=[
                IntelItem(
                    platform=platform,
                    kind="article",
                    url=url,
                    title=title,
                    text=body[:max_chars],
                    published_at=published,
                    strategy_used="jina_reader",
                )
            ],
            strategy_used="jina_reader",
        )
    except Exception:
        return None


async def fetch_via_wayback(
    ctx: AdapterContext,
    url: str,
    *,
    max_chars: int = 16000,
    platform: Platform = Platform.WEB,
) -> ScrapeResult | None:
    """Fetch closest archived snapshot via Internet Archive Wayback Machine when live web fails."""
    try:
        avail = await ctx.http.get(
            "https://archive.org/wayback/available",
            params={"url": url},
            impersonate=None,
            retries=0,
        )
        if avail.status_code != 200:
            return None
        closest = ((avail.json().get("archived_snapshots") or {}).get("closest")) or {}
        wb_url = str(closest.get("url") or "").strip()
        if not closest.get("available") or not wb_url:
            return None

        snap = await ctx.http.get(wb_url, impersonate="chrome", retries=0)
        if snap.status_code >= 400:
            return None
        title, body, meta = extract_web_markdown(snap.text, url)
        if not body or len(body) < 80:
            return None
        return ScrapeResult(
            ok=True,
            platform=platform,
            query_or_url=url,
            items=[
                IntelItem(
                    platform=platform,
                    kind="article",
                    url=url,
                    title=title,
                    text=body[:max_chars],
                    published_at=meta.get("article:published_time"),
                    strategy_used="wayback_machine",
                    extra={
                        "wayback_url": wb_url,
                        "wayback_timestamp": closest.get("timestamp"),
                    },
                )
            ],
            strategy_used="wayback_machine",
        )
    except Exception:
        return None


async def fetch_web_url(
    ctx: AdapterContext,
    url: str,
    *,
    max_chars: int = 16000,
    prefer_jina: bool = False,
) -> ScrapeResult:
    """Fetch arbitrary web page with TLS stealth + trafilatura and automatic Jina Reader fallback."""
    if prefer_jina and (jina_res := await fetch_via_jina_reader(ctx, url, max_chars=max_chars)):
        return jina_res

    last_error_code = ErrorCode.NETWORK_ERROR
    last_error_msg = ""

    try:
        resp = await ctx.http.get(url, impersonate="chrome")
        lower_head = resp.text[:4000].lower()
        is_cf = resp.status_code in (403, 503) and any(
            m in lower_head for m in CF_CHALLENGE_MARKERS
        )

        if resp.status_code < 400 and not is_cf:
            title, text, meta = extract_web_markdown(resp.text, resp.url)
            if len(text) >= 120:
                author_name = meta.get("author") or meta.get("article:author")
                published = meta.get("article:published_time") or meta.get("og:updated_time")
                return ScrapeResult(
                    ok=True,
                    platform=Platform.WEB,
                    query_or_url=url,
                    items=[
                        IntelItem(
                            platform=Platform.WEB,
                            kind="article",
                            url=resp.url,
                            title=title,
                            text=text[:max_chars],
                            author=AuthorInfo(name=author_name) if author_name else None,
                            published_at=published,
                            strategy_used="curl_cffi+trafilatura",
                        )
                    ],
                    strategy_used="curl_cffi+trafilatura",
                )
            # Short / SPA shell -> try Jina Reader before giving up
            if jina_res := await fetch_via_jina_reader(ctx, url, max_chars=max_chars):
                return jina_res
            if text:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.WEB,
                    query_or_url=url,
                    items=[
                        IntelItem(
                            platform=Platform.WEB,
                            kind="article",
                            url=resp.url,
                            title=title,
                            text=text[:max_chars],
                            strategy_used="curl_cffi+trafilatura",
                        )
                    ],
                    strategy_used="curl_cffi+trafilatura",
                )
            last_error_code = ErrorCode.PARSE_ERROR
            last_error_msg = "Trang trả HTML rỗng hoặc yêu cầu JavaScript render toàn bộ."
        else:
            last_error_code = ErrorCode.NOT_FOUND if resp.status_code == 404 else ErrorCode.BLOCKED
            last_error_msg = (
                f"Trang bị Cloudflare/anti-bot challenge chặn (HTTP {resp.status_code})."
                if is_cf
                else f"HTTP {resp.status_code} khi tải {url}"
            )
    except Exception as exc:
        last_error_msg = str(exc)

    # Automatic Jina Reader fallback when direct TLS fetch fails or hits Cloudflare
    if not prefer_jina and (jina_res := await fetch_via_jina_reader(ctx, url, max_chars=max_chars)):
        return jina_res

    # Third-tier archive fallback via Internet Archive Wayback Machine
    if wb_res := await fetch_via_wayback(ctx, url, max_chars=max_chars):
        return wb_res

    return ScrapeResult(
        ok=False,
        platform=Platform.WEB,
        query_or_url=url,
        error_code=last_error_code,
        error_message=last_error_msg or "Không tải được trang web.",
        hint="Thử cấp proxy qua SUPER_CRAWL_PROXY hoặc bật prefer_jina=True.",
    )


def parse_structured_html(
    html: str,
    base_url: str,
    css_selectors: dict[str, str] | None = None,
) -> ExtractResult:
    """Extract meta tags, JSON-LD, normalized links, tables, and CSS selectors from HTML."""
    meta = extract_meta_tags(html)
    soup = BeautifulSoup(html, "lxml")
    title = meta.get("og:title") or meta.get("title")

    json_ld: list[dict[str, Any]] = []
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                json_ld.append(parsed)
            elif isinstance(parsed, list):
                json_ld.extend(item for item in parsed if isinstance(item, dict))
        except json.JSONDecodeError:
            continue

    links: list[str] = []
    seen_links: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_url = urljoin(base_url, href)
        if urlparse(abs_url).scheme in ("http", "https") and abs_url not in seen_links:
            seen_links.add(abs_url)
            links.append(abs_url)
        if len(links) >= 100:
            break

    tables: list[list[list[str]]] = []
    for tbl in soup.find_all("table")[:10]:
        rows: list[list[str]] = []
        for tr in tbl.find_all("tr")[:50]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if any(cells):
                rows.append(cells)
        if rows:
            tables.append(rows)

    matches: dict[str, list[str]] = {}
    if css_selectors:
        for label, selector in css_selectors.items():
            vals: list[str] = []
            for el in soup.select(selector)[:50]:
                txt = el.get_text(" ", strip=True)
                if txt:
                    vals.append(txt)
                elif href := el.get("href"):
                    vals.append(urljoin(base_url, str(href)))
            matches[label] = vals

    return ExtractResult(
        ok=True,
        url=base_url,
        title=title,
        meta=meta,
        json_ld=json_ld,
        links=links,
        matches=matches,
        tables=tables,
    )


async def extract_structured_url(
    ctx: AdapterContext,
    url: str,
    css_selectors: dict[str, str] | None = None,
) -> ExtractResult:
    """Fetch a web page and extract structured JSON-LD, meta, links, tables, and CSS selectors."""
    try:
        resp = await ctx.http.get(url, impersonate="chrome")
        if resp.status_code >= 400:
            return ExtractResult(
                ok=False,
                url=url,
                error_message=f"HTTP {resp.status_code} khi tải {url}",
            )
        return parse_structured_html(resp.text, resp.url, css_selectors=css_selectors)
    except Exception as exc:
        return ExtractResult(ok=False, url=url, error_message=str(exc))
