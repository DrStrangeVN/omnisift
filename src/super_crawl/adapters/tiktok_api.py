"""Optional TikTok comments & external service adapter (lazy TikTokApi import; never launches Chromium on import)."""

from __future__ import annotations

import asyncio
import importlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.tiktok_browser import (
    detect_error_envelope,
    get_opencli_bridge_info,
    run_opencli_browser_json,
)
from super_crawl.config import OmniConfig
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ProviderError,
    ScrapeResult,
)


def _int_or_none(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _redact_secrets(text: str, cfg: OmniConfig) -> str:
    cleaned = text
    for secret in (cfg.tiktok_ms_token, cfg.tiktok_service_token):
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _validate_storage_state(raw_path: str) -> tuple[str | None, str | None]:
    state_path = Path(raw_path).expanduser()
    if not state_path.is_file():
        return None, f"File TikTok storage_state không tồn tại: {state_path}"
    try:
        parsed_state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(parsed_state, dict):
            return None, "File TikTok storage_state không phải JSON object hợp lệ."
    except Exception:
        return None, "Không đọc/parse được JSON từ TikTok storage_state."
    return str(state_path), None


def _iso_from_ts(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        try:
            return datetime.fromtimestamp(float(raw), tz=UTC).isoformat()
        except (ValueError, OSError):
            return None
    return str(raw).strip() or None


def _canonical_comment_url(
    video_id: str,
    video_url: str | None = None,
    cid: str = "",
) -> str:
    """Build canonical TikTok video/comment fragment URL from the source video URL (never commenter handle)."""
    raw_base = (video_url or "").split("#", 1)[0].split("?", 1)[0].strip().rstrip("/")
    base = raw_base or f"https://www.tiktok.com/@i/video/{video_id}"
    return f"{base}#comment-{cid}" if cid else base


def normalize_tiktok_comment(
    raw: dict[str, Any],
    video_id: str,
    strategy: str = "tiktok_api",
    *,
    video_url: str | None = None,
) -> IntelItem:
    """Normalize a TikTok comment/reply JSON record into IntelItem."""
    cid = str(raw.get("cid") or raw.get("id") or "")
    raw_user = raw.get("user")
    user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
    handle = (
        str(user.get("unique_id") or user.get("uniqueId") or raw.get("author_handle") or "").lstrip(
            "@"
        )
        or None
    )
    name = str(user.get("nickname") or raw.get("author_name") or "").strip() or None

    parent_comment_id = raw.get("reply_id") or raw.get("parent_comment_id")
    if parent_comment_id in ("0", 0, ""):
        parent_comment_id = None
    elif parent_comment_id is not None:
        parent_comment_id = str(parent_comment_id)

    likes = _int_or_none(raw.get("digg_count", raw.get("likes")))
    replies = _int_or_none(raw.get("reply_comment_total", raw.get("replies")))

    extra: dict[str, Any] = {"parent_video_id": str(video_id)}
    if parent_comment_id:
        extra["parent_comment_id"] = parent_comment_id
    if (reply_to := raw.get("reply_to_reply_id")) and str(reply_to) != "0":
        extra["reply_to_comment_id"] = str(reply_to)
    if sec_uid := (user.get("sec_uid") or user.get("secUid")):
        extra["author_sec_uid"] = str(sec_uid)

    return IntelItem(
        platform=Platform.TIKTOK,
        kind="comment",
        id=cid or None,
        url=_canonical_comment_url(video_id, video_url, cid),
        text=str(raw.get("text") or ""),
        author=AuthorInfo(
            name=name,
            handle=handle,
            url=f"https://www.tiktok.com/@{handle}" if handle else None,
        ),
        published_at=_iso_from_ts(raw.get("create_time") or raw.get("published_at")),
        metrics=MetricsInfo(likes=likes, replies=replies),
        strategy_used=strategy,
        extra=extra,
    )


def parse_bridge_comments_network_body(
    body: Any,
    video_id: str,
    *,
    limit: int = 20,
    video_url: str | None = None,
) -> tuple[list[IntelItem], str | None, bool, ErrorCode, str | None]:
    """Parse captured `/api/comment/list/` JSON response from Chrome Bridge."""
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError as exc:
            return [], None, False, ErrorCode.PARSE_ERROR, f"Comment JSON invalid: {exc}"
    if not isinstance(body, dict):
        return [], None, False, ErrorCode.PARSE_ERROR, "Comment network body is not an object."

    sc = body.get("status_code", body.get("statusCode", 0))
    status_msg = str(body.get("status_msg") or body.get("statusMsg") or "").strip()
    raw_comments = body.get("comments")
    has_more = bool(body.get("has_more"))
    raw_cursor = body.get("cursor")
    next_cursor = str(raw_cursor) if (has_more and raw_cursor not in (None, "")) else None
    total_reported = _int_or_none(body.get("total"))

    if sc not in (0, 200, None) and not raw_comments:
        low = status_msg.lower()
        if any(
            k in low
            for k in (
                "captcha",
                "puzzle",
                "slider",
                "verify you are human",
                "human verification",
            )
        ):
            return [], None, False, ErrorCode.CAPTCHA_REQUIRED, status_msg or f"status_code={sc}"
        if sc == 8 or any(k in low for k in ("login", "auth", "verify")):
            return [], None, False, ErrorCode.AUTH_WALL, status_msg or f"status_code={sc}"
        if sc == 429 or "rate" in low:
            return (
                [],
                None,
                False,
                ErrorCode.RATE_LIMITED,
                status_msg or "comment list rate limited",
            )
        return [], None, False, ErrorCode.UPSTREAM_UNAVAILABLE, status_msg or f"status_code={sc}"

    if not isinstance(raw_comments, list):
        return [], None, has_more, ErrorCode.PARSE_ERROR, "Payload comments phải là array."
    if not raw_comments:
        return [], None, False, ErrorCode.NO_RESULTS, "Video có 0 bình luận công khai."

    items: list[IntelItem] = []
    for raw_c in raw_comments[:limit]:
        if not isinstance(raw_c, dict):
            continue
        item = normalize_tiktok_comment(
            raw_c, video_id, strategy="browser_network", video_url=video_url
        )
        item.extra["has_more"] = has_more
        if total_reported is not None:
            item.extra["total_reported"] = total_reported
        items.append(item)
    return items, next_cursor, has_more, ErrorCode.NONE, None


def parse_bridge_comments_dom_rows(
    rows: list[dict[str, Any]],
    video_id: str,
    *,
    limit: int = 20,
    video_url: str | None = None,
) -> list[IntelItem]:
    """Normalize DOM comment nodes honestly with `published_at=None` and `completeness=partial`."""
    items: list[IntelItem] = []
    for raw in rows[:limit]:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        author_name = str(raw.get("author") or "").strip() or None
        likes = _int_or_none(raw.get("likes"))
        items.append(
            IntelItem(
                platform=Platform.TIKTOK,
                kind="comment",
                id=None,
                url=_canonical_comment_url(video_id, video_url),
                text=text,
                author=AuthorInfo(name=author_name) if author_name else None,
                published_at=None,
                metrics=MetricsInfo(likes=likes),
                strategy_used="browser_dom",
                extra={
                    "parent_video_id": str(video_id),
                    "completeness": "partial",
                    "missing_fields": ["id", "published_at", "cursor"],
                },
            )
        )
    return items


async def fetch_tiktok_comments_chrome_bridge(
    ctx: AdapterContext,
    video_id: str,
    video_url: str,
    *,
    limit: int = 20,
    cursor: str | None = None,
) -> ScrapeResult:
    """Read-only Chrome Bridge comment reader: opens video, clicks `[data-e2e=comment-icon]`, captures `/api/comment/list/`."""
    bridge_info = await get_opencli_bridge_info(ctx)
    if not bridge_info["installed"] or bridge_info["bridge_connected"] is not True:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=video_url,
            error_code=ErrorCode.UNSUPPORTED,
            error_message="Chrome Browser Bridge chưa kết nối để đọc bình luận trên trình duyệt.",
        )

    session = f"super-crawl-comments-{uuid.uuid4().hex[:8]}"
    try:
        _, open_code, open_err = await run_opencli_browser_json(
            ctx,
            ["open", video_url, "--session", session],
            timeout_sec=25.0,
        )
        if open_code != ErrorCode.NONE:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                error_code=open_code,
                error_message=open_err,
                provider_errors=[
                    ProviderError(
                        provider="chrome_bridge_comments",
                        code=open_code,
                        message=open_err or "browser open failed",
                    )
                ],
            )

        await run_opencli_browser_json(
            ctx, ["wait", "time", "3", "--session", session], timeout_sec=6.0
        )
        _, click_code, _ = await run_opencli_browser_json(
            ctx,
            ["click", '[data-e2e="comment-icon"]', "--nth", "0", "--session", session],
            timeout_sec=8.0,
        )
        if click_code != ErrorCode.NONE:
            await run_opencli_browser_json(
                ctx, ["wait", "time", "2", "--session", session], timeout_sec=4.0
            )
            await run_opencli_browser_json(
                ctx,
                ["click", '[data-e2e="comment-icon"]', "--nth", "0", "--session", session],
                timeout_sec=8.0,
            )

        # Poll browser network for `/api/comment/list/` up to ~8s
        comment_keys: list[str] = []
        for _ in range(4):
            await run_opencli_browser_json(
                ctx, ["wait", "time", "2", "--session", session], timeout_sec=4.0
            )
            net_res, _, _ = await run_opencli_browser_json(
                ctx, ["network", "--session", session], timeout_sec=6.0
            )
            entries = (
                ((net_res or {}).get("data") or {}).get("entries")
                if isinstance((net_res or {}).get("data"), dict)
                else []
            ) or []
            matched = [
                str(e.get("key"))
                for e in entries
                if isinstance(e, dict)
                and e.get("key")
                and int(e.get("status") or 0) == 200
                and "/api/comment/list/" in str(e.get("url") or "")
            ]
            if matched:
                comment_keys = matched
                break

        # If caller requested cursor/more comments, trigger natural container scroll to fetch next page
        if comment_keys and cursor not in (None, "", "0"):
            await run_opencli_browser_json(
                ctx, ["scroll", "down", "--amount", "1000", "--session", session], timeout_sec=6.0
            )
            await run_opencli_browser_json(
                ctx, ["wait", "time", "2", "--session", session], timeout_sec=4.0
            )
            net_res2, _, _ = await run_opencli_browser_json(
                ctx, ["network", "--session", session], timeout_sec=6.0
            )
            entries2 = (
                ((net_res2 or {}).get("data") or {}).get("entries")
                if isinstance((net_res2 or {}).get("data"), dict)
                else []
            ) or []
            comment_keys = [
                str(e.get("key"))
                for e in entries2
                if isinstance(e, dict)
                and e.get("key")
                and int(e.get("status") or 0) == 200
                and "/api/comment/list/" in str(e.get("url") or "")
            ] or comment_keys

        if comment_keys:
            all_items: list[IntelItem] = []
            seen_cids: set[str] = set()
            next_cur: str | None = None
            last_err: tuple[ErrorCode, str | None] | None = None
            keys_to_read = comment_keys[-2:] if cursor not in (None, "", "0") else comment_keys[:2]
            for key in keys_to_read:
                det_res, _, _ = await run_opencli_browser_json(
                    ctx, ["network", "--detail", key, "--session", session], timeout_sec=8.0
                )
                body = ((det_res or {}).get("data") or {}).get("body")
                if body is None:
                    await run_opencli_browser_json(
                        ctx, ["wait", "time", "1.5", "--session", session], timeout_sec=4.0
                    )
                    det_res, _, _ = await run_opencli_browser_json(
                        ctx, ["network", "--detail", key, "--session", session], timeout_sec=8.0
                    )
                    body = ((det_res or {}).get("data") or {}).get("body")
                if body is None:
                    continue
                parsed_c, n_cur, _hm, err_c, err_m = parse_bridge_comments_network_body(
                    body, video_id, limit=limit, video_url=video_url
                )
                for it in parsed_c:
                    ck = it.id or it.text
                    if ck not in seen_cids:
                        seen_cids.add(ck)
                        all_items.append(it)
                if n_cur:
                    next_cur = n_cur
                if err_c != ErrorCode.NONE:
                    last_err = (err_c, err_m)

            if all_items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.TIKTOK,
                    query_or_url=video_url,
                    items=all_items[:limit],
                    strategy_used="browser_network",
                    coverage="direct",
                    next_cursor=next_cur,
                )
            if last_err and last_err[0] != ErrorCode.NONE:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.TIKTOK,
                    query_or_url=video_url,
                    error_code=last_err[0],
                    error_message=last_err[1],
                    strategy_used="browser_network",
                )

        # DOM diagnostic & honest fallback (incomplete=True)
        eval_js = (
            "JSON.stringify({"
            "loginWall: location.pathname.startsWith('/login') || Boolean(document.querySelector('#captcha_container, [id*=\"captcha-verify\"], [class*=\"captcha\"]')) || /drag the slider|fit the puzzle|verify to continue|complete the captcha/i.test(document.body?.innerText || ''),"
            "noCommentsText: /no comments yet|be the first to comment|chưa có bình luận/i.test(document.body?.innerText || ''),"
            "rows: Array.from(document.querySelectorAll('[data-e2e=\"comment-level-1\"]')).slice(0, 30).map(el => ({"
            "text: (el.innerText || '').trim(),"
            "author: (el.closest('[class*=\"CommentItem\"]')?.querySelector('[data-e2e=\"comment-username-1\"]')?.innerText || '').trim()"
            "}))"
            "})"
        )
        eval_res, _, _ = await run_opencli_browser_json(
            ctx, ["eval", eval_js, "--session", session], timeout_sec=8.0
        )
        raw_eval = (eval_res or {}).get("data")
        ev: dict[str, Any] = {}
        if isinstance(raw_eval, str) and raw_eval.strip():
            try:
                ev = json.loads(raw_eval)
            except Exception:
                ev = {}
        elif isinstance(raw_eval, dict):
            ev = raw_eval

        if ev.get("loginWall"):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                error_code=ErrorCode.AUTH_WALL,
                error_message="TikTok đang hiện captcha hoặc yêu cầu đăng nhập trên Chrome Bridge (cần thao tác xác minh thủ công trên cửa sổ Chrome).",
                provider_errors=[
                    ProviderError(
                        provider="chrome_bridge_comments",
                        code=ErrorCode.AUTH_WALL,
                        message="TikTok Chrome Bridge captcha/login wall",
                    )
                ],
            )

        dom_items = parse_bridge_comments_dom_rows(
            ev.get("rows") or [], video_id, limit=limit, video_url=video_url
        )
        if dom_items:
            return ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                items=dom_items,
                strategy_used="browser_dom",
                degraded=True,
                incomplete=True,
                coverage="browser_dom_partial",
            )

        if ev.get("noCommentsText"):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                error_code=ErrorCode.NO_RESULTS,
                error_message="Video không có bình luận.",
                strategy_used="browser_dom",
            )

        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=video_url,
            error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
            error_message="Panel bình luận chưa tải dữ liệu /api/comment/list/ trong thời gian chờ.",
            provider_errors=[
                ProviderError(
                    provider="chrome_bridge_comments",
                    code=ErrorCode.UPSTREAM_UNAVAILABLE,
                    message="comment panel network not captured before deadline",
                )
            ],
        )
    finally:
        await run_opencli_browser_json(ctx, ["close", "--session", session], timeout_sec=5.0)


