"""Zero-login X (Twitter) adapter using multi-backend cascade:
1. Single post: FxTwitter API -> VxTwitter API -> Nitter mirror HTML
2. Profile / timeline: X Syndication embed -> Nitter/XCancel RSS -> RSSHub
3. Search: Nitter/XCancel search RSS/HTML -> DuckDuckGo/SearXNG site:x.com fallback
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote_plus

import feedparser
from bs4 import BeautifulSoup

from omnisift.adapters.base import AdapterContext, strip_html
from omnisift.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ScrapeResult,
)

STATUS_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)/"
    r"(?P<user>[A-Za-z0-9_]+)/status/(?P<id>\d+)"
)
PROFILE_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/(?P<user>[A-Za-z0-9_]{1,30})(?:[/?#]|$)"
)
RESERVED_PATHS = {
    "home",
    "explore",
    "search",
    "notifications",
    "messages",
    "i",
    "settings",
    "compose",
}


def parse_fxtwitter_tweet(tweet: dict, strategy: str = "fxtwitter_api") -> IntelItem:
    """Convert FxTwitter / VxTwitter JSON payload into normalized IntelItem."""
    author_raw = tweet.get("author") or {}
    handle = author_raw.get("screen_name") or tweet.get("user_screen_name")
    name = author_raw.get("name") or tweet.get("user_name")
    avatar = author_raw.get("avatar_url") or tweet.get("user_profile_image_url")

    media_list: list[MediaItem] = []
    media_block = tweet.get("media") or {}
    if isinstance(media_block, dict):
        for item in media_block.get("all") or media_block.get("photos") or []:
            if isinstance(item, dict) and item.get("url"):
                media_list.append(
                    MediaItem(
                        kind=str(item.get("type") or "image"),
                        url=str(item["url"]),
                        alt_text=item.get("altText"),
                    )
                )
        for vid in media_block.get("videos") or []:
            if isinstance(vid, dict) and vid.get("url"):
                media_list.append(MediaItem(kind="video", url=str(vid["url"])))
    elif isinstance(tweet.get("mediaURLs"), list):
        for m_url in tweet["mediaURLs"]:
            media_list.append(MediaItem(kind="media", url=str(m_url)))

    text = str(tweet.get("text") or "")
    quote = tweet.get("quote")
    if isinstance(quote, dict) and quote.get("text"):
        q_author = (quote.get("author") or {}).get("screen_name") or "unknown"
        text = f"{text}\n\n[Quoted @{q_author}]: {quote.get('text')}".strip()

    tweet_id = str(tweet.get("id") or tweet.get("tweetID") or "")
    tweet_url = str(tweet.get("url") or tweet.get("tweetURL") or "")
    if not tweet_url and handle and tweet_id:
        tweet_url = f"https://x.com/{handle}/status/{tweet_id}"

    extra: dict[str, str] = {}
    if tweet.get("replying_to"):
        extra["replying_to"] = str(tweet["replying_to"])
    if tweet.get("replying_to_status"):
        extra["replying_to_status"] = str(tweet["replying_to_status"])

    return IntelItem(
        platform=Platform.X,
        kind="post",
        id=tweet_id or None,
        url=tweet_url,
        text=text,
        author=AuthorInfo(
            name=name,
            handle=handle,
            url=f"https://x.com/{handle}" if handle else None,
            avatar_url=avatar,
        ),
        published_at=tweet.get("created_at") or tweet.get("date"),
        metrics=MetricsInfo(
            likes=tweet.get("likes"),
            reposts=tweet.get("retweets"),
            replies=tweet.get("replies"),
            views=tweet.get("views"),
            bookmarks=tweet.get("bookmarks"),
        ),
        media=media_list,
        strategy_used=strategy,
        extra=extra,
    )


def parse_syndication_html(html: str, handle: str) -> tuple[ProfileInfo | None, list[IntelItem]]:
    """Extract profile and timeline entries from X syndication __NEXT_DATA__."""
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None, []
    try:
        data = json.loads(script.string)
    except json.JSONDecodeError:
        return None, []

    props = data.get("props", {}).get("pageProps", {})
    timeline = props.get("timeline", {})
    entries = timeline.get("entries") or []

    profile: ProfileInfo | None = None
    items: list[IntelItem] = []
    for entry in entries:
        content = entry.get("content", {})
        tweet = content.get("tweet")
        if not isinstance(tweet, dict):
            continue
        user = tweet.get("user") or {}
        u_handle = user.get("screen_name") or handle
        if profile is None and user:
            profile = ProfileInfo(
                platform=Platform.X,
                handle=str(u_handle),
                display_name=user.get("name"),
                url=f"https://x.com/{u_handle}",
                bio=user.get("description"),
                followers=user.get("followers_count"),
                following=user.get("friends_count"),
                posts_count=user.get("statuses_count"),
                avatar_url=user.get("profile_image_url_https"),
                verified=bool(user.get("verified") or user.get("is_blue_verified")),
                strategy_used="x_syndication",
            )
        t_id = str(tweet.get("id_str") or tweet.get("id") or "")
        text = str(tweet.get("full_text") or tweet.get("text") or "")
        items.append(
            IntelItem(
                platform=Platform.X,
                kind="post",
                id=t_id or None,
                url=f"https://x.com/{u_handle}/status/{t_id}"
                if t_id
                else f"https://x.com/{u_handle}",
                text=text,
                author=AuthorInfo(
                    name=user.get("name"),
                    handle=u_handle,
                    url=f"https://x.com/{u_handle}",
                ),
                published_at=tweet.get("created_at"),
                metrics=MetricsInfo(
                    likes=tweet.get("favorite_count"),
                    reposts=tweet.get("retweet_count"),
                    replies=tweet.get("reply_count"),
                ),
                strategy_used="x_syndication",
            )
        )
    return profile, items


def parse_nitter_rss(xml_text: str, strategy: str = "nitter_rss") -> list[IntelItem]:
    """Parse Nitter/XCancel RSS feed XML into IntelItems."""
    feed = feedparser.parse(xml_text)
    items: list[IntelItem] = []
    for entry in feed.entries:
        link = str(entry.get("link") or "")
        # Normalize nitter mirror URL back to x.com when possible
        norm_url = re.sub(r"https?://[^/]+/", "https://x.com/", link).split("#")[0]
        author_raw = str(entry.get("author") or entry.get("dc_creator") or "").lstrip("@")
        text = strip_html(
            str(entry.get("summary") or entry.get("description") or entry.get("title") or "")
        )
        items.append(
            IntelItem(
                platform=Platform.X,
                kind="post",
                url=norm_url or link,
                title=str(entry.get("title") or "")[:120] or None,
                text=text,
                author=AuthorInfo(
                    handle=author_raw or None,
                    url=f"https://x.com/{author_raw}" if author_raw else None,
                ),
                published_at=str(entry.get("published") or "") or None,
                strategy_used=strategy,
            )
        )
    return items


async def fetch_x_url(ctx: AdapterContext, url: str, limit: int = 20) -> ScrapeResult:
    """Fetch a single X post or user profile/timeline without login."""
    if m := STATUS_RE.search(url):
        user = m.group("user")
        tweet_id = m.group("id")
        return await fetch_x_status(ctx, user, tweet_id, original_url=url)

    if m := PROFILE_RE.search(url):
        user = m.group("user")
        if user.lower() not in RESERVED_PATHS:
            return await fetch_x_profile(ctx, user, limit=limit)

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=url,
        error_code=ErrorCode.UNSUPPORTED,
        error_message="URL X không thuộc dạng bài đăng (/status/id) hoặc trang cá nhân.",
        hint="Dùng search_x để tìm từ khóa hoặc truyền link https://x.com/<handle>/status/<id>.",
    )


async def fetch_x_status(
    ctx: AdapterContext,
    user: str,
    tweet_id: str,
    original_url: str | None = None,
) -> ScrapeResult:
    """Fetch a single X tweet using FxTwitter -> VxTwitter cascade."""
    target = original_url or f"https://x.com/{user}/status/{tweet_id}"

    # 1. FxTwitter API
    try:
        resp = await ctx.http.get(
            f"https://api.fxtwitter.com/{user}/status/{tweet_id}",
            impersonate=None,
            headers={"Accept": "application/json", "User-Agent": "omnisift/0.1"},
        )
        if resp.status_code == 200:
            payload = resp.json()
            tweet = payload.get("tweet")
            if isinstance(tweet, dict):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target,
                    items=[parse_fxtwitter_tweet(tweet, "fxtwitter_api")],
                    strategy_used="fxtwitter_api",
                )
    except Exception:
        pass

    # 2. VxTwitter API fallback
    try:
        resp = await ctx.http.get(
            f"https://api.vxtwitter.com/{user}/status/{tweet_id}",
            impersonate=None,
            headers={"Accept": "application/json", "User-Agent": "omnisift/0.1"},
        )
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("text") is not None:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target,
                    items=[parse_fxtwitter_tweet(payload, "vxtwitter_api")],
                    strategy_used="vxtwitter_api",
                )
    except Exception:
        pass

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=target,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không lấy được bài đăng X qua FxTwitter hoặc VxTwitter.",
        hint="Bài viết có thể bị xóa, thuộc tài khoản private/18+, hoặc X đang giới hạn.",
    )


async def fetch_x_profile(ctx: AdapterContext, handle: str, limit: int = 20) -> ScrapeResult:
    """Fetch X user profile & recent tweets without login via Syndication -> Nitter -> RSSHub."""
    clean_handle = handle.lstrip("@").strip()
    target_url = f"https://x.com/{clean_handle}"

    # 1. X official public syndication timeline embed
    try:
        resp = await ctx.http.get(
            f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{clean_handle}",
            impersonate="chrome",
        )
        if resp.status_code == 200:
            profile, items = parse_syndication_html(resp.text, clean_handle)
            if profile or items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target_url,
                    profile=profile,
                    items=items[:limit],
                    strategy_used="x_syndication",
                )
    except Exception:
        pass

    # 2. Nitter / XCancel RSS mirror pool
    for mirror in ctx.config.nitter_mirrors:
        rss_url = f"{mirror.rstrip('/')}/{clean_handle}/rss"
        try:
            resp = await ctx.http.get(rss_url, impersonate="chrome", retries=0)
            if resp.status_code == 200 and "<rss" in resp.text[:500].lower():
                items = parse_nitter_rss(resp.text, strategy=f"nitter_rss:{mirror}")
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.X,
                        query_or_url=target_url,
                        profile=ProfileInfo(
                            platform=Platform.X,
                            handle=clean_handle,
                            url=target_url,
                            strategy_used=f"nitter_rss:{mirror}",
                        ),
                        items=items[:limit],
                        strategy_used=f"nitter_rss:{mirror}",
                    )
        except Exception:
            continue

    # 3. Optional self-hosted RSSHub bridge
    if ctx.config.rsshub_url:
        rss_url = f"{ctx.config.rsshub_url.rstrip('/')}/twitter/user/{clean_handle}"
        try:
            resp = await ctx.http.get(rss_url, impersonate=None, retries=0)
            if resp.status_code == 200:
                items = parse_nitter_rss(resp.text, strategy="rsshub_twitter")
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.X,
                        query_or_url=target_url,
                        items=items[:limit],
                        strategy_used="rsshub_twitter",
                    )
        except Exception:
            pass

    # 4. Final zero-login fallback: Jina Reader on public profile URL
    from omnisift.adapters.web import fetch_via_jina_reader

    if jina_res := await fetch_via_jina_reader(ctx, target_url, platform=Platform.X):
        return jina_res

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=target_url,
        error_code=ErrorCode.AUTH_WALL,
        error_message=f"Không lấy được timeline @{clean_handle} ở chế độ không đăng nhập.",
        hint=f"Thử search_x với 'from:{clean_handle}', cấu hình OMNISIFT_RSSHUB_URL, hoặc thêm Nitter mirror còn sống.",
    )


async def search_x(ctx: AdapterContext, query: str, limit: int = 15) -> ScrapeResult:
    """Search X posts without login via Google News site:x.com + FxTwitter hydration, Nitter RSS, and DDG."""
    import asyncio

    from omnisift.adapters.gnews import google_news_rss_query, has_vietnamese_chars

    # 1. Google News site:x.com RSS + batchexecute URL decode + FxTwitter hydration
    gnews_items = await google_news_rss_query(
        ctx,
        f"site:x.com {query}",
        limit=limit,
        decode_urls=True,
        platform=Platform.X,
        strategy="gnews_site_x",
    )
    if len(gnews_items) < limit and has_vietnamese_chars(query):
        en_items = await google_news_rss_query(
            ctx,
            f"site:x.com {query}",
            limit=limit - len(gnews_items),
            decode_urls=True,
            platform=Platform.X,
            strategy="gnews_site_x",
            locale="en",
        )
        seen = {item.url for item in gnews_items}
        for item in en_items:
            if item.url not in seen:
                seen.add(item.url)
                gnews_items.append(item)

    if gnews_items:
        sem = asyncio.Semaphore(4)
        hydrated_any = False

        async def _hydrate(idx: int, item: IntelItem) -> tuple[int, IntelItem]:
            nonlocal hydrated_any
            if m := STATUS_RE.search(item.url):
                async with sem:
                    st = await fetch_x_status(
                        ctx, m.group("user"), m.group("id"), original_url=item.url
                    )
                    if st.ok and st.items:
                        hydrated_any = True
                        full = st.items[0]
                        full.strategy_used = f"gnews_site_x+{full.strategy_used}"
                        return idx, full
            return idx, item

        hydrate_targets = [
            _hydrate(idx, item) for idx, item in enumerate(gnews_items[: min(limit, 6)])
        ]
        if hydrate_targets:
            updated = await asyncio.gather(*hydrate_targets)
            for idx, item in updated:
                gnews_items[idx] = item

        return ScrapeResult(
            ok=True,
            platform=Platform.X,
            query_or_url=query,
            items=gnews_items[:limit],
            strategy_used="gnews_site_x+fxtwitter" if hydrated_any else "gnews_site_x",
        )

    # 2. Nitter / XCancel RSS mirror pool
    encoded = quote_plus(query)
    for mirror in ctx.config.nitter_mirrors:
        rss_url = f"{mirror.rstrip('/')}/search/rss?f=tweets&q={encoded}"
        try:
            resp = await ctx.http.get(rss_url, impersonate="chrome", retries=0)
            if resp.status_code == 200 and "<rss" in resp.text[:500].lower():
                items = parse_nitter_rss(resp.text, strategy=f"nitter_search:{mirror}")
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.X,
                        query_or_url=query,
                        items=items[:limit],
                        strategy_used=f"nitter_search:{mirror}",
                    )
        except Exception:
            continue

    # 3. Reliable zero-login fallback: DuckDuckGo site-scoped search
    from omnisift.adapters.search import ddg_search

    ddg_items = await ddg_search(
        f"(site:x.com OR site:twitter.com) {query}",
        limit=limit,
        platform=Platform.X,
        strategy="ddg_site_x",
    )
    if ddg_items:
        return ScrapeResult(
            ok=True,
            platform=Platform.X,
            query_or_url=query,
            items=ddg_items,
            strategy_used="ddg_site_x",
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=query,
        error_code=ErrorCode.RATE_LIMITED,
        error_message="Không tìm thấy kết quả công khai trên X từ các nguồn không đăng nhập.",
        hint="Thử rút gọn từ khóa tiếng Anh hoặc cấu hình OMNISIFT_SEARXNG_URL / OMNISIFT_NITTER_MIRRORS.",
    )
