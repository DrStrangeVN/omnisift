"""Zero-login Bluesky adapter using official public AppView XRPC API."""

from __future__ import annotations

import re

from super_crawl.adapters.base import AdapterContext
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ScrapeResult,
)

BSKY_API = "https://public.api.bsky.app/xrpc"
BSKY_POST_RE = re.compile(r"https?://bsky\.app/profile/(?P<actor>[^/]+)/post/(?P<rkey>[^/?#]+)")
BSKY_PROFILE_RE = re.compile(r"https?://bsky\.app/profile/(?P<actor>[^/?#]+)")


def parse_bsky_post(post: dict, strategy: str = "bsky_public_xrpc") -> IntelItem:
    """Convert Bluesky PostView dict into normalized IntelItem."""
    author = post.get("author") or {}
    handle = str(author.get("handle") or "")
    uri = str(post.get("uri") or "")
    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
    web_url = f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else uri

    record = post.get("record") or {}
    media: list[MediaItem] = []
    embed = post.get("embed") or {}
    for img in embed.get("images") or []:
        if isinstance(img, dict) and img.get("fullsize"):
            media.append(MediaItem(kind="image", url=str(img["fullsize"]), alt_text=img.get("alt")))

    return IntelItem(
        platform=Platform.BLUESKY,
        kind="post",
        id=rkey or None,
        url=web_url,
        text=str(record.get("text") or ""),
        author=AuthorInfo(
            name=author.get("displayName"),
            handle=handle or None,
            url=f"https://bsky.app/profile/{handle}" if handle else None,
            avatar_url=author.get("avatar"),
        ),
        published_at=record.get("createdAt") or post.get("indexedAt"),
        metrics=MetricsInfo(
            likes=post.get("likeCount"),
            reposts=post.get("repostCount"),
            replies=post.get("replyCount"),
        ),
        media=media,
        strategy_used=strategy,
    )


async def fetch_bluesky_url(ctx: AdapterContext, url: str, limit: int = 20) -> ScrapeResult:
    """Fetch a Bluesky post thread or user profile+feed without authentication."""
    if m := BSKY_POST_RE.search(url):
        actor, rkey = m.group("actor"), m.group("rkey")
        try:
            prof = await ctx.http.get(
                f"{BSKY_API}/app.bsky.actor.getProfile",
                params={"actor": actor},
                impersonate=None,
            )
            did = prof.json().get("did") if prof.status_code == 200 else actor
            at_uri = f"at://{did}/app.bsky.feed.post/{rkey}"
            resp = await ctx.http.get(
                f"{BSKY_API}/app.bsky.feed.getPostThread",
                params={"uri": at_uri, "depth": 5},
                impersonate=None,
            )
            if resp.status_code == 200:
                thread = resp.json().get("thread") or {}
                items: list[IntelItem] = []
                if isinstance(thread.get("post"), dict):
                    items.append(parse_bsky_post(thread["post"]))
                for reply in (thread.get("replies") or [])[: limit - 1]:
                    if isinstance(reply, dict) and isinstance(reply.get("post"), dict):
                        items.append(parse_bsky_post(reply["post"]))
                return ScrapeResult(
                    ok=True,
                    platform=Platform.BLUESKY,
                    query_or_url=url,
                    items=items,
                    strategy_used="bsky_public_xrpc",
                )
        except Exception as exc:
            return ScrapeResult(
                ok=False,
                platform=Platform.BLUESKY,
                query_or_url=url,
                error_code=ErrorCode.NETWORK_ERROR,
                error_message=str(exc),
            )

    if m := BSKY_PROFILE_RE.search(url):
        actor = m.group("actor")
        return await fetch_bluesky_profile(ctx, actor, limit=limit)

    return ScrapeResult(
        ok=False,
        platform=Platform.BLUESKY,
        query_or_url=url,
        error_code=ErrorCode.UNSUPPORTED,
        error_message="URL Bluesky không hợp lệ.",
    )


async def fetch_bluesky_profile(ctx: AdapterContext, actor: str, limit: int = 20) -> ScrapeResult:
    """Fetch Bluesky profile + author feed without login."""
    clean_actor = actor.lstrip("@").strip()
    url = f"https://bsky.app/profile/{clean_actor}"
    try:
        prof_resp = await ctx.http.get(
            f"{BSKY_API}/app.bsky.actor.getProfile",
            params={"actor": clean_actor},
            impersonate=None,
        )
        profile: ProfileInfo | None = None
        if prof_resp.status_code == 200:
            p = prof_resp.json()
            profile = ProfileInfo(
                platform=Platform.BLUESKY,
                handle=str(p.get("handle") or clean_actor),
                display_name=p.get("displayName"),
                url=url,
                bio=p.get("description"),
                followers=p.get("followersCount"),
                following=p.get("followsCount"),
                posts_count=p.get("postsCount"),
                avatar_url=p.get("avatar"),
                strategy_used="bsky_public_xrpc",
            )
        feed_resp = await ctx.http.get(
            f"{BSKY_API}/app.bsky.feed.getAuthorFeed",
            params={"actor": clean_actor, "limit": min(limit, 50)},
            impersonate=None,
        )
        items: list[IntelItem] = []
        if feed_resp.status_code == 200:
            for entry in feed_resp.json().get("feed") or []:
                if isinstance(entry.get("post"), dict):
                    items.append(parse_bsky_post(entry["post"]))
        if profile or items:
            return ScrapeResult(
                ok=True,
                platform=Platform.BLUESKY,
                query_or_url=url,
                profile=profile,
                items=items[:limit],
                strategy_used="bsky_public_xrpc",
            )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.BLUESKY,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.BLUESKY,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message=f"Không tìm thấy profile Bluesky @{clean_actor}.",
    )


async def search_bluesky(ctx: AdapterContext, query: str, limit: int = 15) -> ScrapeResult:
    """Search Bluesky posts via public AppView API with DuckDuckGo site:bsky.app fallback."""
    try:
        resp = await ctx.http.get(
            f"{BSKY_API}/app.bsky.feed.searchPosts",
            params={"q": query, "limit": min(limit, 50)},
            impersonate=None,
            retries=0,
        )
        if resp.status_code == 200:
            posts = resp.json().get("posts") or []
            items = [parse_bsky_post(p) for p in posts[:limit]]
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.BLUESKY,
                    query_or_url=query,
                    items=items,
                    strategy_used="bsky_public_xrpc",
                )
    except Exception:
        pass

    from super_crawl.adapters.search import ddg_search

    ddg_items = await ddg_search(
        f"site:bsky.app {query}",
        limit=limit,
        platform=Platform.BLUESKY,
        strategy="ddg_site_bsky",
    )
    if ddg_items:
        return ScrapeResult(
            ok=True,
            platform=Platform.BLUESKY,
            query_or_url=query,
            items=ddg_items,
            strategy_used="ddg_site_bsky",
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.BLUESKY,
        query_or_url=query,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tìm thấy bài Bluesky phù hợp.",
    )
