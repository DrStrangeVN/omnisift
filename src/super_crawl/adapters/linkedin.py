"""Zero-login LinkedIn public article/post/job JSON-LD & web discovery adapter."""

from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
from super_crawl.adapters.web import fetch_via_jina_reader
from super_crawl.models import AuthorInfo, ErrorCode, IntelItem, Platform, ScrapeResult


def parse_linkedin_json_ld(html: str, url: str) -> list[IntelItem]:
    """Extract SocialMediaPosting, Article, Person, Organization, or JobPosting JSON-LD from public LinkedIn HTML."""
    soup = BeautifulSoup(html, "lxml")
    items: list[IntelItem] = []

    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            at_type = str(node.get("@type") or "")
            if at_type in (
                "SocialMediaPosting",
                "Article",
                "BlogPosting",
                "JobPosting",
                "Person",
                "Organization",
            ):
                title = (
                    str(node.get("headline") or node.get("title") or node.get("name") or "").strip()
                    or None
                )
                text = str(node.get("articleBody") or node.get("description") or "").strip()
                author_obj = node.get("author")
                author_name = (
                    str(author_obj.get("name") or "").strip() or None
                    if isinstance(author_obj, dict)
                    else None
                )
                if title or text:
                    items.append(
                        IntelItem(
                            platform=Platform.LINKEDIN,
                            kind="article" if "Article" in at_type else "post",
                            url=str(node.get("url") or url),
                            title=title,
                            text=text[:12000],
                            author=AuthorInfo(name=author_name) if author_name else None,
                            published_at=node.get("datePublished"),
                            strategy_used="linkedin_json_ld",
                        )
                    )
    if items:
        return items

    meta = extract_meta_tags(html)
    desc = meta.get("og:description") or meta.get("description") or ""
    title = meta.get("og:title") or meta.get("title") or ""
    lower = f"{title} {html[:4000]}".lower()
    if any(w in lower for w in ("sign in", "authwall", "join linkedin")) and not desc:
        return []
    if desc or (title and "linkedin" not in title.lower()):
        return [
            IntelItem(
                platform=Platform.LINKEDIN,
                kind="post",
                url=url,
                title=title or None,
                text=desc,
                strategy_used="linkedin_og_meta",
            )
        ]
    return []


def parse_linkedin_guest_jobs_html(html: str, *, limit: int = 10) -> list[IntelItem]:
    """Parse LinkedIn public `jobs-guest/jobs/api/seeMoreJobPostings/search` HTML fragments."""
    soup = BeautifulSoup(html, "lxml")
    items: list[IntelItem] = []
    for card in soup.select(".base-card, .job-search-card"):
        link_el = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        if not link_el or not link_el.get("href"):
            continue
        href = str(link_el["href"]).split("?")[0]
        title_el = card.select_one(".base-search-card__title, h3")
        company_el = card.select_one(".base-search-card__subtitle, h4")
        loc_el = card.select_one(".job-search-card__location")
        time_el = card.select_one("time")
        title = title_el.get_text(" ", strip=True) if title_el else None
        company = company_el.get_text(" ", strip=True) if company_el else None
        loc = loc_el.get_text(" ", strip=True) if loc_el else ""
        dt = time_el.get("datetime") if time_el else None
        job_m = re.search(r"-(\d+)(?:$|[/?])", href)
        items.append(
            IntelItem(
                platform=Platform.LINKEDIN,
                kind="post",
                id=job_m.group(1) if job_m else None,
                url=href,
                title=title,
                text=" — ".join(p for p in (company, loc) if p),
                author=AuthorInfo(name=company) if company else None,
                published_at=str(dt) if dt else None,
                strategy_used="linkedin_guest_jobs",
            )
        )
        if len(items) >= limit:
            break
    return items


async def fetch_linkedin_url(ctx: AdapterContext, url: str, *, limit: int = 10) -> ScrapeResult:
    """Fetch public LinkedIn Pulse articles, posts, or job listings without login."""
    try:
        resp = await ctx.http.get(url, impersonate="chrome", retries=1)
        if resp.status_code == 200:
            items = parse_linkedin_json_ld(resp.text, resp.url)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.LINKEDIN,
                    query_or_url=url,
                    items=items[:limit],
                    strategy_used=items[0].strategy_used,
                )
    except Exception:
        pass

    if (jina := await fetch_via_jina_reader(ctx, url, platform=Platform.LINKEDIN)) and (
        "sign in" not in jina.items[0].text[:300].lower()
    ):
        return jina

    return ScrapeResult(
        ok=False,
        platform=Platform.LINKEDIN,
        query_or_url=url,
        error_code=ErrorCode.AUTH_WALL,
        error_message="LinkedIn chặn truy cập ẩn danh với trang này (authwall HTTP 999 / đăng nhập).",
    )


async def search_linkedin(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public LinkedIn guest jobs or posts/pulse via web index."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"(site:linkedin.com/posts OR site:linkedin.com/pulse) {query}",
        limit=limit,
        platform=Platform.LINKEDIN,
        strategy="ddg_site_linkedin",
    )
    if hits:
        return ScrapeResult(
            ok=True,
            platform=Platform.LINKEDIN,
            query_or_url=query,
            items=hits[:limit],
            strategy_used="ddg_site_linkedin",
        )

    try:
        resp = await ctx.http.get(
            "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
            params={"keywords": query, "start": 0},
            impersonate="chrome",
            retries=0,
        )
        if resp.status_code == 200:
            jobs = parse_linkedin_guest_jobs_html(resp.text, limit=limit)
            if jobs:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.LINKEDIN,
                    query_or_url=query,
                    items=jobs,
                    strategy_used="linkedin_guest_jobs",
                )
    except Exception:
        pass

    return ScrapeResult(
        ok=False,
        platform=Platform.LINKEDIN,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không tìm thấy kết quả LinkedIn công khai cho truy vấn.",
    )
