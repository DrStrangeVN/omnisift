"""Site mapper (robots.txt + sitemap.xml + links) and polite async BFS domain crawler."""

from __future__ import annotations

import asyncio
import re
from collections import deque
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.web import extract_web_markdown
from super_crawl.models import ErrorCode, IntelItem, Platform, ScrapeResult, SiteMapResult

SKIP_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".mp4",
    ".mp3",
    ".woff",
    ".woff2",
    ".css",
    ".js",
)


def parse_sitemap_locs(xml_text: str) -> tuple[list[str], list[str]]:
    """Parse sitemap XML into (child_sitemaps, page_urls)."""
    soup = BeautifulSoup(xml_text, "xml")
    child_sitemaps = [
        loc.get_text(strip=True)
        for sm in soup.find_all("sitemap")
        if (loc := sm.find("loc")) and loc.get_text(strip=True)
    ]
    page_urls = [
        loc.get_text(strip=True)
        for u in soup.find_all("url")
        if (loc := u.find("loc")) and loc.get_text(strip=True)
    ]
    return child_sitemaps, page_urls


def parse_llms_txt_urls(text: str, base_url: str) -> list[str]:
    """Extract normalized HTTP(S) doc links from `/llms.txt` or `/llms-full.txt` manifests."""
    found: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r"\[[^\]]*\]\(([^)\s]+)\)|(?<!\()(https?://[^\s)>\]\"']+)", text):
        raw = (m.group(1) or m.group(2) or "").strip()
        if not raw or raw.startswith("#"):
            continue
        abs_url = urljoin(base_url, raw).split("#")[0]
        if urlparse(abs_url).scheme in ("http", "https") and abs_url not in seen:
            seen.add(abs_url)
            found.append(abs_url)
    return found


def extract_same_domain_links(html: str, page_url: str, base_netloc: str) -> list[str]:
    """Extract normalized HTTP(S) links staying on the same host."""
    soup = BeautifulSoup(html, "lxml")
    found: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        abs_url = urljoin(page_url, href).split("#")[0]
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower() != base_netloc:
            continue
        if parsed.path.lower().endswith(SKIP_EXTENSIONS):
            continue
        if abs_url not in seen:
            seen.add(abs_url)
            found.append(abs_url)
    return found


