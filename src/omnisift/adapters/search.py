"""Multi-source zero-login search engine preserving per-provider errors and time-window filters."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ddgs import DDGS

from omnisift.adapters.base import AdapterContext
from omnisift.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ProviderError,
    ScrapeResult,
)
from omnisift.timefilter import filter_items_by_window, resolve_time_window

if TYPE_CHECKING:
    from omnisift.cache import CacheStore


def _ddg_sync(query: str, max_results: int) -> list[dict]:
    for backend in ("auto", "bing", "brave"):
        try:
            with DDGS() as ddgs:
                rows = list(ddgs.text(query, max_results=max_results, backend=backend))
            if rows:
                return rows
        except Exception:
            continue
    return []


async def ddg_search(
    query: str,
    limit: int = 10,
    platform: Platform = Platform.SEARCH,
    strategy: str = "duckduckgo",
) -> list[IntelItem]:
    """Run multi-backend web search via ddgs asynchronously with an 8s guard timeout."""
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(_ddg_sync, query, limit), timeout=8.0)
    except Exception:
        return []
    items: list[IntelItem] = []
    for row in rows[:limit]:
        url = str(row.get("href") or row.get("url") or "")
        if not url:
            continue
        items.append(
            IntelItem(
                platform=platform,
                kind="search_hit",
                url=url,
                title=str(row.get("title") or "") or None,
                text=str(row.get("body") or row.get("snippet") or ""),
                strategy_used=strategy,
            )
        )
    return items


async def google_news_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search Google News RSS feed and decode wrapper links without API keys or login."""
    from omnisift.adapters.gnews import google_news_rss_query

    return await google_news_rss_query(
        ctx,
        query,
        limit=limit,
        decode_urls=True,
        platform=Platform.RSS,
        strategy="google_news_rss",
    )


async def hackernews_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search HackerNews stories via Algolia's open public API without login."""
    try:
        resp = await ctx.http.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": query, "hitsPerPage": limit, "tags": "story"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        hits = resp.json().get("hits") or []
        items: list[IntelItem] = []
        for hit in hits[:limit]:
            obj_id = str(hit.get("objectID") or "")
            hn_url = f"https://news.ycombinator.com/item?id={obj_id}" if obj_id else ""
            target_url = str(hit.get("url") or hn_url)
            if not target_url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.WEB,
                    kind="search_hit",
                    id=obj_id or None,
                    url=target_url,
                    title=hit.get("title"),
                    text=str(hit.get("story_text") or f"HN discussion: {hn_url}"),
                    author=AuthorInfo(handle=hit.get("author")),
                    published_at=hit.get("created_at"),
                    metrics=MetricsInfo(
                        likes=hit.get("points"),
                        replies=hit.get("num_comments"),
                    ),
                    strategy_used="hn_algolia",
                )
            )
        return items
    except Exception:
        return []


async def github_search(
    ctx: AdapterContext,
    query: str,
    limit: int = 10,
) -> list[IntelItem]:
    """Search public GitHub repositories without login."""
    try:
        resp = await ctx.http.get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "per_page": limit},
            headers={"Accept": "application/vnd.github+json", "User-Agent": "omnisift/0.3"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        repos = resp.json().get("items") or []
        items: list[IntelItem] = []
        for repo in repos[:limit]:
            url = str(repo.get("html_url") or "")
            if not url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.GITHUB,
                    kind="repo",
                    id=str(repo.get("id") or "") or None,
                    url=url,
                    title=repo.get("full_name"),
                    text=str(repo.get("description") or ""),
                    author=AuthorInfo(handle=(repo.get("owner") or {}).get("login")),
                    published_at=repo.get("pushed_at"),
                    metrics=MetricsInfo(likes=repo.get("stargazers_count")),
                    tags=list(repo.get("topics") or [])[:5],
                    strategy_used="github_public_api",
                )
            )
        return items
    except Exception:
        return []


