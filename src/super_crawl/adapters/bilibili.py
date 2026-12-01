"""Zero-login Bilibili video, popular feed, and search adapter."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from super_crawl.adapters.base import AdapterContext, extract_meta_tags
from super_crawl.adapters.web import fetch_via_jina_reader
from super_crawl.models import AuthorInfo, ErrorCode, IntelItem, MetricsInfo, Platform, ScrapeResult

_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")


def _iso_ts(val: Any) -> str | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        try:
            return datetime.fromtimestamp(float(val), tz=UTC).isoformat()
        except (ValueError, OSError):
            return None
    return None


def normalize_bilibili_video(
    raw: dict[str, Any], *, strategy: str = "bilibili_api"
) -> IntelItem | None:
    """Normalize a Bilibili video JSON dict from `/x/web-interface/popular` or `/view`."""
    bvid = str(raw.get("bvid") or "").strip()
    if not bvid:
        return None
    raw_owner = raw.get("owner")
    owner: dict[str, Any] = raw_owner if isinstance(raw_owner, dict) else {}
    raw_stat = raw.get("stat")
    stat: dict[str, Any] = raw_stat if isinstance(raw_stat, dict) else {}
    mid = owner.get("mid")
    return IntelItem(
        platform=Platform.BILIBILI,
        kind="video",
        id=bvid,
        url=f"https://www.bilibili.com/video/{bvid}",
        title=str(raw.get("title") or "").strip() or None,
        text=str(raw.get("desc") or raw.get("dynamic") or raw.get("title") or "").strip(),
        author=AuthorInfo(
            name=str(owner.get("name") or "").strip() or None,
            handle=str(mid) if mid else None,
            url=f"https://space.bilibili.com/{mid}" if mid else None,
            avatar_url=str(owner.get("face") or "") or None,
        )
        if owner
        else None,
        published_at=_iso_ts(raw.get("pubdate")),
        metrics=MetricsInfo(
            views=stat.get("view"),
            likes=stat.get("like"),
            replies=stat.get("reply"),
            bookmarks=stat.get("favorite"),
            shares=stat.get("share"),
        ),
        tags=[str(raw["tname"])] if raw.get("tname") else [],
        strategy_used=strategy,
    )


def parse_bilibili_popular_json(payload: dict[str, Any], *, limit: int = 20) -> list[IntelItem]:
    """Parse `/x/web-interface/popular` response JSON into IntelItems."""
    data = payload.get("data")
    rows = data.get("list") if isinstance(data, dict) else []
    if not isinstance(rows, list):
        return []
    items: list[IntelItem] = []
    for row in rows:
        if isinstance(row, dict) and (
            it := normalize_bilibili_video(row, strategy="bilibili_popular")
        ):
            items.append(it)
            if len(items) >= limit:
                break
    return items


async def _fetch_bilibili_ytdlp(ctx: AdapterContext, url: str) -> IntelItem | None:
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
        d: dict[str, Any] = json.loads(stdout_b.decode("utf-8", errors="replace"))
    except Exception:
        return None
    vid = str(d.get("id") or "")
    return IntelItem(
        platform=Platform.BILIBILI,
        kind="video",
        id=vid or None,
        url=str(d.get("webpage_url") or url),
        title=d.get("title"),
        text=str(d.get("description") or d.get("title") or "").strip(),
        author=AuthorInfo(
            name=d.get("uploader"),
            handle=str(d.get("uploader_id") or "") or None,
        )
        if (d.get("uploader") or d.get("uploader_id"))
        else None,
        published_at=_iso_ts(d.get("timestamp")),
        metrics=MetricsInfo(
            views=d.get("view_count"),
            likes=d.get("like_count"),
            comments=d.get("comment_count"),
        ),
        strategy_used="yt_dlp_bilibili",
    )


async def fetch_bilibili_url(ctx: AdapterContext, url: str, *, limit: int = 20) -> ScrapeResult:
    """Fetch Bilibili popular feed, b23.tv shortlinks, or single video metadata without login."""
    parsed = urlparse(url)
    if "b23.tv" in parsed.netloc.lower():
        try:
            r = await ctx.http.get(url, impersonate="chrome", retries=0)
            url = r.url
            parsed = urlparse(url)
        except Exception:
            pass

    if "/popular" in parsed.path.lower() or parsed.path.strip("/") == "":
        try:
            resp = await ctx.http.get(
                "https://api.bilibili.com/x/web-interface/popular",
                params={"ps": min(limit, 50), "pn": 1},
                impersonate="chrome",
                retries=1,
            )
            if resp.status_code == 200:
                items = parse_bilibili_popular_json(resp.json(), limit=limit)
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.BILIBILI,
                        query_or_url=url,
                        items=items,
                        strategy_used="bilibili_popular",
                    )
        except Exception:
            pass

    if m := _BVID_RE.search(url):
        bvid = m.group(1)
        if item := await _fetch_bilibili_ytdlp(ctx, f"https://www.bilibili.com/video/{bvid}"):
            return ScrapeResult(
                ok=True,
                platform=Platform.BILIBILI,
                query_or_url=url,
                items=[item],
                strategy_used="yt_dlp_bilibili",
            )
        try:
            resp = await ctx.http.get(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bvid},
                headers={"Referer": "https://www.bilibili.com/"},
                impersonate="chrome",
                retries=0,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data.get("data"), dict) and (
                    it := normalize_bilibili_video(data["data"], strategy="bilibili_view_api")
                ):
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.BILIBILI,
                        query_or_url=url,
                        items=[it],
                        strategy_used="bilibili_view_api",
                    )
        except Exception:
            pass

    try:
        resp = await ctx.http.get(url, impersonate="chrome", retries=0)
        if resp.status_code == 200:
            meta = extract_meta_tags(resp.text)
            if meta.get("og:title") or meta.get("og:description"):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.BILIBILI,
                    query_or_url=url,
                    items=[
                        IntelItem(
                            platform=Platform.BILIBILI,
                            kind="video",
                            url=resp.url,
                            title=meta.get("og:title") or meta.get("title"),
                            text=meta.get("og:description") or meta.get("description") or "",
                            strategy_used="bilibili_og_meta",
                        )
                    ],
                    strategy_used="bilibili_og_meta",
                )
    except Exception:
        pass

    if jina := await fetch_via_jina_reader(ctx, url, platform=Platform.BILIBILI):
        return jina

    return ScrapeResult(
        ok=False,
        platform=Platform.BILIBILI,
        query_or_url=url,
        error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
        error_message="Bilibili chặn request ẩn danh hoặc video bị giới hạn vùng.",
    )


async def search_bilibili(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search Bilibili videos via web index and popular feed matching."""
    from super_crawl.adapters.search import ddg_search

    hits = await ddg_search(
        f"site:bilibili.com/video {query}",
        limit=limit,
        platform=Platform.BILIBILI,
        strategy="ddg_site_bilibili",
    )
    if hits:
        return ScrapeResult(
            ok=True,
            platform=Platform.BILIBILI,
            query_or_url=query,
            items=hits[:limit],
            strategy_used="ddg_site_bilibili",
        )

    try:
        resp = await ctx.http.get(
            "https://api.bilibili.com/x/web-interface/popular",
            params={"ps": 50, "pn": 1},
            impersonate="chrome",
            retries=0,
        )
        if resp.status_code == 200:
            q_low = query.lower()
            matched = [
                it
                for it in parse_bilibili_popular_json(resp.json(), limit=50)
                if q_low in f"{it.title or ''} {it.text}".lower()
            ]
            if matched:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.BILIBILI,
                    query_or_url=query,
                    items=matched[:limit],
                    strategy_used="bilibili_popular_filter",
                )
    except Exception:
        pass

    return ScrapeResult(
        ok=False,
        platform=Platform.BILIBILI,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không tìm thấy video Bilibili công khai khớp truy vấn.",
    )
