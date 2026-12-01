"""Zero-login Telegram public channel adapter via https://t.me/s/{channel}."""

from __future__ import annotations

import re
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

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

TG_RE = re.compile(
    r"https?://(?:t\.me|telegram\.me)/(?:s/)?(?P<channel>[A-Za-z0-9_]{3,})(?:/(?P<msg_id>\d+))?"
)


def _parse_views(raw: str) -> int | None:
    s = raw.strip().upper().replace(",", "")
    if not s:
        return None
    try:
        if s.endswith("K"):
            return int(float(s[:-1]) * 1_000)
        if s.endswith("M"):
            return int(float(s[:-1]) * 1_000_000)
        return int(float(s))
    except ValueError:
        return None


def parse_telegram_channel_html(
    html: str,
    channel: str,
    limit: int = 20,
) -> tuple[ProfileInfo | None, list[IntelItem]]:
    """Parse t.me/s/{channel} HTML into channel ProfileInfo and IntelItems."""
    soup = BeautifulSoup(html, "lxml")
    title_el = soup.select_one(".tgme_channel_info_header_title")
    desc_el = soup.select_one(".tgme_channel_info_description")
    subs_el = soup.select_one(".tgme_channel_info_counter .counter_value")

    title = title_el.get_text(" ", strip=True) if title_el else None
    bio = desc_el.get_text(" ", strip=True) if desc_el else None
    subs = _parse_views(subs_el.get_text(strip=True)) if subs_el else None

    profile = (
        ProfileInfo(
            platform=Platform.TELEGRAM,
            handle=channel,
            display_name=title,
            url=f"https://t.me/s/{channel}",
            bio=bio,
            followers=subs,
            strategy_used="telegram_web_preview",
        )
        if title or bio
        else None
    )

    items: list[IntelItem] = []
    messages = soup.select(".tgme_widget_message_wrap .tgme_widget_message")
    # Latest posts sit at the bottom of t.me/s/<channel>; reverse for newest-first
    for msg in reversed(messages):
        data_post = str(msg.get("data-post") or "")
        msg_id = data_post.split("/")[-1] if "/" in data_post else None
        link_el = msg.select_one("a.tgme_widget_message_date")
        post_url = (
            str(link_el["href"]) if link_el and link_el.get("href") else f"https://t.me/{channel}"
        )
        time_el = msg.select_one("a.tgme_widget_message_date time")
        published_at = str(time_el["datetime"]) if time_el and time_el.get("datetime") else None

        text_el = msg.select_one(".tgme_widget_message_text")
        text = text_el.get_text("\n", strip=True) if text_el else ""

        views_el = msg.select_one(".tgme_widget_message_views")
        views = _parse_views(views_el.get_text(strip=True)) if views_el else None

        media: list[MediaItem] = []
        for photo in msg.select(".tgme_widget_message_photo_wrap"):
            style = str(photo.get("style") or "")
            if m := re.search(r"url\(['\"]?(https?://[^'\")]+)", style):
                media.append(MediaItem(kind="image", url=m.group(1)))

        if not text and not media:
            continue

        items.append(
            IntelItem(
                platform=Platform.TELEGRAM,
                kind="post",
                id=msg_id,
                url=post_url,
                text=text,
                author=AuthorInfo(
                    name=title or channel,
                    handle=channel,
                    url=f"https://t.me/{channel}",
                ),
                published_at=published_at,
                metrics=MetricsInfo(views=views) if views is not None else None,
                media=media,
                strategy_used="telegram_web_preview",
            )
        )
        if len(items) >= limit:
            break

    return profile, items


async def fetch_telegram_url(
    ctx: AdapterContext,
    url: str,
    limit: int = 20,
    query: str | None = None,
) -> ScrapeResult:
    """Fetch public Telegram channel posts (or channel search) without login."""
    m = TG_RE.search(url)
    if not m:
        return ScrapeResult(
            ok=False,
            platform=Platform.TELEGRAM,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="URL Telegram không hợp lệ.",
        )

    channel = m.group("channel")
    msg_id = m.group("msg_id")
    preview_url = f"https://t.me/s/{channel}"
    if query:
        preview_url = f"{preview_url}?q={quote_plus(query)}"
    elif msg_id:
        preview_url = f"https://t.me/s/{channel}/{msg_id}"

    try:
        resp = await ctx.http.get(preview_url, impersonate="chrome")
        if resp.status_code != 200:
            return ScrapeResult(
                ok=False,
                platform=Platform.TELEGRAM,
                query_or_url=url,
                error_code=ErrorCode.NOT_FOUND,
                error_message=f"Telegram trả mã {resp.status_code}.",
            )
        profile, items = parse_telegram_channel_html(resp.text, channel, limit=limit)
        if msg_id:
            exact = [it for it in items if it.id == msg_id]
            if exact:
                items = exact
        if not profile and not items:
            return ScrapeResult(
                ok=False,
                platform=Platform.TELEGRAM,
                query_or_url=url,
                error_code=ErrorCode.AUTH_WALL,
                error_message="Kênh Telegram này là private hoặc đã tắt web preview (t.me/s).",
            )
        return ScrapeResult(
            ok=True,
            platform=Platform.TELEGRAM,
            query_or_url=url,
            profile=profile,
            items=items,
            strategy_used="telegram_web_preview",
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TELEGRAM,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
