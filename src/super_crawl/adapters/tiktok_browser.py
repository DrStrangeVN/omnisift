"""Optional OpenCLI / Chrome Bridge TikTok adapter (read-only; NEVER calls `opencli tiktok comment`)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import urllib.parse
import uuid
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

_VID_URL_RE = re.compile(r"/(?:video|photo)/(?P<id>\d+)")
_AUTH_MARKERS = (
    "login",
    "sign in",
    "not authenticated",
    "unauthorized",
    "session expired",
    "captcha",
    "verify",
    "challenge",
    "bridge not connected",
)


def _int_or_none(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _iso_from_any(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        try:
            return datetime.fromtimestamp(float(raw), tz=UTC).isoformat()
        except (ValueError, OSError):
            return None
    return str(raw).strip() or None


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return mapping[k]
    return None


class UpstreamPayloadError(ValueError):
    """Raised when an upstream HTTP 200 JSON payload contains an explicit API error envelope."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _is_captcha_signal(low: str) -> bool:
    """Detect explicit CAPTCHA/puzzle/slider signals without conflating plain login 2FA/verify."""
    return any(
        k in low
        for k in (
            "captcha",
            "puzzle",
            "slider",
            "verify you are human",
            "human verification",
            "bot check",
            "anti-bot",
        )
    )


def detect_error_envelope(
    payload: Any,
    *,
    require_list_container: bool = False,
) -> tuple[ErrorCode, str] | None:
    """Detect business/auth/rate-limit error envelopes inside JSON payloads even on HTTP 200."""
    if not isinstance(payload, (dict, list)):
        return ErrorCode.PARSE_ERROR, "Payload JSON không phải object hoặc array."
    if isinstance(payload, list):
        return None

    code_val = payload.get("statusCode", payload.get("status_code", payload.get("code")))
    err_obj = payload.get("error")
    has_error = (
        payload.get("ok") is False
        or payload.get("success") is False
        or bool(err_obj)
        or (
            isinstance(code_val, int)
            and not isinstance(code_val, bool)
            and code_val not in (0, 200)
        )
    )
    if has_error:
        parts: list[str] = []
        if isinstance(err_obj, dict):
            for k in ("code", "message", "detail"):
                if err_obj.get(k):
                    parts.append(str(err_obj[k]))
        elif err_obj:
            parts.append(str(err_obj))
        for k in ("message", "statusMsg", "status_msg", "detail"):
            if payload.get(k):
                parts.append(str(payload[k]))
        if not parts and code_val is not None:
            parts.append(f"statusCode={code_val}")
        msg = " | ".join(parts) or "Upstream returned JSON error envelope."
        low = msg.lower()
        if "429" in low or "rate" in low or "limit" in low:
            return ErrorCode.RATE_LIMITED, msg
        if "expired" in low:
            return ErrorCode.SESSION_EXPIRED, msg
        if _is_captcha_signal(low):
            return ErrorCode.CAPTCHA_REQUIRED, msg
        if code_val == 8 or any(
            k in low for k in ("auth", "login", "challenge", "verify", "permission")
        ):
            return ErrorCode.AUTH_WALL, msg
        if "blocked" in low or "forbidden" in low:
            return ErrorCode.BLOCKED, msg
        return ErrorCode.UPSTREAM_UNAVAILABLE, msg

    if require_list_container and not any(
        isinstance(payload.get(k), list)
        for k in ("items", "data", "results", "videos", "comments", "itemList")
    ):
        return ErrorCode.PARSE_ERROR, "Payload thiếu danh sách kết quả hợp lệ."
    return None


