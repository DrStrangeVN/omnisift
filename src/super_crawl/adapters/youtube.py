"""Zero-login YouTube adapter (oEmbed + HTML meta + youtube-transcript-api + RSS feeds)."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlparse

from youtube_transcript_api import YouTubeTranscriptApi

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

YT_SHORTS_RE = re.compile(r"youtube\.com/(?:shorts|embed|live)/(?P<id>[A-Za-z0-9_-]{11})")
YT_CHANNEL_ID_RE = re.compile(r'"channelId":"(?P<id>UC[A-Za-z0-9_-]{22})"')
YT_DIRECT_CID_RE = re.compile(r"youtube\.com/channel/(?P<id>UC[A-Za-z0-9_-]{22})")


def extract_youtube_video_id(url: str) -> str | None:
    """Extract 11-character YouTube video ID from standard, short, or embed URLs."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid if len(vid) == 11 else None
    if m := YT_SHORTS_RE.search(url):
        return m.group("id")
    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            return qs["v"][0]
    return None


def _fetch_transcript_sync(video_id: str, languages: tuple[str, ...]) -> str | None:
    api = YouTubeTranscriptApi()
    try:
        fetched = api.fetch(video_id, languages=languages)
        return " ".join(snippet.text.strip() for snippet in fetched if snippet.text.strip())
    except Exception:
        try:
            transcript_list = api.list(video_id)
            first = next(iter(transcript_list))
            fetched = first.fetch()
            return " ".join(snippet.text.strip() for snippet in fetched if snippet.text.strip())
        except Exception:
            return None


async def fetch_youtube_url(
    ctx: AdapterContext,
    url: str,
    limit: int = 15,
    languages: tuple[str, ...] = ("vi", "en"),
) -> ScrapeResult:
    """Fetch YouTube video metadata + transcript OR channel RSS feed without login."""
    video_id = extract_youtube_video_id(url)
    if video_id:
        return await fetch_youtube_video(ctx, video_id, original_url=url, languages=languages)

    # Channel feed path
    channel_id: str | None = None
    if m := YT_DIRECT_CID_RE.search(url):
        channel_id = m.group("id")
    else:
        try:
            resp = await ctx.http.get(url, impersonate="chrome")
            if resp.status_code == 200 and (cm := YT_CHANNEL_ID_RE.search(resp.text)):
                channel_id = cm.group("id")
        except Exception:
            pass

    if channel_id:
        from super_crawl.adapters.rss import fetch_rss_url

        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        res = await fetch_rss_url(ctx, rss_url, limit=limit, platform=Platform.YOUTUBE)
        if res.ok:
            res.profile = ProfileInfo(
                platform=Platform.YOUTUBE,
                handle=channel_id,
                url=url,
                strategy_used="youtube_rss",
            )
            res.query_or_url = url
            return res

    return ScrapeResult(
        ok=False,
        platform=Platform.YOUTUBE,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không phân giải được video ID hoặc channel ID từ URL YouTube.",
    )


async def fetch_youtube_video(
    ctx: AdapterContext,
    video_id: str,
    *,
    original_url: str | None = None,
    languages: tuple[str, ...] = ("vi", "en"),
) -> ScrapeResult:
    """Fetch YouTube video metadata + subtitle transcript without login."""
    canonical = original_url or f"https://www.youtube.com/watch?v={video_id}"
    title: str | None = None
    author_name: str | None = None
    author_url: str | None = None
    thumb: str | None = None
    description: str = ""

    # 1. Public oEmbed endpoint (no bot check)
    try:
        oembed = await ctx.http.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
            impersonate=None,
        )
        if oembed.status_code == 200:
            data = oembed.json()
            title = data.get("title")
            author_name = data.get("author_name")
            author_url = data.get("author_url")
            thumb = data.get("thumbnail_url")
    except Exception:
        pass

    # 2. Watch page meta description fallback
    try:
        page = await ctx.http.get(
            f"https://www.youtube.com/watch?v={video_id}", impersonate="chrome"
        )
        if page.status_code == 200:
            meta = extract_meta_tags(page.text)
            title = title or meta.get("og:title") or meta.get("title")
            description = meta.get("og:description") or meta.get("description") or ""
            thumb = thumb or meta.get("og:image")
    except Exception:
        pass

    # 3. Transcript via youtube-transcript-api (runs in worker thread)
    transcript = await asyncio.to_thread(_fetch_transcript_sync, video_id, languages)

    if not title and not transcript:
        return ScrapeResult(
            ok=False,
            platform=Platform.YOUTUBE,
            query_or_url=canonical,
            error_code=ErrorCode.NOT_FOUND,
            error_message="Không lấy được metadata hoặc phụ đề cho video YouTube này.",
        )

    body_parts: list[str] = []
    if description:
        body_parts.append(f"Description: {description}")
    if transcript:
        body_parts.append(f"Transcript:\n{transcript[:8000]}")

    item = IntelItem(
        platform=Platform.YOUTUBE,
        kind="video",
        id=video_id,
        url=canonical,
        title=title,
        text="\n\n".join(body_parts),
        author=AuthorInfo(name=author_name, url=author_url) if author_name else None,
        media=[MediaItem(kind="image", url=thumb)] if thumb else [],
        extra={"has_transcript": bool(transcript)},
        strategy_used="youtube_oembed+transcript" if transcript else "youtube_oembed",
    )
    return ScrapeResult(
        ok=True,
        platform=Platform.YOUTUBE,
        query_or_url=canonical,
        items=[item],
        strategy_used=item.strategy_used,
    )
