"""Zero-login-first Facebook public page & post adapter.
Strategies:
1. mbasic.facebook.com / m.facebook.com HTML parser + OpenGraph meta extraction
2. Optional self-hosted RSSHub bridge (SUPER_CRAWL_RSSHUB_URL)
3. Clean AUTH_WALL classification when Facebook forces login, plus site:facebook.com search fallback
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    Platform,
    ProfileInfo,
    ScrapeResult,
)

AUTH_MARKERS = (
    "you must log in to continue",
    "log in to facebook",
    "đăng nhập để tiếp tục",
    "bạn phải đăng nhập để tiếp tục",
    "login_form",
)


def is_fb_auth_wall(html: str, final_url: str) -> bool:
    """Detect whether Facebook intercepted the request with a hard login wall."""
    lower_url = final_url.lower()
    if "/login" in lower_url or "checkpoint" in lower_url:
        return True
    lower_html = html[:25000].lower()
    return any(marker in lower_html for marker in AUTH_MARKERS)


def to_mbasic_url(url: str) -> str:
    """Rewrite Facebook desktop/mobile URL to mbasic.facebook.com for lighter HTML parsing."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "facebook.com" in host:
        return parsed._replace(netloc="mbasic.facebook.com").geturl()
    return url


def parse_facebook_html(
    html: str, url: str, strategy: str
) -> tuple[ProfileInfo | None, list[IntelItem]]:
    """Extract OpenGraph metadata and public post blocks from Facebook HTML."""
    meta = extract_meta_tags(html)
    soup = BeautifulSoup(html, "lxml")

    title = meta.get("og:title") or meta.get("title")
    description = meta.get("og:description") or meta.get("description")
    image = meta.get("og:image")

    slug = urlparse(url).path.strip("/").split("/")[0] or "facebook"
    profile: ProfileInfo | None = None
    if title and "log in" not in title.lower() and title.lower().strip() != "facebook":
        profile = ProfileInfo(
            platform=Platform.FACEBOOK,
            handle=slug,
            display_name=title,
            url=url,
            bio=description,
            avatar_url=image,
            strategy_used=strategy,
        )

    items: list[IntelItem] = []
    # Extract story/article blocks common on mbasic/m.facebook.com
    seen_texts: set[str] = set()
    for block in soup.select("article, div[data-ft], div[role='article']"):
        text = re.sub(r"\s+", " ", block.get_text(" ", strip=True)).strip()
        if len(text) < 25 or text in seen_texts:
            continue
        seen_texts.add(text)
        post_link = url
        for a in block.find_all("a", href=True):
            href = str(a["href"])
            if any(
                k in href for k in ("/story.php", "/posts/", "/permalink/", "/reel/", "/videos/")
            ):
                post_link = f"https://www.facebook.com{href}" if href.startswith("/") else href
                break
        media = [
            MediaItem(kind="image", url=str(img["src"]))
            for img in block.find_all("img", src=True)[:3]
            if "emoji" not in str(img["src"]).lower()
        ]
        items.append(
            IntelItem(
                platform=Platform.FACEBOOK,
                kind="post",
                url=post_link,
                text=text[:2500],
                author=AuthorInfo(name=title, handle=slug, url=url) if title else None,
                media=media,
                strategy_used=strategy,
            )
        )

    # If no discrete post blocks found, emit OpenGraph summary when meaningful
    if not items and description and "log in" not in description.lower():
        items.append(
            IntelItem(
                platform=Platform.FACEBOOK,
                kind="post",
                url=url,
                title=title,
                text=description,
                author=AuthorInfo(name=title, handle=slug, url=url) if title else None,
                media=[MediaItem(kind="image", url=image)] if image else [],
                strategy_used=strategy,
            )
        )

    return profile, items


