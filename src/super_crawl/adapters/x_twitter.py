"""X (Twitter) adapter with 6-tier single-post cascade, FxEmbed v2 timeline, circuit-breaker, and optional session/API backends."""

from __future__ import annotations

import asyncio
import json
import math
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus

import feedparser
from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, strip_html
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ProviderError,
    ScrapeResult,
)
from super_crawl.timefilter import filter_items_by_window, resolve_time_window

if TYPE_CHECKING:
    from super_crawl.cache import CacheStore

STATUS_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)/"
    r"(?:i/web/|i/|(?P<user>[A-Za-z0-9_]+)/)status(?:es)?/(?P<id>\d+)"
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


def syndication_token(tweet_id: str) -> str:
    """Compute the base36 token expected by cdn.syndication.twimg.com/tweet-result."""
    val = (int(tweet_id) / 1e15) * math.pi
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    integer = int(val)
    frac = val - integer
    digits: list[str] = []
    while integer:
        digits.append(chars[integer % 36])
        integer //= 36
    out = "".join(reversed(digits)) or "0"
    for _ in range(10):
        frac *= 36
        d = int(frac)
        out += chars[d]
        frac -= d
    return out.replace("0", "")[:12] or "1"


def parse_fxtwitter_tweet(tweet: dict[str, Any], strategy: str = "fxtwitter_api") -> IntelItem:
    """Convert FxTwitter v1 / VxTwitter JSON payload into normalized IntelItem."""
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

    extra: dict[str, Any] = {}
    if tweet.get("replying_to"):
        extra["replying_to"] = str(tweet["replying_to"])
    if tweet.get("replying_to_status"):
        extra["replying_to_status"] = str(tweet["replying_to_status"])
    if tweet.get("reposted_by"):
        extra["reposted_by"] = tweet["reposted_by"]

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
            reposts=tweet.get("reposts")
            if tweet.get("reposts") is not None
            else tweet.get("retweets"),
            replies=tweet.get("replies"),
            views=tweet.get("views"),
            bookmarks=tweet.get("bookmarks"),
        ),
        media=media_list,
        strategy_used=strategy,
        extra=extra,
    )


def parse_fxembed_v2_status(st: dict[str, Any], strategy: str = "fxembed_v2") -> IntelItem:
    """Convert FxEmbed API v2 status object (`reposts` field) into normalized IntelItem."""
    return parse_fxtwitter_tweet(st, strategy=strategy)


def parse_cdn_syndication_tweet(
    payload: dict[str, Any],
    strategy: str = "cdn_syndication",
) -> IntelItem:
    """Convert cdn.syndication.twimg.com/tweet-result JSON into normalized IntelItem."""
    user = payload.get("user") or {}
    handle = user.get("screen_name")
    tid = str(payload.get("id_str") or "")
    note = payload.get("note_tweet") or {}
    text = str(note.get("text") or payload.get("text") or "")

    quoted = payload.get("quoted_tweet")
    if isinstance(quoted, dict) and quoted.get("text"):
        q_handle = (quoted.get("user") or {}).get("screen_name") or "unknown"
        text = f"{text}\n\n[Quoted @{q_handle}]: {quoted.get('text')}".strip()

    media: list[MediaItem] = []
    for photo in payload.get("photos") or []:
        if isinstance(photo, dict) and photo.get("url"):
            media.append(MediaItem(kind="image", url=str(photo["url"])))
    for md in payload.get("mediaDetails") or []:
        if isinstance(md, dict) and md.get("media_url_https"):
            url = str(md["media_url_https"])
            if not any(m.url == url for m in media):
                media.append(MediaItem(kind=str(md.get("type") or "image"), url=url))

    return IntelItem(
        platform=Platform.X,
        kind="post",
        id=tid or None,
        url=f"https://x.com/{handle or 'i'}/status/{tid}" if tid else "https://x.com",
        text=text,
        author=AuthorInfo(
            name=user.get("name"),
            handle=handle,
            url=f"https://x.com/{handle}" if handle else None,
            avatar_url=user.get("profile_image_url_https"),
            verified=bool(user.get("verified") or user.get("is_blue_verified")),
        ),
        published_at=payload.get("created_at"),
        metrics=MetricsInfo(
            likes=payload.get("favorite_count"),
            replies=payload.get("conversation_count"),
        ),
        media=media,
        strategy_used=strategy,
    )