async def fetch_tiktok_comments(
    ctx: AdapterContext,
    video_id: str,
    video_url: str,
    *,
    limit: int = 20,
    cursor: str | None = None,
) -> ScrapeResult:
    """Read TikTok comments via configured external service OR optional TikTokApi session."""
    errors: list[ProviderError] = []

    validated_cursor: int | None = None
    if cursor is not None:
        raw_cur = cursor.strip()
        if not raw_cur.isdigit():
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                error_code=ErrorCode.PARSE_ERROR,
                error_message="Cursor TikTok comments phải là số nguyên không âm.",
            )
        validated_cursor = int(raw_cur)

    # 1. Optional dedicated service (only sends tiktok_service_token to configured tiktok_service_url)
    if ctx.config.tiktok_service_url:
        base = ctx.config.tiktok_service_url.rstrip("/")
        headers: dict[str, str] = {"Accept": "application/json"}
        if ctx.config.tiktok_service_token:
            headers["Authorization"] = f"Bearer {ctx.config.tiktok_service_token}"
        flavor = (ctx.config.tiktok_service_flavor or "generic").lower().strip()
        endpoint = (
            f"{base}/api/v1/tiktok/web/fetch_video_comments"
            if flavor == "evil0ctal_v5"
            else f"{base}/tiktok/comments"
        )
        params: dict[str, Any] = {"aweme_id": video_id, "count": limit}
        if validated_cursor is not None:
            params["cursor"] = validated_cursor
        try:
            resp = await ctx.http.get(
                endpoint,
                headers=headers,
                params=params,
                impersonate=None,
                retries=0,
            )
            if resp.status_code == 429:
                errors.append(
                    ProviderError(
                        provider="tiktok_service", code=ErrorCode.RATE_LIMITED, message="HTTP 429"
                    )
                )
            elif resp.status_code == 200:
                payload = resp.json()
                if env_err := detect_error_envelope(payload):
                    errors.append(
                        ProviderError(
                            provider="tiktok_service", code=env_err[0], message=env_err[1]
                        )
                    )
                else:
                    data_node = payload.get("data") if isinstance(payload, dict) else None
                    if isinstance(data_node, dict):
                        raw_comments = data_node.get("comments") or []
                        next_cur = data_node.get("cursor") or data_node.get("next_cursor")
                    elif isinstance(payload, dict):
                        raw_comments = payload.get("comments") or payload.get("data") or []
                        next_cur = payload.get("cursor") or payload.get("next_cursor")
                    else:
                        raw_comments = []
                        next_cur = None
                    items = [
                        normalize_tiktok_comment(
                            c, video_id, strategy="tiktok_service", video_url=video_url
                        )
                        for c in (raw_comments if isinstance(raw_comments, list) else [])[:limit]
                        if isinstance(c, dict)
                    ]
                    if not items:
                        return ScrapeResult(
                            ok=False,
                            platform=Platform.TIKTOK,
                            query_or_url=video_url,
                            error_code=ErrorCode.NO_RESULTS,
                            error_message="Video không có bình luận công khai hoặc chưa trả về bình luận.",
                            strategy_used="tiktok_service",
                        )
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.TIKTOK,
                        query_or_url=video_url,
                        items=items,
                        strategy_used="tiktok_service",
                        next_cursor=str(next_cur) if next_cur not in (None, "") else None,
                    )
            else:
                errors.append(
                    ProviderError(
                        provider="tiktok_service",
                        code=ErrorCode.UPSTREAM_UNAVAILABLE,
                        message=f"HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            errors.append(
                ProviderError(
                    provider="tiktok_service",
                    code=ErrorCode.NETWORK_ERROR,
                    message=_redact_secrets(str(exc), ctx.config),
                )
            )

    # 2. Optional TikTokApi package (lazy-imported only when explicitly configured)
    if ctx.config.tiktok_ms_token or ctx.config.tiktok_storage_state_path:
        session_kwargs: dict[str, Any] = {"num_sessions": 1, "sleep_after": 1}
        if ctx.config.tiktok_ms_token:
            session_kwargs["ms_tokens"] = [ctx.config.tiktok_ms_token]

        state_error: str | None = None
        if ctx.config.tiktok_storage_state_path:
            validated_path, state_error = await asyncio.to_thread(
                _validate_storage_state, ctx.config.tiktok_storage_state_path
            )
            if validated_path and not state_error:
                session_kwargs["context_options"] = {"storage_state": validated_path}

        if state_error:
            err = ProviderError(
                provider="tiktok_api", code=ErrorCode.AUTH_WALL, message=state_error
            )
            errors.append(err)
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=video_url,
                error_code=ErrorCode.AUTH_WALL,
                error_message=state_error,
                provider_errors=errors,
            )
        else:
            try:
                tiktok_mod = importlib.import_module("TikTokApi")
            except ImportError:
                errors.append(
                    ProviderError(
                        provider="tiktok_api",
                        code=ErrorCode.UNSUPPORTED,
                        message="Optional package `TikTokApi` not installed.",
                    )
                )
            else:

                async def _run_api() -> ScrapeResult:
                    async with tiktok_mod.TikTokApi() as api:
                        await api.create_sessions(**session_kwargs)
                        video = api.video(id=video_id)
                        comment_kwargs: dict[str, Any] = {"count": limit}
                        if validated_cursor is not None:
                            comment_kwargs["cursor"] = validated_cursor
                        items: list[IntelItem] = []
                        real_next_cursor: str | None = None
                        async for comment in video.comments(**comment_kwargs):
                            raw_dict = getattr(comment, "as_dict", None) or {}
                            if isinstance(raw_dict, dict):
                                items.append(
                                    normalize_tiktok_comment(
                                        raw_dict,
                                        video_id,
                                        strategy="tiktok_api",
                                        video_url=video_url,
                                    )
                                )
                            cur_attr = getattr(comment, "cursor", None)
                            if cur_attr not in (None, ""):
                                real_next_cursor = str(cur_attr)
                            if len(items) >= limit:
                                break
                        if not items:
                            return ScrapeResult(
                                ok=False,
                                platform=Platform.TIKTOK,
                                query_or_url=video_url,
                                error_code=ErrorCode.NO_RESULTS,
                                error_message="TikTokApi thực thi xong nhưng không có bình luận.",
                                strategy_used="tiktok_api",
                            )
                        return ScrapeResult(
                            ok=True,
                            platform=Platform.TIKTOK,
                            query_or_url=video_url,
                            items=items,
                            strategy_used="tiktok_api",
                            next_cursor=real_next_cursor,
                        )

                try:
                    return await asyncio.wait_for(
                        _run_api(), timeout=float(ctx.config.tiktok_operation_timeout_seconds)
                    )
                except TimeoutError:
                    errors.append(
                        ProviderError(
                            provider="tiktok_api",
                            code=ErrorCode.UPSTREAM_UNAVAILABLE,
                            message="TikTokApi comments timed out.",
                        )
                    )
                except Exception as exc:
                    msg = _redact_secrets(str(exc), ctx.config)
                    low = msg.lower()
                    if "executable" in low or "playwright install" in low:
                        code = ErrorCode.UNSUPPORTED
                    elif any(k in low for k in ("captcha", "login", "empty", "blocked", "expired")):
                        code = (
                            ErrorCode.SESSION_EXPIRED if "expired" in low else ErrorCode.AUTH_WALL
                        )
                    else:
                        code = ErrorCode.UPSTREAM_UNAVAILABLE
                    errors.append(
                        ProviderError(provider="tiktok_api", code=code, message=msg[:300])
                    )

    # 3. Chrome Browser Bridge guest/authenticated read-only capture (`/api/comment/list/` -> DOM fallback)
    bridge_res = await fetch_tiktok_comments_chrome_bridge(
        ctx, video_id, video_url, limit=limit, cursor=cursor
    )
    if bridge_res.ok or bridge_res.error_code == ErrorCode.NO_RESULTS:
        bridge_res.provider_errors = [*errors, *bridge_res.provider_errors]
        bridge_res.degraded = bridge_res.degraded or bool(errors)
        return bridge_res
    if bridge_res.error_code != ErrorCode.UNSUPPORTED:
        errors.extend(
            bridge_res.provider_errors
            or [
                ProviderError(
                    provider="chrome_bridge_comments",
                    code=bridge_res.error_code,
                    message=bridge_res.error_message or "failed",
                )
            ]
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.TIKTOK,
        query_or_url=video_url,
        error_code=ErrorCode.UNSUPPORTED if not errors else errors[-1].code,
        error_message=(
            "Chưa cấu hình backend đọc bình luận TikTok (cần Chrome Browser Bridge kết nối, SUPER_CRAWL_TIKTOK_SERVICE_URL, hoặc TikTokApi + ms_token/storage_state)."
            if not errors
            else errors[-1].message
        ),
        hint="Kết nối OpenCLI Chrome Browser Bridge (hỗ trợ cả guest public comments), hoặc cấu hình SUPER_CRAWL_TIKTOK_SERVICE_URL. Không dùng `opencli tiktok comment`.",
        provider_errors=errors,
    )