def _normalize_opencli_item(raw: dict[str, Any], *, strategy: str) -> IntelItem | None:
    url = str(raw.get("url") or raw.get("share_url") or raw.get("webpage_url") or "").split("?")[0]
    vid = str(raw.get("id") or raw.get("aweme_id") or raw.get("video_id") or "").strip()
    if not vid and url and (m := _VID_URL_RE.search(url)):
        vid = m.group("id")

    raw_author = raw.get("author")
    author_obj: dict[str, Any] = raw_author if isinstance(raw_author, dict) else {}
    handle = (
        author_obj.get("uniqueId")
        or author_obj.get("unique_id")
        or author_obj.get("handle")
        or raw.get("author_handle")
        or (raw.get("author") if isinstance(raw.get("author"), str) else None)
    )
    if handle:
        handle = str(handle).lstrip("@").strip()
    display_name = author_obj.get("nickname") or author_obj.get("name") or raw.get("author_name")
    sec_uid = author_obj.get("secUid") or author_obj.get("sec_uid") or raw.get("sec_uid")

    kind = (
        "photo"
        if ("/photo/" in url or raw.get("type") == "photo" or raw.get("image_post_info"))
        else "video"
    )
    if not url and handle and vid:
        url = f"https://www.tiktok.com/@{handle}/{kind}/{vid}"
    if not url:
        return None

    desc = str(raw.get("desc") or raw.get("description") or raw.get("title") or "").strip()
    published_at = _iso_from_any(
        raw.get("createTime") or raw.get("create_time") or raw.get("published_at")
    )

    raw_stats = raw.get("stats")
    stats: dict[str, Any] = raw_stats if isinstance(raw_stats, dict) else raw
    likes = _int_or_none(_first_present(stats, "diggCount", "likes", "like_count"))
    views = _int_or_none(
        _first_present(stats, "playCount", "plays", "play_count", "views", "view_count")
    )
    comments = _int_or_none(_first_present(stats, "commentCount", "comments", "comment_count"))
    shares = _int_or_none(_first_present(stats, "shareCount", "shares", "share_count"))

    caption_truncated = bool(
        raw.get("caption_truncated")
        or (desc and (desc.endswith("...") or desc.endswith("…")))
        or (strategy == "opencli_tiktok" and not raw.get("full_caption") and len(desc) >= 95)
    )
    missing_fields: list[str] = []
    if not vid:
        missing_fields.append("id")
    if not published_at:
        missing_fields.append("published_at")
    if caption_truncated:
        missing_fields.append("full_caption")

    media: list[MediaItem] = []
    if kind == "photo":
        imgs = raw.get("images") or (raw.get("image_post_info") or {}).get("images") or []
        if isinstance(imgs, list):
            for img in imgs:
                if isinstance(img, dict):
                    u = (
                        img.get("url")
                        or ((img.get("display_image") or {}).get("url_list") or [None])[0]
                    )
                    if u:
                        media.append(MediaItem(kind="image", url=str(u)))
                elif isinstance(img, str):
                    media.append(MediaItem(kind="image", url=img))

    extra: dict[str, Any] = {
        "stats_fetched_at": datetime.now(UTC).isoformat(),
        "completeness": "partial" if missing_fields else "complete",
    }
    if caption_truncated:
        extra["caption_truncated"] = True
    if missing_fields:
        extra["missing_fields"] = missing_fields
    if sec_uid:
        extra["sec_uid"] = str(sec_uid)

    return IntelItem(
        platform=Platform.TIKTOK,
        kind=kind,
        id=vid or None,
        url=url,
        text=desc,
        author=AuthorInfo(
            name=str(display_name) if display_name else None,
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
        strategy_used=strategy,
        extra=extra,
    )


def parse_opencli_search_json(
    raw_json: str,
    *,
    strategy: str = "opencli_tiktok",
) -> tuple[list[IntelItem], str | None]:
    """Parse OpenCLI TikTok JSON, validating envelopes without fabricating cursors."""
    payload = json.loads(raw_json)
    if err := detect_error_envelope(payload, require_list_container=True):
        raise UpstreamPayloadError(err[0], err[1])
    next_cursor: str | None = None
    rows: list[Any] = []

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        for key in ("items", "data", "results", "videos", "itemList"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        raw_cursor = payload.get("next_cursor") or payload.get("cursor")
        if raw_cursor not in (None, ""):
            next_cursor = str(raw_cursor)

    items: list[IntelItem] = []
    for row in rows:
        if isinstance(row, dict) and (item := _normalize_opencli_item(row, strategy=strategy)):
            items.append(item)
    return items, next_cursor


def _extract_opencli_failure(
    stdout_txt: str, stderr_txt: str, returncode: int
) -> tuple[ErrorCode, str]:
    """Parse structured JSON errors emitted on stdout/stderr before generic exit classification."""
    parsed_msg = ""
    parsed_code = ""
    if stdout_txt:
        try:
            payload = json.loads(stdout_txt)
            if isinstance(payload, dict):
                err_obj = payload.get("error")
                if isinstance(err_obj, dict):
                    parsed_code = str(err_obj.get("code") or "").strip()
                    parsed_msg = str(err_obj.get("message") or "").strip()
                elif err_obj:
                    parsed_msg = str(err_obj).strip()
                if not parsed_msg and payload.get("message"):
                    parsed_msg = str(payload["message"]).strip()
        except Exception:
            pass

    detail = parsed_msg or stderr_txt or f"opencli exited {returncode}"
    combined = f"{parsed_code} {detail} {stderr_txt} {stdout_txt}".lower()

    if "429" in combined or "rate limit" in combined:
        return ErrorCode.RATE_LIMITED, detail
    if "expired" in combined:
        return ErrorCode.SESSION_EXPIRED, detail
    if any(m in combined for m in _AUTH_MARKERS):
        return ErrorCode.AUTH_WALL, detail
    if any(
        tok in combined
        for tok in (
            "syntaxerror",
            "unexpected end of json",
            "unexpected token",
            "json.parse",
            "failed to execute 'json'",
        )
    ):
        return ErrorCode.PARSE_ERROR, detail
    return ErrorCode.UPSTREAM_UNAVAILABLE, detail


async def _run_opencli(
    ctx: AdapterContext,
    args: list[str],
    query_or_url: str,
) -> tuple[str | None, ErrorCode, str | None]:
    # Safety guard: never allow write/comment actions through OpenCLI
    if "comment" in [a.lower() for a in args]:
        return None, ErrorCode.UNSUPPORTED, "Refused: `opencli tiktok comment` posts comments."

    bin_path = shutil.which(ctx.config.opencli_bin)
    if not bin_path:
        return (
            None,
            ErrorCode.UNSUPPORTED,
            f"Chưa cài `{ctx.config.opencli_bin}` hoặc Chrome Browser Bridge trên máy.",
        )

    timeout_sec = min(float(ctx.config.tiktok_operation_timeout_seconds), 45.0)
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
        return None, ErrorCode.UPSTREAM_UNAVAILABLE, f"opencli timed out after {timeout_sec:.0f}s."

    stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        code, detail = _extract_opencli_failure(stdout_txt, stderr_txt, proc.returncode or 1)
        return None, code, detail

    if not stdout_txt:
        return None, ErrorCode.PARSE_ERROR, "opencli returned empty stdout."

    return stdout_txt, ErrorCode.NONE, None


async def get_opencli_bridge_info(ctx: AdapterContext) -> dict[str, Any]:
    """Query `opencli daemon status` safely (~0.3s) without launching Chrome."""
    info: dict[str, Any] = {
        "installed": False,
        "running": False,
        "bridge_connected": None,
        "daemon_version": None,
        "extension_version": None,
        "error": None,
    }
    bin_path = shutil.which(ctx.config.opencli_bin)
    if not bin_path:
        info["error"] = f"Chưa cài `{ctx.config.opencli_bin}` hoặc Chrome Browser Bridge trên máy."
        return info
    info["installed"] = True

    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path,
            "daemon",
            "status",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:
        info["error"] = str(exc)
        return info

    try:
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=4.0)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        info["error"] = "opencli daemon status timed out"
        return info

    if proc.returncode != 0:
        return info

    stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(stdout_txt)
    except Exception:
        return info

    if not isinstance(parsed, dict):
        return info
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
    if not isinstance(data, dict):
        return info

    if "running" in data:
        info["running"] = bool(data.get("running"))
    if "extensionConnected" in data:
        info["bridge_connected"] = bool(data.get("extensionConnected"))
    if data.get("daemonVersion"):
        info["daemon_version"] = str(data.get("daemonVersion"))
    if data.get("extensionVersion"):
        info["extension_version"] = str(data.get("extensionVersion"))
    elif isinstance(data.get("profiles"), list) and data["profiles"]:
        p0 = data["profiles"][0]
        if isinstance(p0, dict) and p0.get("extensionVersion"):
            info["extension_version"] = str(p0.get("extensionVersion"))
    return info


async def check_opencli_bridge_ready(ctx: AdapterContext) -> tuple[bool, ErrorCode, str | None]:
    """Fast ~0.3s OpenCLI daemon/extension preflight to avoid 45s waits when Bridge is disconnected."""
    info = await get_opencli_bridge_info(ctx)
    if not info["installed"]:
        return False, ErrorCode.UNSUPPORTED, str(info["error"])
    if info["bridge_connected"] is False or (
        info["daemon_version"] is not None and info["running"] is False
    ):
        return (
            False,
            ErrorCode.UNSUPPORTED,
            "OpenCLI Browser Bridge extension chưa kết nối (extensionConnected=false). Bỏ qua native nhanh.",
        )
    return True, ErrorCode.NONE, None


async def run_opencli_browser_json(
    ctx: AdapterContext,
    args: list[str],
    *,
    timeout_sec: float = 12.0,
) -> tuple[dict[str, Any] | None, ErrorCode, str | None]:
    """Run an `opencli browser ...` subcommand safely (never calling `comment`) and parse JSON."""
    if "comment" in [a.lower() for a in args]:
        return None, ErrorCode.UNSUPPORTED, "Refused: `opencli tiktok comment` posts comments."
    bin_path = shutil.which(ctx.config.opencli_bin)
    if not bin_path:
        return None, ErrorCode.UNSUPPORTED, f"Binary `{ctx.config.opencli_bin}` missing."

    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path,
            "browser",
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
        return (
            None,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"opencli browser timed out after {timeout_sec:.0f}s.",
        )

    stdout_txt = stdout_b.decode("utf-8", errors="replace").strip()
    stderr_txt = stderr_b.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        code, detail = _extract_opencli_failure(stdout_txt, stderr_txt, proc.returncode or 1)
        return None, code, detail

    try:
        parsed = json.loads(stdout_txt) if stdout_txt else {}
    except json.JSONDecodeError as exc:
        return None, ErrorCode.PARSE_ERROR, f"Invalid JSON from opencli browser: {exc}"
    if not isinstance(parsed, dict):
        return None, ErrorCode.PARSE_ERROR, "opencli browser returned non-object JSON."
    if parsed.get("ok") is False:
        code, detail = _extract_opencli_failure(stdout_txt, stderr_txt, 1)
        return None, code, detail
    return parsed, ErrorCode.NONE, None


def parse_bridge_search_network_body(
    body: Any,
    *,
    limit: int = 15,
) -> tuple[list[IntelItem], str | None, ErrorCode, str | None]:
    """Parse captured `/api/search/general/full/` body from real TikTok page network."""
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError as exc:
            return [], None, ErrorCode.PARSE_ERROR, f"Search network JSON invalid: {exc}"
    if not isinstance(body, dict):
        return [], None, ErrorCode.PARSE_ERROR, "Search network body is not an object."

    raw_rows = body.get("data") or body.get("item_list") or body.get("items") or []
    items: list[IntelItem] = []
    seen: set[str] = set()
    if isinstance(raw_rows, list):
        for entry in raw_rows:
            if not isinstance(entry, dict):
                continue
            entry_type = entry.get("type")
            if (
                entry_type is not None
                and entry_type != 1
                and "item" not in entry
                and "id" not in entry
            ):
                continue
            raw_item = (
                entry.get("item")
                if isinstance(entry.get("item"), dict)
                else (
                    entry.get("itemStruct") if isinstance(entry.get("itemStruct"), dict) else entry
                )
            )
            if not isinstance(raw_item, dict):
                continue
            item = _normalize_opencli_item(raw_item, strategy="browser_network")
            if item and (item.id or item.url) not in seen:
                seen.add(item.id or item.url)
                items.append(item)

    has_more = bool(body.get("has_more"))
    raw_cursor = body.get("cursor")
    next_cursor = str(raw_cursor) if (has_more and raw_cursor not in (None, "")) else None

    if items:
        return items[:limit], next_cursor, ErrorCode.NONE, None

    sc = body.get("status_code", body.get("statusCode", 0))
    msg = str(body.get("status_msg") or body.get("statusMsg") or "").strip()
    if sc not in (0, 200, None):
        low = msg.lower()
        if _is_captcha_signal(low):
            return [], None, ErrorCode.CAPTCHA_REQUIRED, msg or f"TikTok search status_code={sc}"
        if sc == 8 or any(k in low for k in ("login", "auth", "verify")):
            return [], None, ErrorCode.AUTH_WALL, msg or f"TikTok search status_code={sc}"
        if sc == 429 or "rate" in low:
            return [], None, ErrorCode.RATE_LIMITED, msg or "TikTok search rate limited"
        return [], None, ErrorCode.UPSTREAM_UNAVAILABLE, msg or f"TikTok search status_code={sc}"
    return [], next_cursor, ErrorCode.NO_RESULTS, "Không có video TikTok nào khớp truy vấn."


def parse_bridge_search_dom_rows(
    rows: list[dict[str, Any]],
    *,
    limit: int = 15,
) -> list[IntelItem]:
    """Normalize DOM video/photo links as explicit partial results (never promotes visible text to views)."""
    items: list[IntelItem] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        href = str(row.get("href") or row.get("url") or "").split("?")[0].strip()
        m = _VID_URL_RE.search(href)
        if not m:
            continue
        vid = m.group("id")
        if vid in seen:
            continue
        seen.add(vid)
        kind = "photo" if "/photo/" in href else "video"
        handle_m = re.search(r"/@(?P<h>[A-Za-z0-9_.-]+)/", href)
        handle = handle_m.group("h") if handle_m else None
        caption = str(row.get("caption") or "").strip()
        visible_text = str(row.get("visible_link_text") or "").strip()
        extra: dict[str, Any] = {
            "stats_fetched_at": datetime.now(UTC).isoformat(),
            "completeness": "partial",
            "missing_fields": ["description", "published_at", "metrics"]
            if not caption
            else ["published_at", "metrics"],
        }
        if visible_text:
            extra["visible_link_text"] = visible_text
        items.append(
            IntelItem(
                platform=Platform.TIKTOK,
                kind=kind,
                id=vid,
                url=href,
                text=caption,
                author=AuthorInfo(
                    handle=handle,
                    url=f"https://www.tiktok.com/@{handle}" if handle else None,
                )
                if handle
                else None,
                published_at=None,
                metrics=MetricsInfo(),
                strategy_used="browser_dom",
                extra=extra,
            )
        )
        if len(items) >= limit:
            break
    return items


async def search_tiktok_chrome_bridge(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    cursor: str | None = None,
) -> ScrapeResult:
    """Native TikTok search via Chrome Bridge page load -> captured `/api/search/` JSON -> DOM fallback."""
    session = f"super-crawl-search-{uuid.uuid4().hex[:8]}"
    search_url = f"https://www.tiktok.com/search?q={urllib.parse.quote(query)}"

    try:
        _, open_code, open_err = await run_opencli_browser_json(
            ctx,
            ["open", search_url, "--session", session],
            timeout_sec=25.0,
        )
        if open_code != ErrorCode.NONE:
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=open_code,
                error_message=open_err,
                provider_errors=[
                    ProviderError(
                        provider="chrome_bridge_search",
                        code=open_code,
                        message=open_err or "browser open failed",
                    )
                ],
            )

        entries: list[dict[str, Any]] = []
        search_keys: list[Any] = []
        for _ in range(3):
            await run_opencli_browser_json(
                ctx, ["wait", "time", "2.5", "--session", session], timeout_sec=6.0
            )
            net_res, _, _ = await run_opencli_browser_json(
                ctx, ["network", "--session", session], timeout_sec=8.0
            )
            entries = (
                ((net_res or {}).get("data") or {}).get("entries")
                if isinstance((net_res or {}).get("data"), dict)
                else []
            ) or []
            search_keys = [
                e.get("key")
                for e in entries
                if isinstance(e, dict)
                and e.get("key")
                and int(e.get("status") or 0) == 200
                and any(
                    p in str(e.get("url") or "")
                    for p in ("/api/search/general/full/", "/api/search/item/full/")
                )
            ]
            if search_keys:
                break

        if cursor not in (None, ""):
            await run_opencli_browser_json(
                ctx, ["scroll", "down", "--amount", "1400", "--session", session], timeout_sec=6.0
            )
            await run_opencli_browser_json(
                ctx, ["wait", "time", "2.5", "--session", session], timeout_sec=6.0
            )
            net_res, _, _ = await run_opencli_browser_json(
                ctx, ["network", "--session", session], timeout_sec=8.0
            )
            entries = (
                ((net_res or {}).get("data") or {}).get("entries")
                if isinstance((net_res or {}).get("data"), dict)
                else []
            ) or []
            search_keys = [
                e.get("key")
                for e in entries
                if isinstance(e, dict)
                and e.get("key")
                and int(e.get("status") or 0) == 200
                and any(
                    p in str(e.get("url") or "")
                    for p in ("/api/search/general/full/", "/api/search/item/full/")
                )
            ] or search_keys

        net_items: list[IntelItem] = []
        seen_ids: set[str] = set()
        next_cur: str | None = None
        last_net_err: tuple[ErrorCode, str | None] | None = None

        target_keys = search_keys[-2:] if cursor else search_keys[:2]
        for key in target_keys:
            detail_res, _, _ = await run_opencli_browser_json(
                ctx, ["network", "--detail", str(key), "--session", session], timeout_sec=8.0
            )
            body = ((detail_res or {}).get("data") or {}).get("body")
            if body is None:
                await run_opencli_browser_json(
                    ctx, ["wait", "time", "1.5", "--session", session], timeout_sec=4.0
                )
                detail_res, _, _ = await run_opencli_browser_json(
                    ctx, ["network", "--detail", str(key), "--session", session], timeout_sec=8.0
                )
                body = ((detail_res or {}).get("data") or {}).get("body")
            if body is None:
                continue
            parsed_items, cur_val, err_c, err_m = parse_bridge_search_network_body(
                body, limit=limit
            )
            for it in parsed_items:
                k = it.id or it.url
                if k not in seen_ids:
                    seen_ids.add(k)
                    net_items.append(it)
            if cur_val:
                next_cur = cur_val
            if err_c != ErrorCode.NONE:
                last_net_err = (err_c, err_m)

        if net_items:
            return ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=query,
                items=net_items[:limit],
                strategy_used="browser_network",
                coverage="global",
                next_cursor=next_cur,
            )

        eval_js = (
            "JSON.stringify({"
            "loginWall: location.pathname.startsWith('/login') || Boolean(document.querySelector('#captcha_container, [id*=\"captcha-verify\"], [class*=\"captcha\"]')) || /drag the slider|fit the puzzle|verify to continue|complete the captcha/i.test(document.body?.innerText || ''),"
            "links: Array.from(document.querySelectorAll('a[href*=\"/video/\"], a[href*=\"/photo/\"]')).map(a => ({href: a.href, visible_link_text: (a.innerText || '').trim()}))"
            "})"
        )
        eval_res, _, _ = await run_opencli_browser_json(
            ctx, ["eval", eval_js, "--session", session], timeout_sec=10.0
        )
        raw_eval = (eval_res or {}).get("data")
        eval_obj: dict[str, Any] = {}
        if isinstance(raw_eval, str) and raw_eval.strip():
            try:
                eval_obj = json.loads(raw_eval)
            except Exception:
                eval_obj = {}
        elif isinstance(raw_eval, dict):
            eval_obj = raw_eval

        if eval_obj.get("loginWall"):
            return ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url=query,
                error_code=ErrorCode.AUTH_WALL,
                error_message="TikTok Chrome Bridge gặp màn hình đăng nhập hoặc captcha.",
                provider_errors=[
                    ProviderError(
                        provider="chrome_bridge_search",
                        code=ErrorCode.AUTH_WALL,
                        message="TikTok search login/captcha wall",
                    )
                ],
            )

        dom_items = parse_bridge_search_dom_rows(eval_obj.get("links") or [], limit=limit)
        if dom_items:
            return ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=query,
                items=dom_items,
                strategy_used="browser_dom",
                degraded=True,
                incomplete=True,
                coverage="browser_dom_partial",
            )

        err_code, err_msg = (
            last_net_err
            if last_net_err and last_net_err[0] != ErrorCode.NO_RESULTS
            else (ErrorCode.NO_RESULTS, "Không tìm thấy video TikTok nào qua Chrome Bridge.")
        )
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=err_code,
            error_message=err_msg,
            provider_errors=[
                ProviderError(
                    provider="chrome_bridge_search",
                    code=err_code,
                    message=err_msg or "no results",
                )
            ]
            if err_code != ErrorCode.NO_RESULTS
            else [],
        )
    finally:
        await run_opencli_browser_json(ctx, ["close", "--session", session], timeout_sec=5.0)


