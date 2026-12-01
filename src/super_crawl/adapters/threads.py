"""Zero-login Threads (threads.com / threads.net) post, profile, and search adapter."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
from super_crawl.adapters.web import fetch_via_jina_reader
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

_POST_PATH_RE = re.compile(r"^/@(?P<handle>[A-Za-z0-9._]+)/post/(?P<code>[A-Za-z0-9_-]+)")
_PROFILE_PATH_RE = re.compile(r"^/@(?P<handle>[A-Za-z0-9._]+)/?$")


def _iso_from_unix(val: Any) -> str | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        try:
            return datetime.fromtimestamp(float(val), tz=UTC).isoformat()
        except (ValueError, OSError):
            return None
    return None


def _int_or_none(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str) and val.strip().isdigit():
        return int(val.strip())
    return None


def _walk_json(
    node: Any, thread_posts: list[dict[str, Any]], user_objs: list[dict[str, Any]]
) -> None:
    if isinstance(node, dict):
        if isinstance(node.get("thread_items"), list):
            for entry in node["thread_items"]:
                if isinstance(entry, dict) and isinstance(entry.get("post"), dict):
                    thread_posts.append(entry["post"])
        if isinstance(node.get("caption"), dict) and ("code" in node or "pk" in node):
            thread_posts.append(node)
        if isinstance(node.get("username"), str) and (
            "follower_count" in node or "biography" in node or "is_verified" in node
        ):
            user_objs.append(node)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk_json(v, thread_posts, user_objs)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                _walk_json(item, thread_posts, user_objs)


def _normalize_threads_post(
    post: dict[str, Any], default_handle: str | None = None
) -> IntelItem | None:
    raw_user = post.get("user")
    user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
    handle = str(user.get("username") or default_handle or "").lstrip("@").strip() or None
    code = str(post.get("code") or "").strip()
    pid = str(post.get("pk") or post.get("id") or code or "").strip() or None
    cap_obj = post.get("caption")
    text = (
        str(cap_obj.get("text") or "").strip()
        if isinstance(cap_obj, dict)
        else str(post.get("caption_text") or "").strip()
    )
    if not text and not code:
        return None

    raw_tpa = post.get("text_post_app_info")
    tpa: dict[str, Any] = raw_tpa if isinstance(raw_tpa, dict) else {}
    post_url = (
        f"https://www.threads.com/@{handle}/post/{code}"
        if handle and code
        else (f"https://www.threads.com/@{handle}" if handle else "https://www.threads.com/")
    )

    media: list[MediaItem] = []
    img_cands = (
        (post.get("image_versions2") or {}).get("candidates")
        if isinstance(post.get("image_versions2"), dict)
        else []
    )
    if (
        isinstance(img_cands, list)
        and img_cands
        and isinstance(img_cands[0], dict)
        and (img_url := img_cands[0].get("url"))
    ):
        media.append(MediaItem(kind="image", url=str(img_url)))
    vid_vers = post.get("video_versions")
    if (
        isinstance(vid_vers, list)
        and vid_vers
        and isinstance(vid_vers[0], dict)
        and (vid_url := vid_vers[0].get("url"))
    ):
        media.append(MediaItem(kind="video", url=str(vid_url)))

    return IntelItem(
        platform=Platform.THREADS,
        kind="post",
        id=pid,
        url=post_url,
        text=text,
        author=AuthorInfo(
            name=str(user.get("full_name") or "").strip() or None,
            handle=handle,
            url=f"https://www.threads.com/@{handle}" if handle else None,
            avatar_url=str(user.get("profile_pic_url") or "") or None,
            verified=bool(user["is_verified"]) if "is_verified" in user else None,
        )
        if handle
        else None,
        published_at=_iso_from_unix(post.get("taken_at")),
        metrics=MetricsInfo(
            likes=_int_or_none(post.get("like_count")),
            replies=_int_or_none(tpa.get("direct_reply_count")),
            reposts=_int_or_none(tpa.get("repost_count")),
            shares=_int_or_none(tpa.get("quote_count")),
        ),
        media=media,
        strategy_used="threads_embedded_json",
    )


def parse_threads_embedded_json(
    html: str,
    url: str,
    *,
    limit: int = 20,
) -> tuple[ProfileInfo | None, list[IntelItem]]:
    """Parse Threads SSR `<script type='application/json'>` payloads and og:meta fallback."""
    soup = BeautifulSoup(html, "lxml")
    thread_posts: list[dict[str, Any]] = []
    user_objs: list[dict[str, Any]] = []

    for script in soup.find_all("script", attrs={"type": "application/json"}):
        raw = script.string or script.get_text()
        if not raw or not any(
            k in raw for k in ("thread_items", "follower_count", "direct_reply_count", "caption")
        ):
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        _walk_json(payload, thread_posts, user_objs)

    parsed_url = urlparse(url)
    path_match = _POST_PATH_RE.match(parsed_url.path) or _PROFILE_PATH_RE.match(parsed_url.path)
    default_handle = path_match.group("handle") if path_match else None

    profile: ProfileInfo | None = None
    best_user = next((u for u in user_objs if "follower_count" in u), None) or (
        user_objs[0] if user_objs else None
    )
    if best_user:
        h = str(best_user.get("username") or default_handle or "").lstrip("@").strip()
        if h:
            profile = ProfileInfo(
                platform=Platform.THREADS,
                handle=h,
                display_name=str(best_user.get("full_name") or "").strip() or None,
                url=f"https://www.threads.com/@{h}",
                bio=str(best_user.get("biography") or "").strip() or None,
                followers=_int_or_none(best_user.get("follower_count")),
                avatar_url=str(best_user.get("profile_pic_url") or "") or None,
                verified=bool(best_user["is_verified"]) if "is_verified" in best_user else None,
                strategy_used="threads_embedded_json",
            )

    items: list[IntelItem] = []
    seen_urls: set[str] = set()
    for raw_post in thread_posts:
        item = _normalize_threads_post(raw_post, default_handle=default_handle)
        if item and item.url not in seen_urls and (item.text or item.media):
            seen_urls.add(item.url)
            items.append(item)
        if len(items) >= limit:
            break

    if not items:
        meta = extract_meta_tags(html)
        desc = meta.get("og:description") or meta.get("description") or ""
        title = meta.get("og:title") or meta.get("title")
        if desc and "log in" not in desc.lower()[:40]:
            post_m = _POST_PATH_RE.match(parsed_url.path)
            items.append(
                IntelItem(
                    platform=Platform.THREADS,
                    kind="post",
                    id=post_m.group("code") if post_m else None,
                    url=url,
                    title=title,
                    text=desc,
                    author=AuthorInfo(
                        handle=default_handle,
                        url=f"https://www.threads.com/@{default_handle}"
                        if default_handle
                        else None,
                    )
                    if default_handle
                    else None,
                    strategy_used="threads_og_meta",
                )
            )
    return profile, items


async def fetch_threads_url(
    ctx: AdapterContext,
    url: str,
    *,
    limit: int = 20,
) -> ScrapeResult:
    """Fetch a public Threads post or profile without login."""
    target = url.replace("://threads.net", "://www.threads.com").replace(
        "://www.threads.net", "://www.threads.com"
    )
    try:
        resp = await ctx.http.get(target, impersonate="chrome", retries=1)
        if resp.status_code == 200:
            profile, items = parse_threads_embedded_json(resp.text, resp.url, limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.THREADS,
                    query_or_url=url,
                    items=items,
                    profile=profile,
                    strategy_used=items[0].strategy_used,
                )
            if profile is not None:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.THREADS,
                    query_or_url=url,
                    items=[],
                    profile=profile,
                    strategy_used=profile.strategy_used,
                    degraded=True,
                )
        elif resp.status_code == 404:
            return ScrapeResult(
                ok=False,
                platform=Platform.THREADS,
                query_or_url=url,
                error_code=ErrorCode.NOT_FOUND,
                error_message="Không tìm thấy bài viết hoặc tài khoản Threads này.",
            )
    except Exception:
        pass

    if jina_res := await fetch_via_jina_reader(ctx, target, platform=Platform.THREADS):
        return jina_res

    return ScrapeResult(
        ok=False,
        platform=Platform.THREADS,
        query_or_url=url,
        error_code=ErrorCode.AUTH_WALL,
        error_message="Threads không trả nội dung công khai hoặc đang yêu cầu đăng nhập.",
    )


async def fetch_threads_profile(
    ctx: AdapterContext,
    handle: str,
    *,
    limit: int = 20,
) -> ScrapeResult:
    """Fetch a public Threads profile and visible posts without login."""
    clean = handle.lstrip("@").strip()
    return await fetch_threads_url(ctx, f"https://www.threads.com/@{clean}", limit=limit)


async def search_threads(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public Threads posts via web index and hydrate top post links."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"(site:threads.com OR site:threads.net) {query}",
        limit=limit,
        platform=Platform.THREADS,
        strategy="ddg_site_threads",
    )
    if not hits:
        return ScrapeResult(
            ok=False,
            platform=Platform.THREADS,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không tìm thấy bài Threads công khai nào qua chỉ mục web.",
        )
    hydrated: list[IntelItem] = []
    for hit in hits[: min(limit, 3)]:
        if "/post/" in hit.url:
            post_res = await fetch_threads_url(ctx, hit.url, limit=1)
            if post_res.ok and post_res.items:
                hydrated.append(post_res.items[0])
                continue
        hydrated.append(hit)
    for hit in hits[min(limit, 3) :]:
        hydrated.append(hit)
    return ScrapeResult(
        ok=True,
        platform=Platform.THREADS,
        query_or_url=query,
        items=hydrated[:limit],
        strategy_used=hydrated[0].strategy_used if hydrated else "ddg_site_threads",
    )
