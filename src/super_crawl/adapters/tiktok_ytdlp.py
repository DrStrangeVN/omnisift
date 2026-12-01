"""TikTok metadata-only extraction via yt-dlp subprocess (zero-login, never downloads media)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from datetime import UTC, datetime
from typing import Any

from super_crawl.adapters.base import AdapterContext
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

_HASHTAG_RE = re.compile(r"#([A-Za-z0-9_\u00C0-\u024F\u1E00-\u1EFF]+)")
_GENERIC_CAPTION_RE = re.compile(r"^tiktok\s+(?:video|photo)\s+#\d+$", re.IGNORECASE)


def _int_or_none(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _iso_from_unix(ts: Any) -> str | None:
    if ts is None or isinstance(ts, bool):
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _extract_ordered_album_images(data: dict[str, Any]) -> list[MediaItem]:
    """Extract ordered photo/slideshow image URLs when yt-dlp actually returns album frames."""
    images: list[MediaItem] = []
    seen: set[str] = set()
    # Only treat explicit multi-image lists (or non-cover thumbnails if flagged as images) as album media.
    raw_images = data.get("images")
    if isinstance(raw_images, list):
        for img in raw_images:
            url = img.get("url") if isinstance(img, dict) else (str(img) if img else "")
            if url and url not in seen:
                seen.add(url)
                images.append(MediaItem(kind="image", url=str(url)))
    return images


def normalize_ytdlp_tiktok_entry(
    data: dict[str, Any],
    *,
    kind_hint: str = "video",
    expected_url: str | None = None,
    strategy: str = "yt_dlp_tiktok",
) -> IntelItem:
    """Normalize yt-dlp TikTok JSON object into IntelItem, honoring TikTok semantics."""
    extractor = str(data.get("extractor") or data.get("extractor_key") or "")
    if extractor and "douyin" in extractor.lower():
        raise ValueError(f"Douyin extractor '{extractor}' is distinct from TikTok.")

    vid = str(data.get("id") or "")
    handle = str(data.get("uploader") or "").strip() or None
    display_name = str(data.get("channel") or data.get("creator") or "").strip() or None
    description = str(data.get("description") or data.get("title") or "").strip()
    published_at = _iso_from_unix(data.get("timestamp"))

    # Canonical URL (never store tracking query params)
    if handle and vid:
        canonical_url = f"https://www.tiktok.com/@{handle}/{kind_hint}/{vid}"
    else:
        raw_url = str(data.get("webpage_url") or data.get("url") or expected_url or "")
        canonical_url = raw_url.split("?")[0] if raw_url else "https://www.tiktok.com"

    # yt-dlp maps TikTok shareCount into `repost_count` — map back to `shares`, NOT `reposts`.
    likes = _int_or_none(data.get("like_count"))
    views = _int_or_none(data.get("view_count"))
    comments = _int_or_none(data.get("comment_count"))
    shares = _int_or_none(data.get("repost_count"))

    media: list[MediaItem] = []
    if kind_hint == "photo":
        media = _extract_ordered_album_images(data)

    is_generic_caption = bool(description and _GENERIC_CAPTION_RE.match(description))

    missing_fields: list[str] = []
    if not vid:
        missing_fields.append("id")
    if not description:
        missing_fields.append("description")
    elif is_generic_caption:
        missing_fields.extend(["description", "generic_caption"])
    if not handle:
        missing_fields.append("author")
    if not published_at:
        missing_fields.append("published_at")
    if kind_hint == "photo" and not media:
        missing_fields.append("album_images")

    extra: dict[str, Any] = {
        "stats_fetched_at": datetime.now(UTC).isoformat(),
        "completeness": "partial" if missing_fields else "complete",
    }
    if is_generic_caption:
        extra["generic_caption"] = True
    if missing_fields:
        extra["missing_fields"] = missing_fields
    if (dur := _int_or_none(data.get("duration"))) is not None:
        extra["duration_seconds"] = dur
    if track := data.get("track"):
        extra["music_title"] = str(track)
    if artist := data.get("artist"):
        extra["artist"] = str(artist)
    if uploader_id := data.get("uploader_id"):
        extra["author_id"] = str(uploader_id)
    if channel_id := data.get("channel_id"):
        extra["sec_uid"] = str(channel_id)

    tags = [] if is_generic_caption else list(dict.fromkeys(_HASHTAG_RE.findall(description)))[:15]
    if tags:
        extra["hashtags"] = tags

    return IntelItem(
        platform=Platform.TIKTOK,
        kind=kind_hint,
        id=vid or None,
        url=canonical_url,
        title=str(data.get("title") or "") or None,
        text=description,
        author=AuthorInfo(
            name=display_name,
            handle=handle,
            url=f"https://www.tiktok.com/@{handle}" if handle else None,
        ),
        published_at=published_at,
        metrics=MetricsInfo(
            likes=likes,
            reposts=None,
            replies=None,
            views=views,
            comments=comments,
            shares=shares,
        ),
        media=media,
        tags=tags,
        strategy_used=strategy,
        extra=extra,
    )


async def _run_ytdlp_json(
    bin_path: str,
    args: list[str],
    timeout_sec: float,
) -> tuple[dict[str, Any] | None, ErrorCode, str | None]:
    """Run yt-dlp via subprocess argv with clean timeout/kill cleanup and strict JSON parsing."""
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:
        return None, ErrorCode.NETWORK_ERROR, str(exc)

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return None, ErrorCode.UPSTREAM_UNAVAILABLE, f"yt-dlp timed out after {timeout_sec:.0f}s."

    stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()
    stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        low = stderr_txt.lower()
        if "429" in low or "too many requests" in low or "rate limit" in low:
            return None, ErrorCode.RATE_LIMITED, stderr_txt[-300:] or "yt-dlp HTTP 429"
        if "login" in low or "private" in low or "captcha" in low or "verify" in low:
            return (
                None,
                ErrorCode.AUTH_WALL,
                stderr_txt[-300:] or "TikTok requires login/challenge.",
            )
        if "not found" in low or "unable to extract" in low or "404" in low:
            return None, ErrorCode.NOT_FOUND, stderr_txt[-300:] or "TikTok item not found."
        return (
            None,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            stderr_txt[-300:] or f"yt-dlp exited {proc.returncode}",
        )

    if not stdout_txt:
        return None, ErrorCode.PARSE_ERROR, "yt-dlp returned empty stdout."

    try:
        parsed = json.loads(stdout_txt)
    except json.JSONDecodeError as exc:
        return None, ErrorCode.PARSE_ERROR, f"yt-dlp malformed JSON: {exc}"

    if not isinstance(parsed, dict):
        return None, ErrorCode.PARSE_ERROR, "yt-dlp output is not a JSON object."

    return parsed, ErrorCode.NONE, None


async def fetch_tiktok_video_ytdlp(
    ctx: AdapterContext,
    url: str,
    *,
    expected_id: str | None = None,
    kind_hint: str = "video",
) -> ScrapeResult:
    """Fetch metadata for a single TikTok video/photo URL without downloading media."""
    bin_path = shutil.which(ctx.config.yt_dlp_bin)
    if not bin_path:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=f"Chưa tìm thấy binary `{ctx.config.yt_dlp_bin}` trên máy.",
            hint="Cài yt-dlp (`brew install yt-dlp`) để đọc metadata TikTok không cần đăng nhập.",
            provider_errors=[
                ProviderError(
                    provider="yt_dlp_tiktok",
                    code=ErrorCode.UNSUPPORTED,
                    message=f"Binary `{ctx.config.yt_dlp_bin}` missing.",
                )
            ],
        )

    timeout_sec = min(float(ctx.config.tiktok_operation_timeout_seconds), 40.0)
    args = [
        "--ignore-config",
        "--skip-download",
        "--dump-single-json",
        "--no-playlist",
        "--no-warnings",
        "--socket-timeout",
        "15",
        "--retries",
        "0",
        "--extractor-retries",
        "0",
        url,
    ]
    data, err_code, err_msg = await _run_ytdlp_json(bin_path, args, timeout_sec)
    if data is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=err_code,
            error_message=err_msg or "yt-dlp failed to fetch TikTok metadata.",
            provider_errors=[
                ProviderError(provider="yt_dlp_tiktok", code=err_code, message=err_msg or "failed")
            ],
        )

    extractor = str(data.get("extractor") or data.get("extractor_key") or "")
    if extractor and "douyin" in extractor.lower():
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="URL trỏ tới Douyin, không phải TikTok.",
        )

    if expected_id and str(data.get("id") or "") != expected_id:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.PARSE_ERROR,
            error_message=f"Video ID trả về ({data.get('id')}) không khớp URL ({expected_id}).",
        )

    item = normalize_ytdlp_tiktok_entry(data, kind_hint=kind_hint, expected_url=url)
    if kind_hint == "photo" and not item.media:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="yt-dlp không trích xuất được danh sách ảnh album cho TikTok photo/slideshow này.",
            hint="Cần backend browser/service hỗ trợ slideshow để lấy đủ danh sách ảnh theo thứ tự.",
            incomplete=True,
            provider_errors=[
                ProviderError(
                    provider="yt_dlp_tiktok",
                    code=ErrorCode.UNSUPPORTED,
                    message="album_images missing for /photo/ URL",
                )
            ],
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url=url,
        items=[item],
        strategy_used="yt_dlp_tiktok",
        coverage="direct",
    )


async def fetch_tiktok_profile_ytdlp(
    ctx: AdapterContext,
    handle: str,
    *,
    limit: int = 15,
) -> ScrapeResult:
    """Fetch public TikTok user profile & recent videos via yt-dlp --flat-playlist."""
    clean_handle = handle.lstrip("@").strip()
    target_url = f"https://www.tiktok.com/@{clean_handle}"
    bin_path = shutil.which(ctx.config.yt_dlp_bin)
    if not bin_path:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=f"Chưa tìm thấy binary `{ctx.config.yt_dlp_bin}`.",
            provider_errors=[
                ProviderError(
                    provider="yt_dlp_tiktok_profile",
                    code=ErrorCode.UNSUPPORTED,
                    message=f"Binary `{ctx.config.yt_dlp_bin}` missing.",
                )
            ],
        )

    timeout_sec = min(float(ctx.config.tiktok_operation_timeout_seconds), 40.0)
    args = [
        "--ignore-config",
        "--flat-playlist",
        "--dump-single-json",
        "--playlist-end",
        str(max(1, limit)),
        "--no-warnings",
        "--socket-timeout",
        "15",
        target_url,
    ]
    data, err_code, err_msg = await _run_ytdlp_json(bin_path, args, timeout_sec)
    if data is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=err_code,
            error_message=err_msg or f"Không lấy được profile TikTok @{clean_handle}.",
            provider_errors=[
                ProviderError(
                    provider="yt_dlp_tiktok_profile",
                    code=err_code,
                    message=err_msg or "failed",
                )
            ],
        )

    entries = data.get("entries") or []
    profile_sec_uid = str(data.get("id") or "").strip() or None
    items: list[IntelItem] = []
    profile: ProfileInfo | None = None

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_uploader = str(entry.get("uploader") or "").strip()
        entry_sec_uid = str(entry.get("channel_id") or "").strip() or None
        # Reject recommended/unrelated videos from other authors (TT-35)
        handle_match = entry_uploader.lower() == clean_handle.lower()
        secuid_match = bool(profile_sec_uid and entry_sec_uid and profile_sec_uid == entry_sec_uid)
        if not (handle_match or secuid_match):
            continue

        if profile is None:
            profile = ProfileInfo(
                platform=Platform.TIKTOK,
                handle=entry_uploader or clean_handle,
                display_name=str(entry.get("channel") or "").strip() or None,
                url=target_url,
                strategy_used="yt_dlp_tiktok_profile",
            )
        items.append(
            normalize_ytdlp_tiktok_entry(
                entry,
                kind_hint="video",
                strategy="yt_dlp_tiktok_profile",
            )
        )
        if len(items) >= limit:
            break

    if not items and profile is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=ErrorCode.NO_RESULTS
            if isinstance(entries, list) and not entries
            else ErrorCode.AUTH_WALL,
            error_message=f"Profile @{clean_handle} không có video công khai khớp tác giả.",
            coverage="direct",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url=target_url,
        profile=profile,
        items=items,
        strategy_used="yt_dlp_tiktok_profile",
        coverage="direct",
    )
