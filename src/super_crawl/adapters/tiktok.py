"""TikTok intelligence orchestrator (yt-dlp metadata, shortlink resolver, optional OpenCLI/service, web index fallback)."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.tiktok_api import fetch_tiktok_comments
from super_crawl.adapters.tiktok_browser import (
    UpstreamPayloadError,
    detect_error_envelope,
    fetch_tiktok_profile_opencli,
    search_tiktok_opencli,
)
from super_crawl.adapters.tiktok_ytdlp import (
    fetch_tiktok_profile_ytdlp,
    fetch_tiktok_video_ytdlp,
)
from super_crawl.models import (
    ErrorCode,
    IntelItem,
    Platform,
    ProviderError,
    ScrapeResult,
)
from super_crawl.timefilter import filter_items_by_window, resolve_time_window

if TYPE_CHECKING:
    from super_crawl.cache import CacheStore

ALLOWED_TIKTOK_HOSTS = frozenset(
    {
        "tiktok.com",
        "www.tiktok.com",
        "m.tiktok.com",
        "vm.tiktok.com",
        "vt.tiktok.com",
        "t.tiktok.com",
    }
)
SHORTLINK_HOSTS = frozenset({"vm.tiktok.com", "vt.tiktok.com", "t.tiktok.com"})
FETCH_BACKENDS = frozenset({"auto", "ytdlp", "service", "browser", "opencli", "archive"})
SEARCH_BACKENDS = frozenset({"auto", "browser", "opencli", "service", "web", "archive"})
_WORD_RE = re.compile(r"[A-Za-z0-9_\u00C0-\u024F\u1E00-\u1EFF]+")
_NOISE_WORDS = frozenset({"the", "and", "for", "with", "của", "và", "cho", "về", "các", "những"})
TIKTOK_VIDEO_RE = re.compile(
    r"https?://(?:www\.|m\.)?tiktok\.com/(?:@(?P<user>[A-Za-z0-9_.-]+)/)?(?P<kind>video|photo)/(?P<id>\d+)"
)
TIKTOK_PROFILE_RE = re.compile(
    r"https?://(?:www\.|m\.)?tiktok\.com/@(?P<user>[A-Za-z0-9_.-]+)(?:[/?#]|$)"
)


def _resolve_backend(
    override: str | None,
    configured: str | None,
    allowed: frozenset[str],
) -> tuple[str | None, str | None]:
    raw = override if override is not None else configured
    chosen = (raw or "auto").lower().strip()
    if chosen not in allowed:
        return None, f"Backend '{chosen}' không hợp lệ (hỗ trợ: {', '.join(sorted(allowed))})."
    return chosen, None


def _fold_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def _relevance_score(
    query: str, title: str | None, text: str | None, tags: list[str] | None = None
) -> tuple[int, int]:
    """Return (matched_token_count, meaningful_query_token_count)."""
    raw_tokens = [t.lower() for t in _WORD_RE.findall(query)]
    tokens = [t for t in raw_tokens if len(t) >= 2 and t not in _NOISE_WORDS] or raw_tokens
    if not tokens:
        return 1, 1
    hay = " ".join(p for p in (title or "", text or "", " ".join(tags or [])) if p).lower()
    hay_folded = _fold_accents(hay)
    matched = 0
    for tok in dict.fromkeys(tokens):
        tok_f = _fold_accents(tok)
        if tok in hay or (len(tok_f) >= 2 and tok_f in hay_folded):
            matched += 1
    return matched, len(set(tokens))


def is_tiktok_shortlink(url: str) -> bool:
    """Return True for TikTok shortlink hosts or /t/... paths on official TikTok hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host in SHORTLINK_HOSTS:
        return True
    return host in ALLOWED_TIKTOK_HOSTS and parsed.path.startswith("/t/")