def parse_twitter_oembed(
    payload: dict[str, Any],
    target_url: str,
    tweet_id: str,
) -> IntelItem:
    """Convert publish.twitter.com/oembed JSON into normalized IntelItem."""
    html = str(payload.get("html") or "")
    soup = BeautifulSoup(html, "lxml")
    p_tag = soup.find("p")
    text = p_tag.get_text(" ", strip=True) if p_tag else strip_html(html)
    author_url = str(payload.get("author_url") or "")
    handle = author_url.rstrip("/").rsplit("/", 1)[-1] if author_url else None
    return IntelItem(
        platform=Platform.X,
        kind="post",
        id=tweet_id or None,
        url=str(payload.get("url") or target_url),
        text=text,
        author=AuthorInfo(
            name=payload.get("author_name"),
            handle=handle,
            url=author_url or None,
        ),
        strategy_used="twitter_oembed",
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
        user = m.group("user") or "i"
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
    """Fetch a single X tweet using a 6-tier no-login-first cascade."""
    target = original_url or f"https://x.com/{user}/status/{tweet_id}"
    errors: list[ProviderError] = []

    # 1. FxEmbed v2 status endpoint (does not depend on username)
    try:
        resp = await ctx.http.get(
            f"https://api.fxtwitter.com/2/status/{tweet_id}",
            impersonate=None,
            headers={"Accept": "application/json", "User-Agent": "super-crawl/0.7"},
            retries=1,
        )
        if resp.status_code == 200:
            payload = resp.json()
            st = payload.get("status")
            if isinstance(st, dict):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target,
                    items=[parse_fxembed_v2_status(st, "fxembed_v2")],
                    strategy_used="fxembed_v2",
                )
        errors.append(
            ProviderError(
                provider="fxembed_v2", code=ErrorCode.NOT_FOUND, message=f"HTTP {resp.status_code}"
            )
        )
    except Exception as exc:
        errors.append(
            ProviderError(provider="fxembed_v2", code=ErrorCode.NETWORK_ERROR, message=str(exc))
        )

    # 2. FxTwitter v1 API
    try:
        resp = await ctx.http.get(
            f"https://api.fxtwitter.com/{user}/status/{tweet_id}",
            impersonate=None,
            headers={"Accept": "application/json", "User-Agent": "super-crawl/0.7"},
            retries=0,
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
        errors.append(
            ProviderError(
                provider="fxtwitter_v1",
                code=ErrorCode.NOT_FOUND,
                message=f"HTTP {resp.status_code}",
            )
        )
    except Exception as exc:
        errors.append(
            ProviderError(provider="fxtwitter_v1", code=ErrorCode.NETWORK_ERROR, message=str(exc))
        )

    # 3. VxTwitter API
    try:
        resp = await ctx.http.get(
            f"https://api.vxtwitter.com/{user}/status/{tweet_id}",
            impersonate=None,
            headers={"Accept": "application/json", "User-Agent": "super-crawl/0.7"},
            retries=0,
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
        errors.append(
            ProviderError(
                provider="vxtwitter", code=ErrorCode.NOT_FOUND, message=f"HTTP {resp.status_code}"
            )
        )
    except Exception as exc:
        errors.append(
            ProviderError(provider="vxtwitter", code=ErrorCode.NETWORK_ERROR, message=str(exc))
        )

    # 4. Twitter official public CDN syndication JSON
    try:
        tok = syndication_token(tweet_id)
        resp = await ctx.http.get(
            "https://cdn.syndication.twimg.com/tweet-result",
            params={"id": tweet_id, "lang": "en", "token": tok},
            impersonate="chrome",
            retries=0,
        )
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and (payload.get("text") or payload.get("note_tweet")):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target,
                    items=[parse_cdn_syndication_tweet(payload)],
                    strategy_used="cdn_syndication",
                )
        errors.append(
            ProviderError(
                provider="cdn_syndication",
                code=ErrorCode.NOT_FOUND
                if resp.status_code == 404
                else ErrorCode.UPSTREAM_UNAVAILABLE,
                message=f"HTTP {resp.status_code}",
            )
        )
    except Exception as exc:
        errors.append(
            ProviderError(
                provider="cdn_syndication", code=ErrorCode.NETWORK_ERROR, message=str(exc)
            )
        )

    # 5. Twitter official public oEmbed endpoint
    try:
        resp = await ctx.http.get(
            "https://publish.twitter.com/oembed",
            params={"url": f"https://x.com/{user}/status/{tweet_id}"},
            impersonate=None,
            retries=0,
        )
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("html"):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.X,
                    query_or_url=target,
                    items=[parse_twitter_oembed(payload, target, tweet_id)],
                    strategy_used="twitter_oembed",
                )
        errors.append(
            ProviderError(
                provider="twitter_oembed",
                code=ErrorCode.NOT_FOUND,
                message=f"HTTP {resp.status_code}",
            )
        )
    except Exception as exc:
        errors.append(
            ProviderError(provider="twitter_oembed", code=ErrorCode.NETWORK_ERROR, message=str(exc))
        )

    # 6. Optional authenticated `twitter-cli` fallback if configured
    if ctx.config.x_auth_token or ctx.config.x_backend == "session":
        from super_crawl.adapters.x_session import fetch_x_status_twitter_cli

        cli_res = await fetch_x_status_twitter_cli(ctx, tweet_id)
        if cli_res.ok:
            return cli_res
        errors.append(
            ProviderError(
                provider="twitter_cli",
                code=cli_res.error_code,
                message=cli_res.error_message or "failed",
            )
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=target,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không lấy được bài đăng X qua cả 6 tầng (FxEmbed v2/v1, VxTwitter, CDN Syndication, oEmbed).",
        hint="Bài viết có thể đã bị xóa, đặt private/18+, hoặc bị giới hạn theo vùng.",
        provider_errors=errors,
    )