async def search_tiktok_opencli(
    ctx: AdapterContext,
    query: str,
    *,
    limit: int = 15,
    cursor: str | None = None,
) -> ScrapeResult:
    """Run read-only TikTok keyword search via OpenCLI -> Chrome Bridge network/DOM fallback."""
    bridge_info = await get_opencli_bridge_info(ctx)
    if not bridge_info["installed"]:
        msg = str(bridge_info["error"] or "opencli not installed")
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=msg,
            provider_errors=[
                ProviderError(provider="opencli_tiktok", code=ErrorCode.UNSUPPORTED, message=msg)
            ],
        )
    if bridge_info["bridge_connected"] is False or (
        bridge_info["daemon_version"] is not None and bridge_info["running"] is False
    ):
        msg = "OpenCLI Browser Bridge extension chưa kết nối (extensionConnected=false). Bỏ qua native nhanh."
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=msg,
            provider_errors=[
                ProviderError(provider="opencli_tiktok", code=ErrorCode.UNSUPPORTED, message=msg)
            ],
        )

    if cursor not in (None, ""):
        if bridge_info["bridge_connected"] is True:
            return await search_tiktok_chrome_bridge(ctx, query, limit=limit, cursor=cursor)
        msg = "OpenCLI tiktok search (v2.0.3) chỉ hỗ trợ trang đầu offset=0, chưa hỗ trợ --cursor."
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.UNSUPPORTED,
            error_message=msg,
            provider_errors=[
                ProviderError(provider="opencli_tiktok", code=ErrorCode.UNSUPPORTED, message=msg)
            ],
        )

    args = ["tiktok", "search", query, "--limit", str(limit), "-f", "json"]

    raw, err_code, err_msg = await _run_opencli(ctx, args, query)
    if raw is None:
        initial_err = ProviderError(
            provider="opencli_tiktok", code=err_code, message=err_msg or "failed"
        )
        if bridge_info["bridge_connected"] is True and err_code in (
            ErrorCode.PARSE_ERROR,
            ErrorCode.UPSTREAM_UNAVAILABLE,
        ):
            bridge_res = await search_tiktok_chrome_bridge(ctx, query, limit=limit, cursor=None)
            bridge_res.provider_errors = [initial_err, *bridge_res.provider_errors]
            if bridge_res.ok:
                bridge_res.degraded = bridge_res.strategy_used != "browser_network"
            return bridge_res
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=err_code,
            error_message=err_msg,
            provider_errors=[initial_err],
        )

    try:
        items, next_cursor = parse_opencli_search_json(raw, strategy="opencli_tiktok")
    except UpstreamPayloadError as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=exc.code,
            error_message=exc.message,
            provider_errors=[
                ProviderError(provider="opencli_tiktok", code=exc.code, message=exc.message)
            ],
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.PARSE_ERROR,
            error_message=f"Không parse được JSON từ opencli: {exc}",
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok", code=ErrorCode.PARSE_ERROR, message=str(exc)
                )
            ],
        )

    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="opencli thực thi xong nhưng không có video khớp truy vấn.",
            strategy_used="opencli_tiktok",
            coverage="global",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url=query,
        items=items[:limit],
        strategy_used="opencli_tiktok",
        coverage="global",
        next_cursor=next_cursor,
    )