def is_tiktok_url(url: str) -> bool:
    """Strict TikTok domain check rejecting lookalikes and Douyin."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_TIKTOK_HOSTS


async def resolve_tiktok_shortlink(
    ctx: AdapterContext,
    url: str,
    *,
    max_hops: int = 5,
) -> tuple[str | None, ErrorCode, str | None]:
    """Resolve TikTok vm/vt/t and /t/ shortlinks over HTTPS with hop limit and destination host check."""
    current = url
    for _ in range(max_hops):
        parsed = urlparse(current)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in ALLOWED_TIKTOK_HOSTS:
            return (
                None,
                ErrorCode.UNSUPPORTED,
                f"Redirect host không hợp lệ hoặc không phải HTTPS TikTok: {current}",
            )
        if not is_tiktok_shortlink(current):
            return current, ErrorCode.NONE, None

        try:
            resp = await ctx.http.get(
                current, impersonate="chrome", retries=0, follow_redirects=False
            )
        except Exception as exc:
            return None, ErrorCode.NETWORK_ERROR, str(exc)

        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location")
            if not loc:
                return None, ErrorCode.PARSE_ERROR, "Shortlink redirect thiếu Location header."
            next_url = urljoin(current, loc).split("?")[0]
            next_parsed = urlparse(next_url)
            if (
                next_parsed.scheme != "https"
                or (next_parsed.hostname or "").lower() not in ALLOWED_TIKTOK_HOSTS
            ):
                return (
                    None,
                    ErrorCode.UNSUPPORTED,
                    f"Shortlink trỏ ra ngoài domain TikTok hợp lệ: {next_url}",
                )
            current = next_url
            continue

        if resp.status_code == 200 and resp.url != current:
            final_clean = resp.url.split("?")[0]
            if is_tiktok_url(final_clean):
                return final_clean, ErrorCode.NONE, None

        return (
            None,
            ErrorCode.NOT_FOUND,
            f"Không phân giải được shortlink TikTok (HTTP {resp.status_code}).",
        )

    return None, ErrorCode.BLOCKED, "Vượt quá giới hạn số bước redirect cho shortlink TikTok."


async def fetch_tiktok_url(
    ctx: AdapterContext,
    url: str,
    *,
    limit: int = 15,
    backend: str | None = None,
    cache: CacheStore | None = None,
) -> ScrapeResult:
    """Fetch a TikTok video, photo/slideshow, shortlink, or user profile honoring backend precedence."""
    if not is_tiktok_url(url):
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="URL không thuộc domain TikTok hợp lệ.",
        )

    chosen, backend_err = _resolve_backend(backend, ctx.config.tiktok_fetch_backend, FETCH_BACKENDS)
    if chosen is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=backend_err,
        )

    target = url
    if is_tiktok_shortlink(url):
        resolved, err_code, err_msg = await resolve_tiktok_shortlink(ctx, url)
        if not resolved:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=url,
                error_code=err_code,
                error_message=err_msg,
            )
        target = resolved

    if m := TIKTOK_VIDEO_RE.search(target):
        vid = m.group("id")
        kind_hint = m.group("kind")

        if chosen == "archive":
            if cache is None:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.TIKTOK,
                    query_or_url=url,
                    error_code=ErrorCode.UNSUPPORTED,
                    error_message="Archive cache chưa được cung cấp.",
                )
            archived = [
                it
                for it in cache.search_archive(
                    vid or target, limit=5, platform=Platform.TIKTOK.value
                )
                if it.id == vid or target.split("?")[0] in it.url
            ]
            if not archived:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.TIKTOK,
                    query_or_url=url,
                    error_code=ErrorCode.NO_RESULTS,
                    error_message="Không tìm thấy URL TikTok trong archive offline.",
                    coverage="archive",
                )
            return ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=url,
                items=archived[:1],
                strategy_used="sqlite_fts5_archive",
                coverage="archive",
            )

        if chosen in ("browser", "opencli"):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=url,
                error_code=ErrorCode.UNSUPPORTED,
                error_message="OpenCLI TikTok không hỗ trợ đọc trực tiếp single `/video/` hoặc `/photo/` URL.",
                hint="Dùng `tiktok_fetch_backend=auto|ytdlp` cho video hoặc cấu hình `tiktok_service_url`.",
            )

        if chosen == "service":
            if not ctx.config.tiktok_service_url:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.TIKTOK,
                    query_or_url=url,
                    error_code=ErrorCode.UNSUPPORTED,
                    error_message="Đã chọn `service` cho fetch TikTok nhưng chưa cấu hình `SUPER_CRAWL_TIKTOK_SERVICE_URL`.",
                )
            return await _fetch_video_via_service(ctx, target, vid)

        res = await fetch_tiktok_video_ytdlp(ctx, target, expected_id=vid, kind_hint=kind_hint)
        if res.ok or chosen == "ytdlp":
            return res

        # Optional dedicated service fallback when chosen == "auto"
        if ctx.config.tiktok_service_url:
            svc_res = await _fetch_video_via_service(ctx, target, vid)
            if svc_res.ok:
                return svc_res
            res.provider_errors.extend(svc_res.provider_errors)
        return res

    if m := TIKTOK_PROFILE_RE.search(target):
        return await fetch_tiktok_profile(
            ctx, m.group("user"), limit=limit, backend=chosen, cache=cache
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.TIKTOK,
        query_or_url=url,
        error_code=ErrorCode.UNSUPPORTED,
        error_message="URL TikTok không thuộc dạng /video/{id}, /photo/{id}, hoặc /@handle.",
    )


async def _fetch_video_via_service(ctx: AdapterContext, url: str, video_id: str) -> ScrapeResult:
    base = (ctx.config.tiktok_service_url or "").rstrip("/")
    headers: dict[str, str] = {"Accept": "application/json"}
    if ctx.config.tiktok_service_token:
        headers["Authorization"] = f"Bearer {ctx.config.tiktok_service_token}"
    flavor = (ctx.config.tiktok_service_flavor or "generic").lower().strip()
    endpoint = (
        f"{base}/api/v1/tiktok/web/fetch_one_video"
        if flavor == "evil0ctal_v5"
        else f"{base}/tiktok/video"
    )
    params = (
        {"aweme_id": video_id} if flavor == "evil0ctal_v5" else {"url": url, "aweme_id": video_id}
    )
    try:
        resp = await ctx.http.get(
            endpoint,
            headers=headers,
            params=params,
            impersonate=None,
            retries=0,
        )
        if resp.status_code != 200:
            code = (
                ErrorCode.RATE_LIMITED
                if resp.status_code == 429
                else ErrorCode.UPSTREAM_UNAVAILABLE
            )
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=url,
                error_code=code,
                error_message=f"tiktok_service HTTP {resp.status_code}",
                provider_errors=[
                    ProviderError(
                        provider="tiktok_service",
                        code=code,
                        message=f"HTTP {resp.status_code}",
                    )
                ],
            )
        from super_crawl.adapters.tiktok_browser import _normalize_opencli_item

        data = resp.json()
        if env_err := detect_error_envelope(data):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=url,
                error_code=env_err[0],
                error_message=env_err[1],
                provider_errors=[
                    ProviderError(provider="tiktok_service", code=env_err[0], message=env_err[1])
                ],
            )
        raw_item = (
            data.get("data")
            if isinstance(data, dict) and isinstance(data.get("data"), dict)
            else data
        )
        if isinstance(raw_item, dict) and isinstance(raw_item.get("aweme_detail"), dict):
            raw_item = raw_item["aweme_detail"]
        if isinstance(raw_item, dict) and (
            item := _normalize_opencli_item(raw_item, strategy="tiktok_service")
        ):
            return ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=url,
                items=[item],
                strategy_used="tiktok_service",
                coverage="direct",
            )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.TIKTOK,
        query_or_url=url,
        error_code=ErrorCode.PARSE_ERROR,
        error_message="tiktok_service trả dữ liệu không hợp lệ.",
    )


async def fetch_tiktok_profile(
    ctx: AdapterContext,
    handle: str,
    *,
    limit: int = 15,
    cursor: str | None = None,
    max_pages: int = 1,
    backend: str | None = None,
    cache: CacheStore | None = None,
) -> ScrapeResult:
    """Fetch public TikTok profile videos respecting backend precedence and honest cursor support."""
    del max_pages
    if cursor not in (None, ""):
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=f"https://www.tiktok.com/@{handle.lstrip('@').strip()}",
            error_code=ErrorCode.UNSUPPORTED,
            error_message="TikTok profile hiện chưa hỗ trợ phân trang --cursor (yt-dlp/OpenCLI chỉ lấy trang đầu).",
        )

    chosen, backend_err = _resolve_backend(backend, ctx.config.tiktok_fetch_backend, FETCH_BACKENDS)
    if chosen is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=f"https://www.tiktok.com/@{handle.lstrip('@').strip()}",
            error_code=ErrorCode.UNSUPPORTED,
            error_message=backend_err,
        )

    if chosen in ("browser", "opencli"):
        return await fetch_tiktok_profile_opencli(ctx, handle, limit=limit)
    if chosen == "ytdlp":
        return await fetch_tiktok_profile_ytdlp(ctx, handle, limit=limit)
    if chosen == "service":
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=f"https://www.tiktok.com/@{handle.lstrip('@').strip()}",
            error_code=ErrorCode.UNSUPPORTED,
            error_message="TikTok profile hiện dùng `ytdlp` hoặc `opencli`, chưa có adapter profile cho `service`.",
        )

    res = await fetch_tiktok_profile_ytdlp(ctx, handle, limit=limit)
    if res.ok:
        return res

    cli_res = await fetch_tiktok_profile_opencli(ctx, handle, limit=limit)
    if cli_res.ok:
        cli_res.provider_errors = res.provider_errors + cli_res.provider_errors
        cli_res.degraded = bool(cli_res.provider_errors)
        return cli_res

    combined_errors = res.provider_errors + cli_res.provider_errors
    return ScrapeResult(
        ok=False,
        platform=Platform.TIKTOK,
        query_or_url=f"https://www.tiktok.com/@{handle.lstrip('@').strip()}",
        error_code=res.error_code,
        error_message=res.error_message,
        provider_errors=combined_errors,
        degraded=bool(combined_errors),
        coverage="direct",
    )


def _dedup_tiktok_items(items: list[IntelItem]) -> list[IntelItem]:
    seen: set[str] = set()
    out: list[IntelItem] = []
    for item in items:
        key = item.id or item.url.split("?")[0]
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


async def _enrich_tiktok_items(
    ctx: AdapterContext,
    items: list[IntelItem],
    max_enrich: int,
) -> list[IntelItem]:
    if max_enrich <= 0 or not items:
        return items

    sem = asyncio.Semaphore(2)
    out = list(items)

    async def _enrich_one(idx: int, item: IntelItem) -> tuple[int, IntelItem]:
        m = TIKTOK_VIDEO_RE.search(item.url)
        if not m:
            return idx, item
        needs_enrich = (
            item.kind == "search_hit"
            or bool(item.extra.get("caption_truncated"))
            or item.published_at is None
        )
        if not needs_enrich:
            return idx, item
        async with sem:
            res = await fetch_tiktok_video_ytdlp(
                ctx,
                item.url,
                expected_id=m.group("id"),
                kind_hint=m.group("kind"),
            )
            if res.ok and res.items:
                full = res.items[0]
                full.strategy_used = f"{item.strategy_used}+yt_dlp_enrich"
                return idx, full
        return idx, item

    tasks = [_enrich_one(i, it) for i, it in enumerate(out[:max_enrich])]
    for idx, enriched in await asyncio.gather(*tasks):
        out[idx] = enriched
    return out


async def _search_via_service(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int,
    cursor: str | None,
) -> ScrapeResult:
    base = (ctx.config.tiktok_service_url or "").rstrip("/")
    headers: dict[str, str] = {"Accept": "application/json"}
    if ctx.config.tiktok_service_token:
        headers["Authorization"] = f"Bearer {ctx.config.tiktok_service_token}"
    flavor = (ctx.config.tiktok_service_flavor or "generic").lower().strip()
    endpoint = (
        f"{base}/api/v1/tiktok/web/fetch_search_video"
        if flavor == "evil0ctal_v5"
        else f"{base}/tiktok/search"
    )
    params: dict[str, Any] = {"keyword": query, "count": limit}
    if cursor:
        params["cursor" if flavor != "evil0ctal_v5" else "offset"] = cursor
    try:
        resp = await ctx.http.get(
            endpoint,
            headers=headers,
            params=params,
            impersonate=None,
            retries=0,
        )
        if resp.status_code == 429:
            ra = (
                int(resp.headers["retry-after"])
                if resp.headers.get("retry-after", "").isdigit()
                else None
            )
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.RATE_LIMITED,
                error_message="tiktok_service returned HTTP 429",
                provider_errors=[
                    ProviderError(
                        provider="tiktok_service",
                        code=ErrorCode.RATE_LIMITED,
                        message="HTTP 429",
                        retry_after=ra,
                    )
                ],
            )
        if resp.status_code != 200:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                error_message=f"tiktok_service returned HTTP {resp.status_code}",
                provider_errors=[
                    ProviderError(
                        provider="tiktok_service",
                        code=ErrorCode.UPSTREAM_UNAVAILABLE,
                        message=f"HTTP {resp.status_code}",
                    )
                ],
            )
        from super_crawl.adapters.tiktok_browser import parse_opencli_search_json

        items, next_cursor = parse_opencli_search_json(resp.text, strategy="tiktok_service")
        if not items:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.NO_RESULTS,
                error_message="tiktok_service returned no items.",
                strategy_used="tiktok_service",
            )
        return ScrapeResult(
            ok=True,
            platform=Platform.TIKTOK,
            query_or_url=query,
            items=items[:limit],
            strategy_used="tiktok_service",
            coverage="global",
            next_cursor=next_cursor,
        )
    except UpstreamPayloadError as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=exc.code,
            error_message=exc.message,
            provider_errors=[
                ProviderError(provider="tiktok_service", code=exc.code, message=exc.message)
            ],
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
            provider_errors=[
                ProviderError(
                    provider="tiktok_service", code=ErrorCode.NETWORK_ERROR, message=str(exc)
                )
            ],
        )


async def search_tiktok(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    sort: str = "latest",
    since: str | None = None,
    until: str | None = None,
    timezone: str = "Asia/Ho_Chi_Minh",
    backend: str | None = None,
    cursor: str | None = None,
    max_pages: int = 1,
    cache: CacheStore | None = None,
) -> ScrapeResult:
    """Search TikTok videos via configured backend (explicit override > config > auto)."""
    from super_crawl.adapters.gnews import (
        decode_google_news_url,
        google_news_rss_query,
        is_google_news_article_url,
    )
    from super_crawl.adapters.search import ddg_search, searxng_search

    chosen, backend_err = _resolve_backend(
        backend, ctx.config.tiktok_search_backend, SEARCH_BACKENDS
    )
    if chosen is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=backend_err,
        )

    since_dt, until_dt = resolve_time_window(since, until, timezone)
    errors: list[ProviderError] = []

    has_cursor = cursor not in (None, "")
    if ctx.config.tiktok_browser_stateful and chosen in ("auto", "browser", "opencli"):
        from super_crawl.adapters.tiktok_browser import get_opencli_bridge_info
        from super_crawl.browser_flow import collect

        bridge = await get_opencli_bridge_info(ctx)
        if (
            bridge.get("bridge_connected")
            or (cursor and cursor.startswith("os1_"))
            or (has_cursor and not ctx.config.tiktok_service_url)
        ):
            result = await collect(
                ctx, "search", query, limit=limit, cursor=cursor, max_pages=max_pages
            )
            if (
                not has_cursor
                and not result.ok
                and result.error_code == ErrorCode.UNSUPPORTED
                and chosen == "auto"
            ):
                errors.extend(
                    result.provider_errors
                    or [
                        ProviderError(
                            provider="chrome_bridge_stateful",
                            code=result.error_code,
                            message=result.error_message or "stateful bridge unsupported",
                        )
                    ]
                )
            else:
                result.items, missing = filter_items_by_window(result.items, since_dt, until_dt)
                result.skipped_unverified_time = missing
                result.ok = bool(result.items)
                if not result.items and result.error_code == ErrorCode.NONE:
                    result.error_code = ErrorCode.NO_RESULTS
                return result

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

    def _record(prov: str, res: ScrapeResult) -> None:
        if cache is None:
            return
        if res.ok or res.error_code == ErrorCode.NO_RESULTS:
            cache.record_provider_success(prov)
        elif res.error_code == ErrorCode.UNSUPPORTED and "extensionConnected=false" in (
            res.error_message or ""
        ):
            cache.record_provider_failure(
                prov,
                ErrorCode.UNSUPPORTED,
                res.error_message or "",
                retry_after_seconds=60,
            )
        elif res.error_code in (
            ErrorCode.RATE_LIMITED,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            ErrorCode.SESSION_EXPIRED,
        ):
            ra = res.provider_errors[0].retry_after if res.provider_errors else None
            cache.record_provider_failure(prov, res.error_code, res.error_message or "", ra)

    def _finalize(
        items: list[IntelItem],
        strategy: str,
        *,
        degraded: bool,
        incomplete: bool = False,
        coverage: str = "global",
        next_cursor: str | None = None,
    ) -> ScrapeResult:
        deduped = _dedup_tiktok_items(items)
        filtered, missing_ts = filter_items_by_window(deduped, since_dt, until_dt)
        if not filtered:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.NO_RESULTS,
                error_message="Không có video TikTok nào khớp trong khoảng thời gian đã chọn."
                if (since_dt or until_dt)
                else "Không tìm thấy video TikTok nào khớp truy vấn.",
                strategy_used=strategy,
                coverage=coverage,
                degraded=degraded,
                incomplete=incomplete,
                next_cursor=next_cursor,
                provider_errors=errors,
                skipped_unverified_time=missing_ts,
            )
        return ScrapeResult(
            ok=True,
            platform=Platform.TIKTOK,
            query_or_url=query,
            items=filtered[:limit],
            strategy_used=strategy,
            coverage=coverage,
            degraded=degraded,
            incomplete=incomplete,
            next_cursor=next_cursor,
            provider_errors=errors,
            skipped_unverified_time=missing_ts,
        )

    if chosen == "archive":
        if cache is None:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.UNSUPPORTED,
                error_message="Archive cache chưa được khởi tạo.",
                coverage="archive",
            )
        arch_items = cache.search_archive(query, limit=limit, platform=Platform.TIKTOK.value)
        return _finalize(arch_items, "sqlite_fts5_archive", degraded=False, coverage="archive")

    if chosen in ("browser", "opencli") and cursor not in (None, ""):
        return await search_tiktok_opencli(ctx, query, limit=limit, cursor=cursor)

    # 1. OpenCLI Chrome Bridge (native TikTok search with optional pagination & yt-dlp enrich)
    if chosen in ("auto", "browser", "opencli") and _can_run("opencli_tiktok"):
        all_cli_items: list[IntelItem] = []
        cur = cursor
        pages_limit = max(1, min(max_pages, ctx.config.tiktok_max_pages))
        incomplete = False
        saw_incomplete = False
        saw_degraded = False
        last_strategy = "opencli_tiktok"
        last_coverage = "global"
        saw_clean_empty = False

        for page_idx in range(pages_limit):
            page_res = await search_tiktok_opencli(ctx, query, limit=limit, cursor=cur)
            _record("opencli_tiktok", page_res)
            if page_res.ok:
                all_cli_items.extend(page_res.items)
                if page_res.provider_errors:
                    errors.extend(page_res.provider_errors)
                if page_res.strategy_used:
                    last_strategy = page_res.strategy_used
                if page_res.coverage:
                    last_coverage = page_res.coverage
                saw_incomplete = saw_incomplete or page_res.incomplete
                saw_degraded = saw_degraded or page_res.degraded
                cur = page_res.next_cursor
                if not cur or len(_dedup_tiktok_items(all_cli_items)) >= limit:
                    break
            else:
                errors.extend(page_res.provider_errors)
                if page_idx > 0 and all_cli_items:
                    incomplete = True
                elif page_res.error_code == ErrorCode.NO_RESULTS:
                    saw_clean_empty = True
                break

        if all_cli_items:
            enriched = await _enrich_tiktok_items(
                ctx, _dedup_tiktok_items(all_cli_items), ctx.config.tiktok_enrich_top
            )
            return _finalize(
                enriched,
                last_strategy,
                degraded=incomplete or saw_incomplete or saw_degraded,
                coverage=last_coverage,
                incomplete=incomplete or saw_incomplete,
                next_cursor=cur,
            )
        if saw_clean_empty or chosen in ("browser", "opencli"):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.NO_RESULTS
                if saw_clean_empty
                else (errors[-1].code if errors else ErrorCode.UNSUPPORTED),
                error_message=(
                    "OpenCLI search thành công nhưng không có kết quả."
                    if saw_clean_empty
                    else (errors[-1].message if errors else "OpenCLI TikTok search không khả dụng.")
                ),
                provider_errors=errors,
                coverage="global",
                degraded=bool(errors),
            )

    # 2. Optional external TikTok service
    if (
        chosen in ("auto", "service")
        and ctx.config.tiktok_service_url
        and _can_run("tiktok_service")
    ):
        all_svc_items: list[IntelItem] = []
        cur_svc = cursor
        svc_pages_limit = max(1, min(max_pages, ctx.config.tiktok_max_pages))
        svc_incomplete = False
        svc_last_err: ScrapeResult | None = None

        for page_idx in range(svc_pages_limit):
            svc_res = await _search_via_service(ctx, query, limit=limit, cursor=cur_svc)
            _record("tiktok_service", svc_res)
            if svc_res.ok:
                all_svc_items.extend(svc_res.items)
                cur_svc = svc_res.next_cursor
                if not cur_svc or len(_dedup_tiktok_items(all_svc_items)) >= limit:
                    break
            else:
                svc_last_err = svc_res
                errors.extend(svc_res.provider_errors)
                if page_idx > 0 and all_svc_items:
                    svc_incomplete = True
                break

        if all_svc_items:
            enriched = await _enrich_tiktok_items(
                ctx, _dedup_tiktok_items(all_svc_items), ctx.config.tiktok_enrich_top
            )
            return _finalize(
                enriched,
                "tiktok_service",
                degraded=svc_incomplete or bool(errors),
                incomplete=svc_incomplete,
                next_cursor=cur_svc,
            )
        if chosen == "service" and svc_last_err is not None:
            return svc_last_err

    # 3. Degraded Web Index fallback (SearXNG -> Google News site:tiktok.com -> DDG site:tiktok.com)
    web_errors: list[ProviderError] = []
    web_executed_clean = False
    if chosen in ("auto", "web"):
        web_items: list[IntelItem] = []
        strategy = "web_index_tiktok"

        if ctx.config.searxng_url:
            sx = await searxng_search(
                ctx, f"site:tiktok.com {query}", limit=min(max(limit * 2, 10), 20)
            )
            if sx:
                for it in sx:
                    it.platform = Platform.TIKTOK
                    it.kind = "search_hit"
                    it.strategy_used = "searxng_site_tiktok"
                web_items = sx
                strategy = "searxng_site_tiktok"

        if not web_items:
            # Never rewrite Vietnamese queries into English; filter relevance BEFORE decoding wrappers
            gn = await google_news_rss_query(
                ctx,
                f"site:tiktok.com {query}",
                limit=min(max(limit * 3, 12), 18),
                decode_urls=False,
                platform=Platform.TIKTOK,
                strategy="gnews_site_tiktok",
                errors_out=web_errors,
            )
            if gn:
                for it in gn:
                    it.kind = "search_hit"
                web_items = gn
                strategy = "gnews_site_tiktok"

        if not web_items:
            ddg = await ddg_search(
                f"site:tiktok.com {query}",
                limit=min(max(limit * 2, 10), 20),
                platform=Platform.TIKTOK,
                strategy="ddg_site_tiktok",
            )
            if ddg:
                web_items = ddg
                strategy = "ddg_site_tiktok"

        errors.extend(web_errors)
        web_executed_clean = not web_errors or bool(web_items)

        if web_items:
            # Relevance filter & ranking (reject off-topic items when relevant hits exist)
            scored: list[tuple[int, int, IntelItem]] = []
            for idx, it in enumerate(web_items):
                hits_cnt, total_toks = _relevance_score(query, it.title, it.text, it.tags)
                scored.append((hits_cnt, -idx, it))
            min_required = 2 if (web_items and _relevance_score(query, "", "")[1] >= 2) else 1
            relevant = [entry for entry in scored if entry[0] >= min_required]
            if not relevant:
                relevant = [entry for entry in scored if entry[0] >= 1]
            if relevant:
                relevant.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
                candidates = [entry[2] for entry in relevant[: min(max(limit * 2, 8), 12)]]
            else:
                candidates = []

            if candidates:
                # Decode Google News wrappers + resolve TikTok shortlinks BEFORE yt-dlp enrichment
                dec_sem = asyncio.Semaphore(3)

                async def _resolve_candidate(item: IntelItem) -> IntelItem:
                    if is_google_news_article_url(item.url):
                        async with dec_sem:
                            decoded = await decode_google_news_url(ctx, item.url)
                        if decoded != item.url:
                            item.extra["wrapper_url"] = item.url
                            item.url = decoded.split("?")[0] if is_tiktok_url(decoded) else decoded
                    if is_tiktok_shortlink(item.url):
                        resolved, _, _ = await resolve_tiktok_shortlink(ctx, item.url)
                        if resolved:
                            item.url = resolved
                    return item

                resolved_candidates = list(
                    await asyncio.gather(*(_resolve_candidate(c) for c in candidates))
                )
                enrich_cap = min(max(int(ctx.config.tiktok_enrich_top), limit), 8)
                enriched = await _enrich_tiktok_items(ctx, resolved_candidates, enrich_cap)

                resolved_videos: list[IntelItem] = []
                partial_refs: list[IntelItem] = []
                for it in enriched:
                    if TIKTOK_VIDEO_RE.search(it.url) and it.kind in ("video", "photo") and it.id:
                        resolved_videos.append(it)
                    else:
                        # Mark unresolved/wrapper results honestly as partial references; never trust RSS date as TikTok video time
                        it.kind = "reference"
                        if it.author and it.author.name == "TikTok" and not it.author.handle:
                            it.author = None
                        if it.published_at:
                            it.extra["feed_published_at"] = it.published_at
                            it.published_at = None
                        it.extra["completeness"] = "partial"
                        it.extra["unresolved_wrapper"] = is_google_news_article_url(it.url)
                        it.extra["missing_fields"] = [
                            "canonical_url",
                            "id",
                            "author",
                            "published_at",
                            "metrics",
                        ]
                        partial_refs.append(it)

                ordered = resolved_videos + partial_refs
                if ordered:
                    has_partial = any(
                        it.kind == "reference" or it.extra.get("completeness") == "partial"
                        for it in ordered[:limit]
                    )
                    cov = "web_index_partial" if has_partial else "web_index"
                    return _finalize(
                        ordered,
                        strategy,
                        degraded=True,
                        incomplete=has_partial,
                        coverage=cov,
                    )

    final_err_code = (
        web_errors[-1].code
        if web_errors
        else (ErrorCode.NO_RESULTS if (web_executed_clean or not errors) else errors[-1].code)
    )
    final_err_msg = (
        web_errors[-1].message
        if web_errors
        else (
            "Không tìm thấy kết quả TikTok công khai qua chỉ mục web."
            if (web_executed_clean or not errors)
            else "Các backend tìm kiếm TikTok đều không khả dụng hoặc chưa kết nối OpenCLI/Bridge."
        )
    )
    return ScrapeResult(
        ok=False,
        platform=Platform.TIKTOK,
        query_or_url=query,
        error_code=final_err_code,
        error_message=final_err_msg,
        hint="Kết nối Chrome Bridge extension đã đăng nhập TikTok để tìm native keyword, hoặc dùng `super-crawl profile tiktok <handle>`.",
        provider_errors=errors,
        degraded=bool(errors),
        coverage="global",
    )


async def fetch_tiktok_comments_by_url(
    ctx: AdapterContext,
    url: str,
    *,
    limit: int = 20,
    cursor: str | None = None,
    include_replies: bool = False,
    max_pages: int = 3,
) -> ScrapeResult:
    """Resolve TikTok URL/shortlink and read comments via configured comments backend."""
    if not is_tiktok_url(url):
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="URL không thuộc domain TikTok hợp lệ.",
        )

    target = url
    if is_tiktok_shortlink(url):
        resolved, err_code, err_msg = await resolve_tiktok_shortlink(ctx, url)
        if not resolved:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=url,
                error_code=err_code,
                error_message=err_msg,
            )
        target = resolved

    m = TIKTOK_VIDEO_RE.search(target)
    if not m:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="Cần URL TikTok dạng /video/{id} hoặc /photo/{id} để đọc bình luận.",
        )
    target_clean = target.split("#", 1)[0].split("?", 1)[0].strip().rstrip("/") or target
    has_cursor = cursor not in (None, "")
    has_explicit_api_backend = bool(
        ctx.config.tiktok_service_url
        or ctx.config.tiktok_ms_token
        or ctx.config.tiktok_storage_state_path
    )
    if ctx.config.tiktok_browser_stateful and not has_explicit_api_backend:
        from super_crawl.adapters.tiktok_browser import get_opencli_bridge_info
        from super_crawl.browser_flow import collect

        bridge = await get_opencli_bridge_info(ctx)
        if bridge.get("bridge_connected") or has_cursor:
            stateful_res = await collect(
                ctx,
                "comments",
                target_clean,
                limit=limit,
                cursor=cursor,
                include_replies=include_replies,
                max_pages=max_pages,
            )
            if (
                stateful_res.ok
                or stateful_res.error_code != ErrorCode.UNSUPPORTED
                or include_replies
                or has_cursor
            ):
                return stateful_res
    if include_replies:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_clean,
            error_code=ErrorCode.UNSUPPORTED,
            incomplete=True,
            error_message="include_replies requires the stateful Chrome Bridge backend",
        )
    return await fetch_tiktok_comments(ctx, m.group("id"), target_clean, limit=limit, cursor=cursor)