async def fetch_x_profile(
    ctx: AdapterContext,
    handle: str,
    limit: int = 20,
    *,
    cursor: str | None = None,
    max_pages: int = 1,
) -> ScrapeResult:
    """Fetch X user profile & timeline without login via FxEmbed v2 -> Syndication -> Nitter -> RSSHub."""
    clean_handle = handle.lstrip("@").strip()
    target_url = f"https://x.com/{clean_handle}"
    errors: list[ProviderError] = []

    # 1. FxEmbed API v2 Timeline (verified HTTP 200 without login + cursor pagination)
    try:
        items: list[IntelItem] = []
        seen_ids: set[str] = set()
        profile: ProfileInfo | None = None
        next_cursor = cursor

        for _ in range(max(1, min(max_pages, 5))):
            params: dict[str, Any] = {"count": min(max(limit, 5), 50)}
            if next_cursor:
                params["cursor"] = next_cursor
            resp = await ctx.http.get(
                f"https://api.fxtwitter.com/2/profile/{clean_handle}/statuses",
                params=params,
                headers={"Accept": "application/json", "User-Agent": "super-crawl/0.7"},
                impersonate=None,
                retries=1,
            )
            if resp.status_code != 200:
                errors.append(
                    ProviderError(
                        provider="fxembed_v2_timeline",
                        code=ErrorCode.NOT_FOUND
                        if resp.status_code == 404
                        else ErrorCode.UPSTREAM_UNAVAILABLE,
                        message=f"HTTP {resp.status_code}",
                    )
                )
                break

            payload = resp.json()
            results = payload.get("results") or []
            for st in results:
                if not isinstance(st, dict):
                    continue
                author = st.get("author") or {}
                if (
                    profile is None
                    and isinstance(author, dict)
                    and str(author.get("screen_name") or "").lower() == clean_handle.lower()
                ):
                    profile = ProfileInfo(
                        platform=Platform.X,
                        handle=str(author.get("screen_name") or clean_handle),
                        display_name=author.get("name"),
                        url=f"https://x.com/{author.get('screen_name') or clean_handle}",
                        bio=author.get("description"),
                        followers=author.get("followers"),
                        following=author.get("following"),
                        posts_count=author.get("statuses"),
                        avatar_url=author.get("avatar_url"),
                        verified=bool((author.get("verification") or {}).get("verified")),
                        strategy_used="fxembed_v2_timeline",
                    )
                item = parse_fxembed_v2_status(st, strategy="fxembed_v2_timeline")
                dedup_key = item.id or item.url
                if dedup_key not in seen_ids:
                    seen_ids.add(dedup_key)
                    items.append(item)
                if len(items) >= limit:
                    break

            cur_obj = payload.get("cursor") or {}
            next_cursor = cur_obj.get("bottom") if isinstance(cur_obj, dict) else None
            if len(items) >= limit or not next_cursor or not results:
                break

        if items or profile:
            return ScrapeResult(
                ok=True,
                platform=Platform.X,
                query_or_url=target_url,
                profile=profile,
                items=items[:limit],
                strategy_used="fxembed_v2_timeline",
                coverage="direct",
                next_cursor=next_cursor,
            )
    except Exception as exc:
        errors.append(
            ProviderError(
                provider="fxembed_v2_timeline", code=ErrorCode.NETWORK_ERROR, message=str(exc)
            )
        )

    # 2. X official public syndication timeline embed
    try:
        resp = await ctx.http.get(
            f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{clean_handle}",
            impersonate="chrome",
            retries=0,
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
                    provider_errors=errors,
                    degraded=bool(errors),
                )
        else:
            errors.append(
                ProviderError(
                    provider="x_syndication",
                    code=ErrorCode.RATE_LIMITED
                    if resp.status_code == 429
                    else ErrorCode.UPSTREAM_UNAVAILABLE,
                    message=f"HTTP {resp.status_code}",
                )
            )
    except Exception as exc:
        errors.append(
            ProviderError(provider="x_syndication", code=ErrorCode.NETWORK_ERROR, message=str(exc))
        )

    # 3. Nitter / XCancel RSS mirror pool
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
                        provider_errors=errors,
                        degraded=bool(errors),
                    )
        except Exception:
            continue

    # 4. Optional self-hosted RSSHub bridge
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
                        provider_errors=errors,
                        degraded=bool(errors),
                    )
        except Exception:
            pass

    # 5. Final zero-login fallback: Jina Reader on public profile URL
    from super_crawl.adapters.web import fetch_via_jina_reader

    if jina_res := await fetch_via_jina_reader(ctx, target_url, platform=Platform.X):
        jina_res.provider_errors = errors
        jina_res.degraded = bool(errors)
        return jina_res

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=target_url,
        error_code=ErrorCode.AUTH_WALL,
        error_message=f"Không lấy được timeline @{clean_handle} từ FxEmbed v2 hoặc các nguồn dự phòng.",
        hint=f"Thử search_x với 'from:{clean_handle}' hoặc kiểm tra handle có tồn tại/private không.",
        provider_errors=errors,
    )