async def searxng_search(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 10,
    categories: str = "general",
) -> list[IntelItem]:
    """Query user's self-hosted SearXNG JSON API if OMNISIFT_SEARXNG_URL is configured."""
    if not ctx.config.searxng_url:
        return []
    base = ctx.config.searxng_url.rstrip("/")
    try:
        resp = await ctx.http.get(
            f"{base}/search",
            params={"q": query, "format": "json", "categories": categories},
            impersonate=None,
            retries=1,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("results") or []
        items: list[IntelItem] = []
        for row in results[:limit]:
            url = str(row.get("url") or "")
            if not url:
                continue
            items.append(
                IntelItem(
                    platform=Platform.SEARCH,
                    kind="search_hit",
                    url=url,
                    title=row.get("title"),
                    text=str(row.get("content") or ""),
                    published_at=row.get("publishedDate"),
                    strategy_used="searxng_json",
                    extra={"engines": row.get("engines", [])},
                )
            )
        return items
    except Exception:
        return []


def _errors_from_result(source: str, res: ScrapeResult) -> list[ProviderError]:
    if res.provider_errors:
        return list(res.provider_errors)
    if not res.ok and res.error_code != ErrorCode.NO_RESULTS:
        return [
            ProviderError(
                provider=source,
                code=res.error_code,
                message=res.error_message or f"{source} failed",
            )
        ]
    return []


async def multi_search(
    ctx: AdapterContext,
    query: str,
    sources: list[str] | None = None,
    limit_per_source: int = 8,
    *,
    sort: str = "latest",
    since: str | None = None,
    until: str | None = None,
    timezone: str = "Asia/Ho_Chi_Minh",
    backend: str | None = None,
    cursor: str | None = None,
    max_pages: int = 1,
    cache: CacheStore | None = None,
) -> ScrapeResult:
    """Fan out search concurrently across chosen sources, preserving provider errors and time filters."""
    from omnisift.adapters.bilibili import search_bilibili
    from omnisift.adapters.bluesky import search_bluesky
    from omnisift.adapters.facebook import search_facebook
    from omnisift.adapters.instagram import search_instagram
    from omnisift.adapters.knowledge import search_arxiv, search_mastodon, search_wikipedia
    from omnisift.adapters.linkedin import search_linkedin
    from omnisift.adapters.newsletters import search_medium, search_substack
    from omnisift.adapters.reddit import search_reddit
    from omnisift.adapters.tech_community import (
        search_devto,
        search_huggingface,
        search_lemmy,
        search_lobsters,
        search_packages,
        search_podcasts,
        search_stackoverflow,
    )
    from omnisift.adapters.threads import search_threads
    from omnisift.adapters.tiktok import search_tiktok
    from omnisift.adapters.x_twitter import search_x

    raw_chosen = [
        s.lower().strip() for s in (sources or ["web", "news", "hn", "x", "reddit", "bluesky"])
    ]
    if "all" in raw_chosen:
        raw_chosen = [
            "web",
            "news",
            "hn",
            "github",
            "wikipedia",
            "arxiv",
            "huggingface",
            "devto",
            "stackoverflow",
            "lobsters",
            "lemmy",
            "podcasts",
            "packages",
            "substack",
            "threads",
            "x",
            "facebook",
            "reddit",
            "bluesky",
            "telegram",
            "youtube",
            "tiktok",
        ]
    chosen = list(dict.fromkeys(raw_chosen))

    source_meta: dict[str, dict[str, object]] = {}

    async def _run_source(src: str) -> tuple[list[IntelItem], list[ProviderError], bool]:
        """Return (items, provider_errors, executed_cleanly)."""
        if src == "tiktok":
            res = await search_tiktok(
                ctx,
                query,
                limit=limit_per_source,
                sort=sort,
                since=since,
                until=until,
                timezone=timezone,
                backend=backend,
                cursor=cursor,
                max_pages=max_pages,
                cache=cache,
            )
            source_meta[src] = {
                "coverage": res.coverage,
                "incomplete": res.incomplete,
                "next_cursor": res.next_cursor,
                "error_code": res.error_code,
                "progress": res.progress,
            }
            return (
                res.items,
                _errors_from_result("tiktok", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "x":
            res = await search_x(
                ctx,
                query,
                limit=limit_per_source,
                sort=sort,
                since=since,
                until=until,
                timezone=timezone,
                backend=backend,
                cache=cache,
            )
            source_meta[src] = {
                "coverage": res.coverage,
                "incomplete": res.incomplete,
                "next_cursor": res.next_cursor,
                "error_code": res.error_code,
            }
            return (
                res.items,
                _errors_from_result("x", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "facebook":
            res = await search_facebook(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("facebook", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "reddit":
            res = await search_reddit(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("reddit", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "bluesky":
            res = await search_bluesky(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("bluesky", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "threads":
            res = await search_threads(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("threads", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "instagram":
            res = await search_instagram(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("instagram", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "substack":
            res = await search_substack(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("substack", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "medium":
            res = await search_medium(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("medium", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "linkedin":
            res = await search_linkedin(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("linkedin", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "bilibili":
            res = await search_bilibili(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("bilibili", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "huggingface":
            res = await search_huggingface(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("huggingface", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "devto":
            res = await search_devto(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("devto", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "stackoverflow":
            res = await search_stackoverflow(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("stackoverflow", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "lobsters":
            res = await search_lobsters(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("lobsters", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "lemmy":
            res = await search_lemmy(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("lemmy", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "podcasts":
            res = await search_podcasts(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("podcasts", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "packages":
            res = await search_packages(ctx, query, limit=limit_per_source)
            return (
                res.items,
                _errors_from_result("packages", res),
                res.ok or res.error_code == ErrorCode.NO_RESULTS,
            )
        if src == "news":
            return await google_news_search(ctx, query, limit=limit_per_source), [], True
        if src == "hn":
            return await hackernews_search(ctx, query, limit=limit_per_source), [], True
        if src == "github":
            return await github_search(ctx, query, limit=limit_per_source), [], True
        if src == "wikipedia":
            return await search_wikipedia(ctx, query, limit=limit_per_source), [], True
        if src == "arxiv":
            return await search_arxiv(ctx, query, limit=limit_per_source), [], True
        if src == "mastodon":
            return await search_mastodon(ctx, query, limit=limit_per_source), [], True
        if src == "telegram":
            return (
                await ddg_search(
                    f"site:t.me {query}",
                    limit=limit_per_source,
                    platform=Platform.TELEGRAM,
                    strategy="ddg_site_telegram",
                ),
                [],
                True,
            )
        if src == "youtube":
            return (
                await ddg_search(
                    f"site:youtube.com {query}",
                    limit=limit_per_source,
                    platform=Platform.YOUTUBE,
                    strategy="ddg_site_youtube",
                ),
                [],
                True,
            )
        sx = await searxng_search(ctx, query, limit=limit_per_source)
        if sx:
            return sx, [], True
        return await ddg_search(query, limit=limit_per_source, platform=Platform.WEB), [], True

    batches = await asyncio.gather(*(_run_source(s) for s in chosen), return_exceptions=True)
    merged: list[IntelItem] = []
    seen_urls: set[str] = set()
    used_strategies: list[str] = []
    all_errors: list[ProviderError] = []
    any_clean = False

    for src, batch in zip(chosen, batches, strict=True):
        if isinstance(batch, BaseException):
            all_errors.append(
                ProviderError(provider=src, code=ErrorCode.NETWORK_ERROR, message=str(batch))
            )
            continue
        items, errs, clean = batch
        all_errors.extend(errs)
        if clean:
            any_clean = True
        for item in items:
            if item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            merged.append(item)
            if item.strategy_used not in used_strategies:
                used_strategies.append(item.strategy_used)

    since_dt, until_dt = resolve_time_window(since, until, timezone)
    filtered, missing_ts = filter_items_by_window(merged, since_dt, until_dt)

    single_meta = source_meta.get(chosen[0], {}) if len(chosen) == 1 else {}
    raw_progress = single_meta.get("progress")
    single_progress = raw_progress if isinstance(raw_progress, dict) else {}
    cov = str(single_meta.get("coverage") or "global")
    next_cur_raw = single_meta.get("next_cursor")
    next_cur = str(next_cur_raw) if isinstance(next_cur_raw, str) and next_cur_raw else None
    is_incomplete = any(bool(m.get("incomplete")) for m in source_meta.values()) or any(
        it.kind == "reference" or it.extra.get("completeness") == "partial" for it in filtered
    )

    if not filtered:
        err_code = ErrorCode.NO_RESULTS if any_clean else ErrorCode.UPSTREAM_UNAVAILABLE
        if (
            not any_clean
            and len(chosen) == 1
            and single_meta.get("error_code")
            in (ErrorCode.UNSUPPORTED, ErrorCode.CAPTCHA_REQUIRED, ErrorCode.AUTH_WALL)
        ):
            err_code = ErrorCode(str(single_meta["error_code"]))
        elif not any_clean and any(e.code == ErrorCode.CAPTCHA_REQUIRED for e in all_errors):
            err_code = ErrorCode.CAPTCHA_REQUIRED
        elif not any_clean and any(e.code == ErrorCode.AUTH_WALL for e in all_errors):
            err_code = ErrorCode.AUTH_WALL
        elif not any_clean and any(e.code == ErrorCode.RATE_LIMITED for e in all_errors):
            err_code = ErrorCode.RATE_LIMITED
        elif not any_clean and any(e.code == ErrorCode.SESSION_EXPIRED for e in all_errors):
            err_code = ErrorCode.SESSION_EXPIRED

        specific_msg = (
            all_errors[0].message
            if (
                len(chosen) == 1
                and all_errors
                and all_errors[0].message
                and err_code
                in (ErrorCode.UNSUPPORTED, ErrorCode.CAPTCHA_REQUIRED, ErrorCode.AUTH_WALL)
            )
            else None
        )
        return ScrapeResult(
            ok=False,
            platform=Platform.SEARCH,
            query_or_url=query,
            error_code=err_code,
            error_message=(
                "Các nguồn tìm kiếm thực thi xong nhưng không có kết quả khớp."
                if err_code == ErrorCode.NO_RESULTS
                else (specific_msg or "Các nguồn tìm kiếm đều gặp lỗi hoặc bị giới hạn.")
            ),
            provider_errors=all_errors,
            degraded=bool(all_errors),
            incomplete=is_incomplete,
            coverage=cov,
            skipped_unverified_time=missing_ts,
            next_cursor=next_cur,
            progress=single_progress,
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.SEARCH,
        query_or_url=query,
        items=filtered,
        strategy_used=", ".join(used_strategies),
        provider_errors=all_errors,
        degraded=bool(all_errors),
        incomplete=is_incomplete,
        coverage=cov,
        next_cursor=next_cur,
        progress=single_progress,
        skipped_unverified_time=missing_ts,
    )