async def fetch_tiktok_profile_opencli(
    ctx: AdapterContext,
    handle: str,
    *,
    limit: int = 15,
) -> ScrapeResult:
    """Fetch TikTok author videos via OpenCLI `tiktok user` with author verification."""
    clean_handle = handle.lstrip("@").strip()
    target_url = f"https://www.tiktok.com/@{clean_handle}"
    ready, pre_code, pre_msg = await check_opencli_bridge_ready(ctx)
    if not ready:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=pre_code,
            error_message=pre_msg,
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok_user",
                    code=pre_code,
                    message=pre_msg or "unready",
                )
            ],
        )
    raw, err_code, err_msg = await _run_opencli(
        ctx,
        ["tiktok", "user", clean_handle, "--limit", str(limit), "-f", "json"],
        target_url,
    )
    if raw is None:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=err_code,
            error_message=err_msg,
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok_user", code=err_code, message=err_msg or "failed"
                )
            ],
        )

    try:
        items, next_cursor = parse_opencli_search_json(raw, strategy="opencli_tiktok_user")
    except UpstreamPayloadError as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=exc.code,
            error_message=exc.message,
            provider_errors=[
                ProviderError(provider="opencli_tiktok_user", code=exc.code, message=exc.message)
            ],
        )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=ErrorCode.PARSE_ERROR,
            error_message=str(exc),
        )

    filtered = [
        it for it in items if it.author and (it.author.handle or "").lower() == clean_handle.lower()
    ]
    if not filtered:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target_url,
            error_code=ErrorCode.NO_RESULTS if not items else ErrorCode.PARSE_ERROR,
            error_message=f"Không có video nào khớp tác giả @{clean_handle}.",
        )

    return ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url=target_url,
        profile=ProfileInfo(
            platform=Platform.TIKTOK,
            handle=clean_handle,
            display_name=filtered[0].author.name if filtered[0].author else None,
            url=target_url,
            strategy_used="opencli_tiktok_user",
        ),
        items=filtered[:limit],
        strategy_used="opencli_tiktok_user",
        coverage="direct",
        next_cursor=next_cursor,
    )