def _dedup_x_items(items: list[IntelItem]) -> list[IntelItem]:
    seen: set[str] = set()
    out: list[IntelItem] = []
    for item in items:
        key = item.id or item.url
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


async def search_x(
    ctx: AdapterContext,
    query: str,
    limit: int = 15,
    *,
    sort: str = "latest",
    since: str | None = None,
    until: str | None = None,
    timezone: str = "Asia/Ho_Chi_Minh",
    backend: str | None = None,
    cache: CacheStore | None = None,
) -> ScrapeResult:
    """Search X posts with configurable backends, circuit-breaker, FxEmbed hydration, and time filtering."""
    from super_crawl.adapters.gnews import google_news_rss_query, has_vietnamese_chars
    from super_crawl.adapters.search import ddg_search, searxng_search
    from super_crawl.adapters.x_session import (
        search_x_official_api,
        search_x_twitter_cli,
        search_x_twscrape,
    )

    since_dt, until_dt = resolve_time_window(since, until, timezone)
    chosen_backend = (backend or ctx.config.x_backend or "auto").lower().strip()
    errors: list[ProviderError] = []
    saw_clean_empty = False

    def _can_run(prov: str) -> bool:
        if cache is None:
            return True
        ok, rem = cache.is_provider_available(prov)
        if not ok:
            errors.append(
                ProviderError(
                    provider=prov,
                    code=ErrorCode.RATE_LIMITED,
                    message=f"Circuit-breaker cooldown active ({rem}s remaining).",
                    retry_after=rem,
                )
            )
        return ok

    def _record_result(prov: str, res: ScrapeResult) -> None:
        if cache is None:
            return
        if res.ok or res.error_code == ErrorCode.NO_RESULTS:
            cache.record_provider_success(prov)
        elif res.error_code in (
            ErrorCode.RATE_LIMITED,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            ErrorCode.SESSION_EXPIRED,
        ):
            ra = res.provider_errors[0].retry_after if res.provider_errors else None
            cache.record_provider_failure(prov, res.error_code, res.error_message or "", ra)

    def _finalize(items: list[IntelItem], strategy: str, coverage: str = "global") -> ScrapeResult:
        deduped = _dedup_x_items(items)
        filtered, missing_ts = filter_items_by_window(deduped, since_dt, until_dt)
        if not filtered:
            return ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=query,
                error_code=ErrorCode.NO_RESULTS,
                error_message="Không có bài X nào khớp trong khoảng thời gian đã chọn."
                if (since_dt or until_dt)
                else "Không tìm thấy bài X nào khớp truy vấn.",
                strategy_used=strategy,
                coverage=coverage,
                skipped_unverified_time=missing_ts,
                provider_errors=errors,
                degraded=bool(errors),
            )
        return ScrapeResult(
            ok=True,
            platform=Platform.X,
            query_or_url=query,
            items=filtered[:limit],
            strategy_used=strategy,
            coverage=coverage,
            skipped_unverified_time=missing_ts,
            provider_errors=errors,
            degraded=bool(errors),
        )

    # Archive-only mode
    if chosen_backend == "archive" and cache is not None:
        arch = cache.search_archive(query, limit=limit, platform=Platform.X.value)
        return _finalize(arch, "sqlite_fts5_archive", coverage="archive")

    # 1. Official X API v2 (when configured or explicitly selected)
    if (
        chosen_backend == "official" or (chosen_backend == "auto" and ctx.config.x_bearer_token)
    ) and _can_run("x_official_v2"):
        off_res = await search_x_official_api(
            ctx, query, limit=limit, since_dt=since_dt, until_dt=until_dt
        )
        _record_result("x_official_v2", off_res)
        if off_res.ok:
            return _finalize(off_res.items, "x_official_v2", coverage="global")
        if off_res.error_code == ErrorCode.NO_RESULTS:
            saw_clean_empty = True
        errors.extend(
            off_res.provider_errors
            or [
                ProviderError(
                    provider="x_official_v2",
                    code=off_res.error_code,
                    message=off_res.error_message or "",
                )
            ]
        )
        if chosen_backend == "official":
            return ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=query,
                error_code=off_res.error_code,
                error_message=off_res.error_message,
                provider_errors=errors,
                coverage="global",
            )

    # 2. Optional Session Backend (`twitter_cli` OR `twscrape`, never both on same account)
    session_prov = ctx.config.x_session_provider.lower().strip()
    if chosen_backend == "session" or (
        chosen_backend == "auto" and ctx.config.x_backend == "session"
    ):
        if session_prov == "twscrape" and _can_run("twscrape"):
            sess_res = await search_x_twscrape(ctx, query, limit=limit, sort=sort)
            _record_result("twscrape", sess_res)
        elif _can_run("twitter_cli"):
            sess_res = await search_x_twitter_cli(
                ctx, query, limit=limit, sort=sort, since=since, until=until
            )
            _record_result("twitter_cli", sess_res)
        else:
            sess_res = ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=query,
                error_code=ErrorCode.RATE_LIMITED,
                error_message="Session provider đang trong cooldown.",
            )

        if sess_res.ok:
            return _finalize(
                sess_res.items, sess_res.strategy_used or session_prov, coverage="global"
            )
        if sess_res.error_code == ErrorCode.NO_RESULTS:
            saw_clean_empty = True
        errors.extend(
            sess_res.provider_errors
            or [
                ProviderError(
                    provider=session_prov,
                    code=sess_res.error_code,
                    message=sess_res.error_message or "",
                )
            ]
        )
        if chosen_backend == "session":
            return ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=query,
                error_code=sess_res.error_code,
                error_message=sess_res.error_message,
                hint=sess_res.hint,
                provider_errors=errors,
                coverage="global",
            )

    # 3. Public / Web zero-login discovery layer
    if chosen_backend in ("auto", "public", "web"):
        # 3a. SearXNG site:x.com if configured
        if ctx.config.searxng_url and _can_run("searxng_x"):
            sx_items = await searxng_search(
                ctx, f"(site:x.com OR site:twitter.com) {query}", limit=limit
            )
            if sx_items:
                for it in sx_items:
                    it.platform = Platform.X
                    it.strategy_used = "searxng_site_x"
                return _finalize(sx_items, "searxng_site_x", coverage="global")

        # 3b. Google News RSS site:x.com + batchexecute URL decode + FxEmbed/CDN hydration
        if _can_run("gnews_site_x"):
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
                gnews_items = _dedup_x_items(gnews_items + en_items)

            if gnews_items:
                sem = asyncio.Semaphore(4)
                hydrated_any = False

                async def _hydrate(idx: int, item: IntelItem) -> tuple[int, IntelItem]:
                    nonlocal hydrated_any
                    if m := STATUS_RE.search(item.url):
                        async with sem:
                            st = await fetch_x_status(
                                ctx,
                                m.group("user") or "i",
                                m.group("id"),
                                original_url=item.url,
                            )
                            if st.ok and st.items:
                                hydrated_any = True
                                full = st.items[0]
                                full.strategy_used = f"gnews_site_x+{full.strategy_used}"
                                return idx, full
                    return idx, item

                hydrate_tasks = [
                    _hydrate(idx, item) for idx, item in enumerate(gnews_items[: min(limit, 6)])
                ]
                if hydrate_tasks:
                    for idx, item in await asyncio.gather(*hydrate_tasks):
                        gnews_items[idx] = item

                if cache is not None:
                    cache.record_provider_success("gnews_site_x")
                return _finalize(
                    gnews_items,
                    "gnews_site_x+fxembed" if hydrated_any else "gnews_site_x",
                    coverage="global",
                )
            saw_clean_empty = True

        # 3c. Nitter / XCancel RSS mirror pool (with circuit-breaker)
        encoded = quote_plus(query)
        for mirror in ctx.config.nitter_mirrors:
            prov_name = f"nitter:{mirror}"
            if not _can_run(prov_name):
                continue
            rss_url = f"{mirror.rstrip('/')}/search/rss?f=tweets&q={encoded}"
            try:
                resp = await ctx.http.get(rss_url, impersonate="chrome", retries=0)
                if resp.status_code == 200 and "<rss" in resp.text[:500].lower():
                    items = parse_nitter_rss(resp.text, strategy=f"nitter_search:{mirror}")
                    if items:
                        if cache is not None:
                            cache.record_provider_success(prov_name)
                        return _finalize(items, f"nitter_search:{mirror}", coverage="global")
                    saw_clean_empty = True
                elif resp.status_code in (429, 451, 503):
                    code = (
                        ErrorCode.RATE_LIMITED
                        if resp.status_code == 429
                        else ErrorCode.UPSTREAM_UNAVAILABLE
                    )
                    err_msg = f"HTTP {resp.status_code} from {mirror}"
                    if cache is not None:
                        cache.record_provider_failure(prov_name, code, err_msg)
                    errors.append(ProviderError(provider=prov_name, code=code, message=err_msg))
            except Exception as exc:
                errors.append(
                    ProviderError(
                        provider=prov_name, code=ErrorCode.NETWORK_ERROR, message=str(exc)
                    )
                )

        # 3d. DuckDuckGo site-scoped search fallback
        if _can_run("ddg_site_x"):
            ddg_items = await ddg_search(
                f"(site:x.com OR site:twitter.com) {query}",
                limit=limit,
                platform=Platform.X,
                strategy="ddg_site_x",
            )
            if ddg_items:
                return _finalize(ddg_items, "ddg_site_x", coverage="global")
            saw_clean_empty = True

    final_code = ErrorCode.NO_RESULTS if saw_clean_empty else ErrorCode.UPSTREAM_UNAVAILABLE
    if any(e.code == ErrorCode.RATE_LIMITED for e in errors) and not saw_clean_empty:
        final_code = ErrorCode.RATE_LIMITED
    elif any(e.code == ErrorCode.SESSION_EXPIRED for e in errors) and not saw_clean_empty:
        final_code = ErrorCode.SESSION_EXPIRED

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=query,
        error_code=final_code,
        error_message=(
            "Các nguồn tìm X thực thi xong nhưng không có bài khớp truy vấn."
            if final_code == ErrorCode.NO_RESULTS
            else "Các provider tìm kiếm X hiện đang bị giới hạn hoặc không khả dụng."
        ),
        hint="Dùng `super-crawl watchlist run` cho các tài khoản theo dõi, hoặc cấu hình SUPER_CRAWL_X_BEARER_TOKEN / twitter-cli để tìm realtime toàn X.",
        provider_errors=errors,
        coverage="global",
        degraded=bool(errors),
    )