async def map_site(ctx: AdapterContext, url: str, limit: int = 100) -> SiteMapResult:
    """Discover URLs across a website via robots.txt, sitemap.xml, and seed page links."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    base_netloc = parsed.netloc.lower()

    discovered: list[str] = []
    seen: set[str] = set()
    sources: list[str] = []

    def _add(candidates: list[str], source_label: str) -> None:
        added = False
        for candidate in candidates:
            if candidate not in seen and len(discovered) < limit:
                seen.add(candidate)
                discovered.append(candidate)
                added = True
        if added and source_label not in sources:
            sources.append(source_label)

    sitemap_candidates: list[str] = [f"{origin}/sitemap.xml"]
    try:
        robots = await ctx.http.get(f"{origin}/robots.txt", impersonate="chrome", retries=0)
        if robots.status_code == 200:
            for line in robots.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sm_url = line.split(":", 1)[1].strip()
                    if sm_url and sm_url not in sitemap_candidates:
                        sitemap_candidates.insert(0, sm_url)
    except Exception:
        pass

    for sm_url in sitemap_candidates[:3]:
        if len(discovered) >= limit:
            break
        try:
            sm_resp = await ctx.http.get(sm_url, impersonate="chrome", retries=0)
            if sm_resp.status_code != 200 or "<loc" not in sm_resp.text.lower():
                continue
            children, pages = parse_sitemap_locs(sm_resp.text)
            _add(pages, "sitemap_xml")
            for child in children[:3]:
                if len(discovered) >= limit:
                    break
                child_resp = await ctx.http.get(child, impersonate="chrome", retries=0)
                if child_resp.status_code == 200:
                    _, child_pages = parse_sitemap_locs(child_resp.text)
                    _add(child_pages, "sitemap_xml")
        except Exception:
            continue

    for llms_path in ("/llms.txt", "/llms-full.txt"):
        if len(discovered) >= limit:
            break
        try:
            lr = await ctx.http.get(f"{origin}{llms_path}", impersonate="chrome", retries=0)
            if lr.status_code == 200 and len(lr.text) >= 20:
                _add(parse_llms_txt_urls(lr.text, f"{origin}{llms_path}"), "llms_txt")
        except Exception:
            continue

    try:
        seed = await ctx.http.get(url, impersonate="chrome", retries=1)
        if seed.status_code == 200:
            _add([seed.url], "seed_page")
            links = extract_same_domain_links(seed.text, seed.url, base_netloc)
            _add(links, "seed_links")
    except Exception as exc:
        if not discovered:
            return SiteMapResult(
                ok=False,
                base_url=url,
                error_message=str(exc),
            )

    return SiteMapResult(
        ok=bool(discovered),
        base_url=url,
        urls=discovered[:limit],
        sources=sources,
        total=len(discovered[:limit]),
        error_message=None if discovered else "Không tìm thấy URL nào trên site.",
    )


async def crawl_site(
    ctx: AdapterContext,
    url: str,
    *,
    max_pages: int = 10,
    max_depth: int = 2,
    concurrency: int = 4,
    include_pattern: str | None = None,
    max_chars_per_page: int = 8000,
) -> ScrapeResult:
    """Polite async BFS domain crawler returning clean Markdown IntelItems per page."""
    parsed_seed = urlparse(url)
    base_netloc = parsed_seed.netloc.lower()
    pattern = re.compile(include_pattern) if include_pattern else None

    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(url.split("#")[0], 0)])
    items: list[IntelItem] = []
    sem = asyncio.Semaphore(max(1, min(concurrency, 8)))

    async def _fetch_one(target: str, depth: int) -> tuple[IntelItem | None, list[str]]:
        async with sem:
            try:
                resp = await ctx.http.get(target, impersonate="chrome", retries=1)
                if resp.status_code >= 400:
                    return None, []
                ctype = resp.headers.get("content-type", "").lower()
                if ctype and "html" not in ctype and "text" not in ctype:
                    return None, []
                title, text, _ = extract_web_markdown(resp.text, resp.url)
                next_links = (
                    extract_same_domain_links(resp.text, resp.url, base_netloc)
                    if depth < max_depth
                    else []
                )
                if not text:
                    return None, next_links
                item = IntelItem(
                    platform=Platform.WEB,
                    kind="article",
                    url=resp.url,
                    title=title,
                    text=text[:max_chars_per_page],
                    strategy_used="super_crawl_bfs_crawl",
                    extra={"depth": depth},
                )
                return item, next_links
            except Exception:
                return None, []

    while queue and len(items) < max_pages:
        batch: list[tuple[str, int]] = []
        while queue and len(batch) < concurrency and len(items) + len(batch) < max_pages:
            nxt, depth = queue.popleft()
            if nxt in visited:
                continue
            if pattern and depth > 0 and not pattern.search(nxt):
                continue
            visited.add(nxt)
            batch.append((nxt, depth))

        if not batch:
            break

        results = await asyncio.gather(*(_fetch_one(t, d) for t, d in batch))
        for (_, depth), (item, next_links) in zip(batch, results, strict=True):
            if item is not None:
                items.append(item)
            for link in next_links:
                if link not in visited and (not pattern or pattern.search(link)):
                    queue.append((link, depth + 1))

    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.WEB,
            query_or_url=url,
            error_code=ErrorCode.NOT_FOUND,
            error_message="Crawler không thu thập được nội dung từ domain này.",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.WEB,
        query_or_url=url,
        items=items[:max_pages],
        strategy_used="super_crawl_bfs_crawl",
    )
