"""Optional authenticated & Official X API backends (read-only, strictly isolated credentials).

Supports:
1. jackwener/twitter-cli via subprocess argv + --json (never shell=True)
2. vladkens/twscrape via optional lazy import
3. Official X API v2 (/2/tweets/search/recent) via SUPER_CRAWL_X_BEARER_TOKEN
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime
from typing import Any

from super_crawl.adapters.base import AdapterContext
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MediaItem,
    MetricsInfo,
    Platform,
    ProviderError,
    ScrapeResult,
)

SESSION_ERR_MARKERS = (
    "401",
    "403",
    "unauthorized",
    "expired",
    "invalid cookie",
    "auth_token",
    "suspended",
    "locked",
    "login required",
)


def _is_session_error(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in SESSION_ERR_MARKERS)


def _parse_twitter_cli_item(raw: dict[str, Any]) -> IntelItem | None:
    tid = str(raw.get("id") or raw.get("rest_id") or "")
    author_obj = raw.get("author") or raw.get("user") or {}
    handle = (
        author_obj.get("screenName") or author_obj.get("screen_name") or author_obj.get("username")
    )
    name = author_obj.get("name")
    url = str(raw.get("url") or "")
    if not url and handle and tid:
        url = f"https://x.com/{handle}/status/{tid}"
    elif not url and tid:
        url = f"https://x.com/i/status/{tid}"
    if not url:
        return None

    media: list[MediaItem] = []
    for m in raw.get("media") or []:
        if isinstance(m, dict) and m.get("url"):
            media.append(MediaItem(kind=str(m.get("type") or "media"), url=str(m["url"])))

    metrics_obj = raw.get("metrics") or {}
    return IntelItem(
        platform=Platform.X,
        kind="post",
        id=tid or None,
        url=url,
        text=str(raw.get("text") or raw.get("full_text") or ""),
        author=AuthorInfo(
            name=name,
            handle=handle,
            url=f"https://x.com/{handle}" if handle else None,
        ),
        published_at=raw.get("createdAt") or raw.get("created_at"),
        metrics=MetricsInfo(
            likes=metrics_obj.get("likes", raw.get("likeCount")),
            reposts=metrics_obj.get("retweets", raw.get("retweetCount")),
            replies=metrics_obj.get("replies", raw.get("replyCount")),
            views=metrics_obj.get("views", raw.get("viewCount")),
            bookmarks=metrics_obj.get("bookmarks", raw.get("bookmarkCount")),
        ),
        media=media,
        strategy_used="twitter_cli",
    )


def parse_twitter_cli_json(stdout_text: str) -> list[IntelItem]:
    """Parse JSON output from `twitter search ... --json` or `twitter tweet ... --json`."""
    payload = json.loads(stdout_text)
    rows: list[Any]
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            rows = payload["data"]
        elif isinstance(payload.get("data"), dict):
            rows = [payload["data"]]
        elif isinstance(payload.get("tweets"), list):
            rows = payload["tweets"]
        else:
            rows = [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        return []

    items: list[IntelItem] = []
    for row in rows:
        if isinstance(row, dict) and (item := _parse_twitter_cli_item(row)):
            items.append(item)
    return items


async def search_x_twitter_cli(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    sort: str = "latest",
    since: str | None = None,
    until: str | None = None,
) -> ScrapeResult:
    """Search X via `jackwener/twitter-cli` subprocess argv + JSON output (read-only)."""
    bin_path = shutil.which(ctx.config.twitter_cli_bin)
    if not bin_path:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=f"Chưa tìm thấy `{ctx.config.twitter_cli_bin}` trên máy.",
            hint="Cài đặt qua `uv tool install twitter-cli` và cấu hình TWITTER_AUTH_TOKEN + TWITTER_CT0.",
            provider_errors=[
                ProviderError(
                    provider="twitter_cli",
                    code=ErrorCode.UNSUPPORTED,
                    message=f"Binary `{ctx.config.twitter_cli_bin}` not installed.",
                )
            ],
        )

    effective_query = query.strip()
    if since and len(since.strip()) == 10 and "since:" not in effective_query:
        effective_query += f" since:{since.strip()}"
    if until and len(until.strip()) == 10 and "until:" not in effective_query:
        effective_query += f" until:{until.strip()}"

    argv = [bin_path, "search", effective_query, "--max", str(limit), "--json"]
    if sort.lower() in ("latest", "top"):
        argv.extend(["--type", sort.capitalize()])

    env = dict(os.environ)
    if ctx.config.x_auth_token:
        env["TWITTER_AUTH_TOKEN"] = ctx.config.x_auth_token
    if ctx.config.x_ct0:
        env["TWITTER_CT0"] = ctx.config.x_ct0

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=25.0)
    except TimeoutError:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
            error_message="twitter-cli hết thời gian chờ (25s).",
            provider_errors=[
                ProviderError(
                    provider="twitter_cli",
                    code=ErrorCode.UPSTREAM_UNAVAILABLE,
                    message="Subprocess timeout after 25s",
                )
            ],
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )

    stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()
    combined_err = f"{stderr_txt} {stdout_txt}".strip()

    if proc.returncode != 0:
        if "429" in combined_err or "rate limit" in combined_err.lower():
            code = ErrorCode.RATE_LIMITED
        elif _is_session_error(combined_err):
            code = ErrorCode.SESSION_EXPIRED
        else:
            code = ErrorCode.UPSTREAM_UNAVAILABLE
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=code,
            error_message=stderr_txt or f"twitter-cli exited with code {proc.returncode}.",
            provider_errors=[
                ProviderError(provider="twitter_cli", code=code, message=combined_err[:300])
            ],
        )

    try:
        items = parse_twitter_cli_json(stdout_txt)
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.PARSE_ERROR,
            error_message=f"Không parse được JSON từ twitter-cli: {exc}",
            provider_errors=[
                ProviderError(provider="twitter_cli", code=ErrorCode.PARSE_ERROR, message=str(exc))
            ],
        )

    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="twitter-cli thực thi thành công nhưng không có bài khớp truy vấn.",
            strategy_used="twitter_cli",
            coverage="global",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.X,
        query_or_url=query,
        items=items[:limit],
        strategy_used="twitter_cli",
        coverage="global",
    )


async def fetch_x_status_twitter_cli(ctx: AdapterContext, tweet_id: str) -> ScrapeResult:
    """Fetch a single X tweet via `twitter-cli` when installed + session available."""
    bin_path = shutil.which(ctx.config.twitter_cli_bin)
    if not bin_path:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=tweet_id,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="twitter-cli not installed.",
        )

    env = dict(os.environ)
    if ctx.config.x_auth_token:
        env["TWITTER_AUTH_TOKEN"] = ctx.config.x_auth_token
    if ctx.config.x_ct0:
        env["TWITTER_CT0"] = ctx.config.x_ct0

    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path,
            "tweet",
            tweet_id,
            "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        if proc.returncode != 0:
            err = stderr_b.decode("utf-8", errors="replace").strip()
            code = ErrorCode.SESSION_EXPIRED if _is_session_error(err) else ErrorCode.NOT_FOUND
            return ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=tweet_id,
                error_code=code,
                error_message=err or "twitter-cli tweet lookup failed.",
            )
        items = parse_twitter_cli_json(stdout_b.decode("utf-8", errors="replace"))
        if items:
            return ScrapeResult(
                ok=True,
                platform=Platform.X,
                query_or_url=items[0].url,
                items=items[:1],
                strategy_used="twitter_cli",
            )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=tweet_id,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.X,
        query_or_url=tweet_id,
        error_code=ErrorCode.NOT_FOUND,
        error_message="twitter-cli returned empty tweet data.",
    )


async def search_x_twscrape(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    sort: str = "latest",
) -> ScrapeResult:
    """Search X via optional `vladkens/twscrape` Python package (read-only)."""
    import importlib

    try:
        twscrape_mod = importlib.import_module("twscrape")
    except ImportError:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="Chưa cài package `twscrape`.",
            hint="Cài đặt bằng `uv add twscrape` nếu muốn dùng backend session Python async.",
            provider_errors=[
                ProviderError(
                    provider="twscrape",
                    code=ErrorCode.UNSUPPORTED,
                    message="Optional package `twscrape` not installed.",
                )
            ],
        )

    db_path = str(ctx.config.home_dir / "twscrape_accounts.db")
    try:
        api = twscrape_mod.API(db_path)
        kv: dict[str, str] = {"product": "Top" if sort.lower() == "top" else "Latest"}
        items: list[IntelItem] = []
        async for tw in api.search(query, limit=limit, kv=kv):
            user = getattr(tw, "user", None)
            handle = getattr(user, "username", None)
            tid = str(getattr(tw, "id", ""))
            items.append(
                IntelItem(
                    platform=Platform.X,
                    kind="post",
                    id=tid or None,
                    url=getattr(tw, "url", f"https://x.com/{handle or 'i'}/status/{tid}"),
                    text=str(getattr(tw, "rawContent", "") or ""),
                    author=AuthorInfo(
                        name=getattr(user, "displayname", None),
                        handle=handle,
                        url=f"https://x.com/{handle}" if handle else None,
                    ),
                    published_at=str(getattr(tw, "date", "")) or None,
                    metrics=MetricsInfo(
                        likes=getattr(tw, "likeCount", None),
                        reposts=getattr(tw, "retweetCount", None),
                        replies=getattr(tw, "replyCount", None),
                        views=getattr(tw, "viewCount", None),
                    ),
                    strategy_used="twscrape",
                )
            )
            if len(items) >= limit:
                break
        if not items:
            return ScrapeResult(
                ok=False,
                platform=Platform.X,
                query_or_url=query,
                error_code=ErrorCode.NO_RESULTS,
                error_message="twscrape không có kết quả khớp hoặc chưa có tài khoản active trong pool.",
                strategy_used="twscrape",
                coverage="global",
            )
        return ScrapeResult(
            ok=True,
            platform=Platform.X,
            query_or_url=query,
            items=items,
            strategy_used="twscrape",
            coverage="global",
        )
    except Exception as exc:
        msg = str(exc)
        code = (
            ErrorCode.SESSION_EXPIRED if _is_session_error(msg) else ErrorCode.UPSTREAM_UNAVAILABLE
        )
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=code,
            error_message=msg,
            provider_errors=[ProviderError(provider="twscrape", code=code, message=msg[:300])],
        )


async def search_x_official_api(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    since_dt: datetime | None = None,
    until_dt: datetime | None = None,
) -> ScrapeResult:
    """Search X recent posts via Official X API v2 using SUPER_CRAWL_X_BEARER_TOKEN."""
    token = ctx.config.x_bearer_token
    if not token:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="Chưa cấu hình SUPER_CRAWL_X_BEARER_TOKEN cho X Official API v2.",
        )

    params: dict[str, Any] = {
        "query": query,
        "max_results": max(10, min(limit, 100)),
        "tweet.fields": "created_at,public_metrics,author_id",
        "expansions": "author_id",
        "user.fields": "name,username,profile_image_url,verified",
    }
    if since_dt is not None:
        params["start_time"] = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if until_dt is not None:
        params["end_time"] = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        resp = await ctx.http.get(
            "https://api.x.com/2/tweets/search/recent",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            params=params,
            impersonate=None,
            retries=0,
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
            provider_errors=[
                ProviderError(
                    provider="x_official_v2", code=ErrorCode.NETWORK_ERROR, message=str(exc)
                )
            ],
        )

    if resp.status_code == 429:
        retry_after = None
        if (ra := resp.headers.get("retry-after")) and ra.isdigit():
            retry_after = int(ra)
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.RATE_LIMITED,
            error_message="X Official API v2 trả 429 Rate Limit.",
            provider_errors=[
                ProviderError(
                    provider="x_official_v2",
                    code=ErrorCode.RATE_LIMITED,
                    message="HTTP 429",
                    retry_after=retry_after,
                )
            ],
        )

    if resp.status_code in (401, 403):
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.AUTH_WALL,
            error_message=f"X Official API v2 từ chối token (HTTP {resp.status_code}).",
            provider_errors=[
                ProviderError(
                    provider="x_official_v2",
                    code=ErrorCode.AUTH_WALL,
                    message=f"HTTP {resp.status_code}",
                )
            ],
        )

    if resp.status_code >= 500:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
            error_message=f"X Official API v2 lỗi máy chủ (HTTP {resp.status_code}).",
            provider_errors=[
                ProviderError(
                    provider="x_official_v2",
                    code=ErrorCode.UPSTREAM_UNAVAILABLE,
                    message=f"HTTP {resp.status_code}",
                )
            ],
        )

    payload = resp.json()
    users = {
        str(u.get("id")): u
        for u in (payload.get("includes") or {}).get("users") or []
        if isinstance(u, dict)
    }
    data = payload.get("data") or []
    if not data:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="X Official API v2 không tìm thấy bài khớp trong 7 ngày gần đây.",
            strategy_used="x_official_v2",
            coverage="global",
        )

    items: list[IntelItem] = []
    for tw in data[:limit]:
        tid = str(tw.get("id") or "")
        author_obj = users.get(str(tw.get("author_id") or "")) or {}
        handle = author_obj.get("username")
        pm = tw.get("public_metrics") or {}
        items.append(
            IntelItem(
                platform=Platform.X,
                kind="post",
                id=tid or None,
                url=f"https://x.com/{handle or 'i'}/status/{tid}",
                text=str(tw.get("text") or ""),
                author=AuthorInfo(
                    name=author_obj.get("name"),
                    handle=handle,
                    url=f"https://x.com/{handle}" if handle else None,
                    avatar_url=author_obj.get("profile_image_url"),
                    verified=author_obj.get("verified"),
                ),
                published_at=tw.get("created_at"),
                metrics=MetricsInfo(
                    likes=pm.get("like_count"),
                    reposts=pm.get("retweet_count"),
                    replies=pm.get("reply_count"),
                    views=pm.get("impression_count"),
                    bookmarks=pm.get("bookmark_count"),
                ),
                strategy_used="x_official_v2",
            )
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.X,
        query_or_url=query,
        items=items,
        strategy_used="x_official_v2",
        coverage="global",
        next_cursor=(payload.get("meta") or {}).get("next_token"),
    )