async def fetch_facebook_url(ctx: AdapterContext, url: str, limit: int = 15) -> ScrapeResult:
    """Fetch public Facebook page/post content without login, failing explicitly on AUTH_WALL."""
    headers: dict[str, str] = {"Accept-Language": "en-US,en;q=0.9"}
    if ctx.config.facebook_cookie:
        headers["Cookie"] = ctx.config.facebook_cookie

    candidates = [
        ("fb_mbasic", to_mbasic_url(url)),
        ("fb_desktop_og", url.replace("mbasic.facebook.com", "www.facebook.com")),
    ]

    saw_auth_wall = False
    for strategy, target in candidates:
        try:
            resp = await ctx.http.get(target, headers=headers, impersonate="chrome")
            if resp.status_code in (403, 429):
                continue
            profile, items = parse_facebook_html(resp.text, url, strategy)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.FACEBOOK,
                    query_or_url=url,
                    profile=profile,
                    items=items[:limit],
                    strategy_used=strategy,
                )
            if is_fb_auth_wall(resp.text, resp.url):
                saw_auth_wall = True
        except Exception:
            continue

    # Optional RSSHub bridge if configured
    if ctx.config.rsshub_url:
        slug = urlparse(url).path.strip("/").split("/")[0]
        if slug:
            from super_crawl.adapters.rss import fetch_rss_url

            rss_res = await fetch_rss_url(
                ctx,
                f"{ctx.config.rsshub_url.rstrip('/')}/facebook/page/{slug}",
                limit=limit,
                platform=Platform.FACEBOOK,
            )
            if rss_res.ok and rss_res.items:
                return rss_res

    return ScrapeResult(
        ok=False,
        platform=Platform.FACEBOOK,
        query_or_url=url,
        error_code=ErrorCode.AUTH_WALL if saw_auth_wall else ErrorCode.BLOCKED,
        error_message=(
            "Facebook yêu cầu đăng nhập (AUTH_WALL) hoặc chặn guest IP cho trang/bài viết này."
            if saw_auth_wall
            else "Không trích xuất được bài viết công khai từ Facebook."
        ),
        hint="Dùng search(query, sources=['facebook']) để tìm bài viết đã index qua search engine, "
        "hoặc cấu hình SUPER_CRAWL_FB_COOKIE / SUPER_CRAWL_RSSHUB_URL nếu cần cào sâu.",
    )


async def search_facebook(ctx: AdapterContext, query: str, limit: int = 15) -> ScrapeResult:
    """Search public indexed Facebook posts/pages without login via SearXNG -> Google News -> DDG."""
    from super_crawl.adapters.gnews import google_news_rss_query
    from super_crawl.adapters.search import ddg_search, searxng_search

    if ctx.config.searxng_url:
        sx_items = await searxng_search(ctx, f"site:facebook.com {query}", limit=limit)
        if sx_items:
            for it in sx_items:
                it.platform = Platform.FACEBOOK
                it.strategy_used = "searxng_site_facebook"
            return ScrapeResult(
                ok=True,
                platform=Platform.FACEBOOK,
                query_or_url=query,
                items=sx_items,
                strategy_used="searxng_site_facebook",
                coverage="global",
            )

    gnews_items = await google_news_rss_query(
        ctx,
        f"site:facebook.com {query}",
        limit=limit,
        decode_urls=True,
        platform=Platform.FACEBOOK,
        strategy="gnews_site_facebook",
    )
    if gnews_items:
        return ScrapeResult(
            ok=True,
            platform=Platform.FACEBOOK,
            query_or_url=query,
            items=gnews_items,
            strategy_used="gnews_site_facebook",
            coverage="global",
        )

    items = await ddg_search(
        f"site:facebook.com {query}",
        limit=limit,
        platform=Platform.FACEBOOK,
        strategy="ddg_site_facebook",
    )
    if items:
        return ScrapeResult(
            ok=True,
            platform=Platform.FACEBOOK,
            query_or_url=query,
            items=items,
            strategy_used="ddg_site_facebook",
            coverage="global",
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.FACEBOOK,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không tìm thấy kết quả Facebook công khai cho từ khóa này.",
        coverage="global",
    )
