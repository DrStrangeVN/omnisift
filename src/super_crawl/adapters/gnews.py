"""Google News RSS search and batchexecute article URL decoder (zero login)."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.parse
from urllib.parse import urlparse

import feedparser

from super_crawl.adapters.base import AdapterContext, strip_html
from super_crawl.models import AuthorInfo, ErrorCode, IntelItem, Platform, ProviderError

_VIETNAMESE_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]"
)
_SG_RE = re.compile(r'data-n-a-sg="([^"]+)"')
_TS_RE = re.compile(r'data-n-a-ts="([^"]+)"')
_GARTURLRES_RE = re.compile(r'"garturlres","(https?://[^"]+)"')


def has_vietnamese_chars(text: str) -> bool:
    """Return True if text contains Vietnamese diacritics."""
    return bool(_VIETNAMESE_RE.search(text.lower()))


def is_google_news_article_url(url: str) -> bool:
    """Return True for Google News article wrapper URLs (not RSS search/topic feeds)."""
    parsed = urlparse(url)
    if parsed.netloc.lower() != "news.google.com":
        return False
    path = parsed.path.lower()
    return "/articles/" in path or "/read/" in path


def _extract_article_id(url: str) -> str | None:
    path = urlparse(url).path.strip("/")
    for prefix in ("rss/articles/", "articles/", "rss/read/", "read/"):
        if prefix in path:
            art_id = path.split(prefix, 1)[1].split("/")[0]
            return art_id or None
    return None


async def decode_google_news_url(ctx: AdapterContext, url: str) -> str:
    """Decode an opaque Google News article URL into the canonical destination URL."""
    art_id = _extract_article_id(url)
    if not art_id:
        return url

    try:
        page_resp = None
        for candidate in (
            f"https://news.google.com/rss/articles/{art_id}",
            f"https://news.google.com/articles/{art_id}",
        ):
            resp = await ctx.http.get(
                candidate,
                impersonate="chrome",
                retries=0,
            )
            if resp.status_code == 200 and _SG_RE.search(resp.text) and _TS_RE.search(resp.text):
                page_resp = resp
                break
        if page_resp is None:
            return url
        sg_match = _SG_RE.search(page_resp.text)
        ts_match = _TS_RE.search(page_resp.text)
        if not sg_match or not ts_match:
            return url
        sg, ts = sg_match.group(1), ts_match.group(1)

        inner = json.dumps(
            [
                "garturlreq",
                [
                    [
                        "X",
                        "X",
                        ["X", "X"],
                        None,
                        None,
                        1,
                        1,
                        "US:en",
                        None,
                        1,
                        None,
                        None,
                        None,
                        None,
                        None,
                        0,
                        1,
                    ],
                    "X",
                    "X",
                    1,
                    [1, 1, 1],
                    1,
                    1,
                    None,
                    0,
                    0,
                    None,
                    0,
                ],
                art_id,
                int(ts),
                sg,
            ]
        )
        payload = "f.req=" + urllib.parse.quote(json.dumps([[["Fbv4je", inner, None, "generic"]]]))
        post_resp = await ctx.http.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "Referer": "https://news.google.com/",
            },
            data=payload,
            impersonate="chrome",
            retries=0,
        )
        if post_resp.status_code != 200:
            return url
        normalized = post_resp.text.replace('\\"', '"')
        if m := _GARTURLRES_RE.search(normalized):
            return m.group(1)
    except Exception:
        pass
    return url


async def google_news_rss_query(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 10,
    decode_urls: bool = True,
    platform: Platform = Platform.RSS,
    strategy: str = "google_news_rss",
    locale: str | None = None,
    errors_out: list[ProviderError] | None = None,
) -> list[IntelItem]:
    """Query Google News RSS search with locale auto-detection and optional URL decoding."""
    use_vi = locale == "vi" or (locale is None and has_vietnamese_chars(query))
    if use_vi:
        params = {"q": query, "hl": "vi", "gl": "VN", "ceid": "VN:vi"}
    else:
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}

    try:
        resp = await ctx.http.get(
            "https://news.google.com/rss/search",
            params=params,
            impersonate="chrome",
            retries=1,
        )
        if resp.status_code != 200:
            if errors_out is not None:
                code = (
                    ErrorCode.RATE_LIMITED
                    if resp.status_code == 429
                    else ErrorCode.UPSTREAM_UNAVAILABLE
                )
                errors_out.append(
                    ProviderError(
                        provider="gnews_rss",
                        code=code,
                        message=f"Google News RSS HTTP {resp.status_code}",
                    )
                )
            return []
        feed = feedparser.parse(resp.text)
        entries = list(feed.entries[:limit])
        if not entries:
            return []

        raw_links = [str(e.get("link") or "") for e in entries]
        if decode_urls:
            sem = asyncio.Semaphore(3)

            async def _dec(u: str) -> str:
                if not u or not is_google_news_article_url(u):
                    return u
                async with sem:
                    return await decode_google_news_url(ctx, u)

            resolved_links = list(await asyncio.gather(*(_dec(u) for u in raw_links)))
        else:
            resolved_links = raw_links

        items: list[IntelItem] = []
        for entry, link in zip(entries, resolved_links, strict=True):
            if not link:
                continue
            source_obj = entry.get("source")
            source_title = source_obj.get("title") if isinstance(source_obj, dict) else None
            items.append(
                IntelItem(
                    platform=platform,
                    kind="search_hit",
                    url=link,
                    title=str(entry.get("title") or "") or None,
                    text=strip_html(str(entry.get("summary") or ""))[:1500],
                    author=AuthorInfo(name=str(source_title)) if source_title else None,
                    published_at=str(entry.get("published") or "") or None,
                    strategy_used=strategy,
                )
            )
        return items
    except Exception as exc:
        if errors_out is not None:
            errors_out.append(
                ProviderError(provider="gnews_rss", code=ErrorCode.NETWORK_ERROR, message=str(exc))
            )
        return []
