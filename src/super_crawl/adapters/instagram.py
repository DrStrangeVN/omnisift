"""Zero-login Instagram public post/reel/profile/search adapter (embed -> yt-dlp -> og:meta)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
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

_IG_CODE_RE = re.compile(r"/(?:p|reel|tv)/(?P<code>[A-Za-z0-9_-]+)")


def parse_instagram_embed_html(html: str, url: str) -> IntelItem | None:
    """Extract caption, author, media, and engagement from Instagram `/embed/captioned/` HTML."""
    soup = BeautifulSoup(html, "lxml")
    body_lower = html[:8000].lower()
    if "page isn't available" in body_lower or "content isn't available" in body_lower:
        return None

    author_el = soup.select_one(".UsernameText, a.Username, header a[href*='instagram.com/']")
    handle = author_el.get_text(strip=True).lstrip("@") if author_el else None

    caption_el = soup.select_one(".Caption, .CaptionUsername + *, div.Caption")
    caption_text = ""
    if caption_el:
        for unwanted in caption_el.select(".CaptionComments, .CaptionUsername"):
            unwanted.decompose()
        caption_text = caption_el.get_text(" ", strip=True)

    likes_el = soup.select_one(".SocialProof a, .LikeText")
    likes: int | None = None
    if likes_el:
        digits = re.sub(r"[^\d]", "", likes_el.get_text())
        if digits:
            likes = int(digits)

    media: list[MediaItem] = []
    if (img := soup.select_one("img.EmbeddedMediaImage")) and (src := img.get("src")):
        media.append(MediaItem(kind="image", url=str(src)))

    if not caption_text and not handle and not media:
        return None

    m = _IG_CODE_RE.search(url)
    code = m.group("code") if m else None
    clean_url = url.split("?")[0].replace("/embed/captioned/", "/").rstrip("/") + "/"
    return IntelItem(
        platform=Platform.INSTAGRAM,
        kind="video" if "/reel/" in url else "post",
        id=code,
        url=clean_url,
        text=caption_text or f"Instagram post by @{handle}" if handle else "",
        author=AuthorInfo(
            handle=handle,
            url=f"https://www.instagram.com/{handle}/" if handle else None,
        )
        if handle
        else None,
        metrics=MetricsInfo(likes=likes),
        media=media,
        strategy_used="instagram_embed",
    )


async def _fetch_instagram_ytdlp(ctx: AdapterContext, url: str) -> IntelItem | None:
    bin_path = shutil.which(ctx.config.yt_dlp_bin)
    if not bin_path:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path,
            "--dump-single-json",
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        if proc.returncode != 0 or not stdout_b:
            return None
        data: dict[str, Any] = json.loads(stdout_b.decode("utf-8", errors="replace"))
    except Exception:
        return None

    ts = data.get("timestamp")
    pub = (
        datetime.fromtimestamp(float(ts), tz=UTC).isoformat()
        if isinstance(ts, (int, float))
        else None
    )
    handle = str(data.get("uploader_id") or data.get("channel_id") or "").lstrip("@") or None
    return IntelItem(
        platform=Platform.INSTAGRAM,
        kind="video" if data.get("duration") else "post",
        id=str(data.get("id") or "") or None,
        url=str(data.get("webpage_url") or url),
        title=data.get("title"),
        text=str(data.get("description") or data.get("title") or "").strip(),
        author=AuthorInfo(
            name=data.get("uploader") or data.get("channel"),
            handle=handle,
            url=f"https://www.instagram.com/{handle}/" if handle else None,
        )
        if (handle or data.get("uploader"))
        else None,
        published_at=pub,
        metrics=MetricsInfo(
            likes=data.get("like_count"),
            comments=data.get("comment_count"),
            views=data.get("view_count"),
        ),
        strategy_used="yt_dlp_instagram",
    )


async def fetch_instagram_url(ctx: AdapterContext, url: str, *, limit: int = 10) -> ScrapeResult:
    """Fetch a public Instagram post, reel, or profile page without login when exposed."""
    parsed = urlparse(url)
    code_m = _IG_CODE_RE.search(parsed.path)

    if code_m:
        base = url.split("?")[0].rstrip("/")
        embed_url = base if base.endswith("/embed/captioned") else f"{base}/embed/captioned/"
        try:
            resp = await ctx.http.get(embed_url, impersonate="chrome", retries=1)
            if resp.status_code == 200 and (
                item := parse_instagram_embed_html(resp.text, embed_url)
            ):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.INSTAGRAM,
                    query_or_url=url,
                    items=[item],
                    strategy_used="instagram_embed",
                )
        except Exception:
            pass

        if ytdlp_item := await _fetch_instagram_ytdlp(ctx, url):
            return ScrapeResult(
                ok=True,
                platform=Platform.INSTAGRAM,
                query_or_url=url,
                items=[ytdlp_item],
                strategy_used="yt_dlp_instagram",
            )

    try:
        resp = await ctx.http.get(url, impersonate="chrome", retries=1)
        if resp.status_code == 200:
            meta = extract_meta_tags(resp.text)
            title = meta.get("og:title") or meta.get("title") or ""
            desc = meta.get("og:description") or meta.get("description") or ""
            handle_m = re.match(r"^/?([A-Za-z0-9._]+)/?$", parsed.path)
            handle = handle_m.group(1) if handle_m else None
            if desc and "login" not in title.lower()[:15]:
                prof = (
                    ProfileInfo(
                        platform=Platform.INSTAGRAM,
                        handle=handle,
                        display_name=title.split("•")[0].strip() or None,
                        url=f"https://www.instagram.com/{handle}/",
                        bio=desc,
                        strategy_used="instagram_og_meta",
                    )
                    if handle
                    else None
                )
                return ScrapeResult(
                    ok=True,
                    platform=Platform.INSTAGRAM,
                    query_or_url=url,
                    items=[
                        IntelItem(
                            platform=Platform.INSTAGRAM,
                            kind="post",
                            id=code_m.group("code") if code_m else None,
                            url=resp.url,
                            title=title or None,
                            text=desc,
                            author=AuthorInfo(handle=handle) if handle else None,
                            strategy_used="instagram_og_meta",
                        )
                    ],
                    profile=prof,
                    strategy_used="instagram_og_meta",
                )
    except Exception:
        pass

    return ScrapeResult(
        ok=False,
        platform=Platform.INSTAGRAM,
        query_or_url=url,
        error_code=ErrorCode.AUTH_WALL,
        error_message="Instagram chặn truy cập ẩn danh với nội dung này (yêu cầu đăng nhập).",
    )


async def fetch_instagram_profile(
    ctx: AdapterContext, handle: str, *, limit: int = 10
) -> ScrapeResult:
    """Fetch public Instagram profile summary (or web-discovered posts) without login."""
    clean = handle.lstrip("@").strip().rstrip("/")
    res = await fetch_instagram_url(ctx, f"https://www.instagram.com/{clean}/", limit=limit)
    if res.ok:
        return res
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"site:instagram.com/{clean}",
        limit=limit,
        platform=Platform.INSTAGRAM,
        strategy="ddg_instagram_profile",
    )
    if hits:
        return ScrapeResult(
            ok=True,
            platform=Platform.INSTAGRAM,
            query_or_url=clean,
            items=hits[:limit],
            strategy_used="ddg_instagram_profile",
            degraded=True,
        )
    return res


async def search_instagram(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public Instagram posts/reels via web index."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"(site:instagram.com/p OR site:instagram.com/reel) {query}",
        limit=limit,
        platform=Platform.INSTAGRAM,
        strategy="ddg_site_instagram",
    )
    if not hits:
        return ScrapeResult(
            ok=False,
            platform=Platform.INSTAGRAM,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không tìm thấy bài Instagram công khai nào khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.INSTAGRAM,
        query_or_url=query,
        items=hits[:limit],
        strategy_used="ddg_site_instagram",
    )
