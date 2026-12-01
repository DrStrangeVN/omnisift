"""Offline deterministic unit & contract tests covering TikTok matrix TT-01..TT-27."""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.search import multi_search
from super_crawl.adapters.tiktok import (
    fetch_tiktok_comments_by_url,
    fetch_tiktok_url,
    is_tiktok_url,
    resolve_tiktok_shortlink,
    search_tiktok,
)
from super_crawl.adapters.tiktok_api import fetch_tiktok_comments, normalize_tiktok_comment
from super_crawl.adapters.tiktok_browser import (
    _run_opencli,
    parse_opencli_search_json,
    search_tiktok_opencli,
)
from super_crawl.adapters.tiktok_ytdlp import (
    fetch_tiktok_profile_ytdlp,
    fetch_tiktok_video_ytdlp,
    normalize_ytdlp_tiktok_entry,
)
from super_crawl.cache import CacheStore, canonicalize_archive_url
from super_crawl.config import OmniConfig
from super_crawl.exporters import render_items
from super_crawl.http_client import HttpResponse
from super_crawl.mcp_server import CommentsInput, ProfileInput, SearchInput, mcp
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    OutputFormat,
    Platform,
    ProviderError,
    ScrapeResult,
)
from super_crawl.router import OmniClient, detect_platform
from super_crawl.timefilter import filter_items_by_window, resolve_time_window


class _FakeHttp:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        self.calls.append((url, kwargs))
        return await self._handler(url, **kwargs)


def _make_ctx(tmp_path: Path, http: Any = None, **cfg_overrides: Any) -> AdapterContext:
    cfg = OmniConfig(
        home_dir=tmp_path,
        tiktok_browser_stateful=False,
        **cfg_overrides,
    )
    return AdapterContext(config=cfg, http=http or _FakeHttp(AsyncMock()))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# TT-01..TT-05: Routing, domain validation, shortlinks, photo & lookalikes
# ---------------------------------------------------------------------------


def test_tt01_url_routing_canonical_shortlink_photo_profile() -> None:
    assert (
        detect_platform("https://www.tiktok.com/@tiktok/video/7710348513128828191")
        == Platform.TIKTOK
    )
    assert (
        detect_platform("https://www.tiktok.com/@user/photo/7710348513128828192") == Platform.TIKTOK
    )
    assert detect_platform("https://vt.tiktok.com/ZSr123456/") == Platform.TIKTOK
    assert detect_platform("https://vm.tiktok.com/ZM123456/") == Platform.TIKTOK
    assert detect_platform("https://www.tiktok.com/@davidteathercodes") == Platform.TIKTOK


def test_tt02_reject_lookalike_and_douyin_domains() -> None:
    assert is_tiktok_url("https://www.tiktok.com/@tiktok/video/123") is True
    assert is_tiktok_url("https://vt.tiktok.com/ZSr123/") is True
    assert is_tiktok_url("https://tiktok.com.evil.example/@tiktok/video/123") is False
    assert is_tiktok_url("https://www.douyin.com/video/7710348513128828191") is False
    assert is_tiktok_url("ftp://www.tiktok.com/@tiktok/video/123") is False
    assert detect_platform("https://www.douyin.com/video/7710348513128828191") != Platform.TIKTOK


async def test_tt03_shortlink_resolution_and_cross_domain_rejection(tmp_path: Path) -> None:
    async def ok_handler(url: str, **_: Any) -> HttpResponse:
        if "vt.tiktok.com" in url:
            return HttpResponse(
                status_code=302,
                url=url,
                headers={
                    "location": "https://www.tiktok.com/@tiktok/video/7710348513128828191?_t=abc"
                },
                text="",
            )
        return HttpResponse(status_code=200, url=url, headers={}, text="")

    ctx = _make_ctx(tmp_path, http=_FakeHttp(ok_handler))
    resolved, err, msg = await resolve_tiktok_shortlink(ctx, "https://vt.tiktok.com/ZSrXYZ/")
    assert err == ErrorCode.NONE
    assert msg is None
    assert resolved == "https://www.tiktok.com/@tiktok/video/7710348513128828191"

    async def evil_handler(url: str, **_: Any) -> HttpResponse:
        return HttpResponse(
            status_code=302,
            url=url,
            headers={"location": "https://evil.example/phish"},
            text="",
        )

    ctx_evil = _make_ctx(tmp_path, http=_FakeHttp(evil_handler))
    resolved2, err2, _ = await resolve_tiktok_shortlink(ctx_evil, "https://vt.tiktok.com/ZSrBad/")
    assert resolved2 is None
    assert err2 == ErrorCode.UNSUPPORTED


async def test_tt04_mcp_schema_supports_tiktok_cursor_and_comments() -> None:
    p = ProfileInput(platform="tiktok", handle="tiktok", limit=5)
    assert p.platform == "tiktok"
    s = SearchInput(query="AI tools", sources=["tiktok"], cursor="c2", limit_per_source=10)
    assert s.cursor == "c2"
    c = CommentsInput(url="https://www.tiktok.com/@tiktok/video/7710348513128828191", limit=15)
    assert c.limit == 15
    tools = await mcp.list_tools()
    assert "super_crawl_comments" in {t.name for t in tools}


async def test_tt05_all_fanout_dedup_and_preserves_tiktok_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _make_ctx(tmp_path)

    tt_calls = {"n": 0}

    async def fake_tiktok_search(*_: Any, **__: Any) -> ScrapeResult:
        tt_calls["n"] += 1
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url="ai",
            error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
            error_message="tiktok failed",
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok", code=ErrorCode.UNSUPPORTED, message="no opencli"
                )
            ],
            degraded=True,
        )

    async def empty_ok(*_: Any, **__: Any) -> list[IntelItem]:
        return []

    async def ok_x(*_: Any, **__: Any) -> ScrapeResult:
        return ScrapeResult(
            ok=False, platform=Platform.X, query_or_url="ai", error_code=ErrorCode.NO_RESULTS
        )

    async def ok_fb(*_: Any, **__: Any) -> ScrapeResult:
        return ScrapeResult(
            ok=False, platform=Platform.FACEBOOK, query_or_url="ai", error_code=ErrorCode.NO_RESULTS
        )

    monkeypatch.setattr("super_crawl.adapters.tiktok.search_tiktok", fake_tiktok_search)
    monkeypatch.setattr("super_crawl.adapters.x_twitter.search_x", ok_x)
    monkeypatch.setattr("super_crawl.adapters.facebook.search_facebook", ok_fb)
    monkeypatch.setattr("super_crawl.adapters.reddit.search_reddit", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.bluesky.search_bluesky", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.knowledge.search_wikipedia", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.knowledge.search_arxiv", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.search.google_news_search", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.search.hackernews_search", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.search.github_search", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.search.searxng_search", empty_ok)
    monkeypatch.setattr("super_crawl.adapters.search.ddg_search", empty_ok)

    res = await multi_search(ctx, "ai", sources=["all", "tiktok", "web"], limit_per_source=5)
    assert tt_calls["n"] == 1
    assert any(pe.provider == "opencli_tiktok" for pe in res.provider_errors)
    assert res.degraded is True


# ---------------------------------------------------------------------------
# TT-06..TT-12: Normalization, 19-digit IDs, UTF-8, metrics 0 vs None, repost_count -> shares, UTC+7
# ---------------------------------------------------------------------------


def test_tt06_ytdlp_normalization_19_digit_id_utf8_and_repost_to_shares() -> None:
    sample = {
        "id": "7710348513128828191",
        "extractor": "TikTok",
        "uploader": "davidteathercodes",
        "channel": "David Teather Codes",
        "description": "Mẹo công nghệ AI cực hay #aitools #coding",
        "timestamp": 1647210932,
        "duration": 65,
        "like_count": 0,
        "view_count": 4200,
        "comment_count": 0,
        "repost_count": 13,
    }
    item = normalize_ytdlp_tiktok_entry(sample)
    assert item.id == "7710348513128828191"
    assert isinstance(item.id, str)
    assert "Mẹo công nghệ AI" in item.text
    assert item.metrics.likes == 0
    assert item.metrics.comments == 0
    assert item.metrics.views == 4200
    assert item.metrics.shares == 13
    assert item.metrics.reposts is None
    assert item.url == "https://www.tiktok.com/@davidteathercodes/video/7710348513128828191"
    assert item.tags == ["aitools", "coding"]


def test_tt07_ytdlp_rejects_douyin_extractor() -> None:
    with pytest.raises(ValueError, match="Douyin"):
        normalize_ytdlp_tiktok_entry({"id": "123", "extractor": "Douyin"})


def test_tt08_opencli_json_zero_metrics_and_caption_truncation_flag() -> None:
    payload = json.dumps(
        {
            "items": [
                {
                    "id": "7710348513128828999",
                    "author": {"uniqueId": "tester", "nickname": "Tester"},
                    "desc": "Short truncated caption...",
                    "createTime": 1764470000,
                    "stats": {
                        "diggCount": 0,
                        "playCount": 100,
                        "commentCount": 0,
                        "shareCount": 0,
                    },
                }
            ]
        }
    )
    items, next_cursor = parse_opencli_search_json(payload)
    assert next_cursor is None  # never fabricate fake cursor
    assert len(items) == 1
    assert items[0].metrics.likes == 0
    assert items[0].metrics.comments == 0
    assert items[0].metrics.shares == 0
    assert items[0].extra["caption_truncated"] is True


def test_tt09_utc7_morning_timefilter_and_skip_undated() -> None:
    from datetime import UTC

    now_utc = datetime(2026, 11, 30, 8, 0, 0, tzinfo=UTC)  # 15:00 ICT
    since_dt, until_dt = resolve_time_window("morning", None, "Asia/Ho_Chi_Minh", now=now_utc)
    morning_ts = datetime(2026, 11, 30, 1, 30, 0, tzinfo=UTC).timestamp()  # 08:30 ICT
    item_morning = normalize_ytdlp_tiktok_entry(
        {
            "id": "1",
            "extractor": "TikTok",
            "uploader": "a",
            "description": "morning",
            "timestamp": morning_ts,
        }
    )
    item_afternoon = IntelItem(
        platform=Platform.TIKTOK,
        url="https://www.tiktok.com/@a/video/2",
        text="afternoon",
        published_at="2026-11-30T07:00:00+00:00",  # 14:00 ICT (past morning 12:00)
    )
    item_undated = IntelItem(
        platform=Platform.TIKTOK,
        url="https://www.tiktok.com/@a/video/3",
        text="undated",
        published_at=None,
    )
    kept, undated = filter_items_by_window(
        [item_morning, item_afternoon, item_undated],
        since_dt,
        until_dt,
    )
    assert [it.text for it in kept] == ["morning"]
    assert undated == 1


# ---------------------------------------------------------------------------
# TT-13..TT-19: Error classification, OpenCLI safety, yt-dlp subprocess handling, service pagination
# ---------------------------------------------------------------------------


async def test_tt10_opencli_refuses_comment_subcommand(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    out, err, msg = await _run_opencli(ctx, ["tiktok", "comment", "123", "hi"], "tiktok:123")
    assert out is None
    assert err == ErrorCode.UNSUPPORTED
    assert msg and "Refused" in msg and "comment" in msg


async def test_tt11_ytdlp_missing_binary_returns_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)
    ctx = _make_ctx(tmp_path, yt_dlp_bin="nonexistent-ytdlp-bin")
    res = await fetch_tiktok_video_ytdlp(ctx, "https://www.tiktok.com/@tiktok/video/123")
    assert res.ok is False
    assert res.error_code == ErrorCode.UNSUPPORTED


async def test_tt12_ytdlp_nonzero_malformed_and_timeout_kills_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/yt-dlp")
    ctx = _make_ctx(tmp_path, tiktok_operation_timeout_seconds=0.05)

    # Case 1: malformed stdout JSON
    class _MalformedProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"{bad json", b""

    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=_MalformedProc()))
    res_bad = await fetch_tiktok_video_ytdlp(ctx, "https://www.tiktok.com/@tiktok/video/1")
    assert res_bad.error_code == ErrorCode.PARSE_ERROR

    # Case 2: 429 rate limited in stderr
    class _RateLimitProc:
        returncode = 1

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b"ERROR: HTTP Error 429: Too Many Requests"

    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=_RateLimitProc()))
    res_429 = await fetch_tiktok_video_ytdlp(ctx, "https://www.tiktok.com/@tiktok/video/1")
    assert res_429.error_code == ErrorCode.RATE_LIMITED

    # Case 3: timeout -> must kill and wait
    killed = {"flag": False}

    class _SlowProc:
        returncode = None

        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.sleep(5.0)
            return b"", b""

        def kill(self) -> None:
            killed["flag"] = True

        async def wait(self) -> int:
            return -9

    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=_SlowProc()))
    res_to = await fetch_tiktok_video_ytdlp(ctx, "https://www.tiktok.com/@tiktok/video/1")
    assert killed["flag"] is True
    assert res_to.error_code == ErrorCode.UPSTREAM_UNAVAILABLE


async def test_tt13_photo_album_unsupported_when_no_images_and_ok_with_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/yt-dlp")
    ctx = _make_ctx(tmp_path)

    async def no_img(*_: Any, **__: Any) -> tuple[dict[str, Any], ErrorCode, str | None]:
        return (
            {
                "id": "7710348513128828222",
                "extractor": "TikTok",
                "uploader": "alice",
                "description": "album",
            },
            ErrorCode.NONE,
            None,
        )

    monkeypatch.setattr("super_crawl.adapters.tiktok_ytdlp._run_ytdlp_json", no_img)
    res_no = await fetch_tiktok_video_ytdlp(
        ctx, "https://www.tiktok.com/@alice/photo/7710348513128828222", kind_hint="photo"
    )
    assert res_no.ok is False
    assert res_no.error_code == ErrorCode.UNSUPPORTED

    async def with_imgs(*_: Any, **__: Any) -> tuple[dict[str, Any], ErrorCode, str | None]:
        return (
            {
                "id": "7710348513128828222",
                "extractor": "TikTok",
                "uploader": "alice",
                "description": "album",
                "images": ["https://p16.tiktokcdn.com/1.jpg", "https://p16.tiktokcdn.com/2.jpg"],
            },
            ErrorCode.NONE,
            None,
        )

    monkeypatch.setattr("super_crawl.adapters.tiktok_ytdlp._run_ytdlp_json", with_imgs)
    res_ok = await fetch_tiktok_video_ytdlp(
        ctx, "https://www.tiktok.com/@alice/photo/7710348513128828222", kind_hint="photo"
    )
    assert res_ok.ok is True
    assert len(res_ok.items[0].media) == 2


async def test_tt14_search_two_page_dedup_partial_incomplete_and_429_circuit_breaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call_idx = {"n": 0}

    async def service_handler(url: str, **kwargs: Any) -> HttpResponse:
        call_idx["n"] += 1
        params = kwargs.get("params", {})
        if params.get("cursor") == "p2":
            return HttpResponse(
                status_code=429, url=url, headers={"retry-after": "60"}, text="rate limit"
            )
        return HttpResponse(
            status_code=200,
            url=url,
            headers={},
            text=json.dumps(
                {
                    "items": [
                        {
                            "id": "111",
                            "author": {"uniqueId": "u1"},
                            "desc": "First video",
                            "createTime": 1796002200,
                            "stats": {
                                "diggCount": 5,
                                "playCount": 50,
                                "commentCount": 1,
                                "shareCount": 2,
                            },
                        },
                        {
                            "id": "111",
                            "author": {"uniqueId": "u1"},
                            "desc": "Duplicate video",
                            "createTime": 1796002200,
                        },
                    ],
                    "cursor": "p2",
                    "has_more": True,
                }
            ),
        )

    ctx = _make_ctx(
        tmp_path,
        http=_FakeHttp(service_handler),
        tiktok_service_url="https://service.local",
        tiktok_enrich_top=0,
    )
    # Disable opencli & web fallback interference
    monkeypatch.setattr(
        "super_crawl.adapters.tiktok.search_tiktok_opencli",
        AsyncMock(
            return_value=ScrapeResult(
                ok=False,
                platform=Platform.TIKTOK,
                query_or_url="ai",
                error_code=ErrorCode.UNSUPPORTED,
            )
        ),
    )
    cache = CacheStore(tmp_path / "cache.db")
    res = await search_tiktok(ctx, "ai", limit=10, max_pages=2, cache=cache)
    assert res.ok is True
    assert len(res.items) == 1  # deduped "111"
    assert res.incomplete is True  # page 2 failed cleanly
    assert any(pe.retry_after == 60 for pe in res.provider_errors)
    assert cache.is_provider_available("tiktok_service")[0] is False


async def test_tt15_search_enriches_truncated_opencli_caption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _make_ctx(tmp_path, tiktok_enrich_top=2)
    truncated_item = IntelItem(
        platform=Platform.TIKTOK,
        kind="video",
        id="7710348513128828191",
        url="https://www.tiktok.com/@davidteathercodes/video/7710348513128828191",
        text="Truncated...",
        published_at="2026-11-30T01:00:00+00:00",
        strategy_used="opencli_tiktok",
        extra={"caption_truncated": True},
    )
    full_item = IntelItem(
        platform=Platform.TIKTOK,
        kind="video",
        id="7710348513128828191",
        url="https://www.tiktok.com/@davidteathercodes/video/7710348513128828191",
        text="Full enriched caption from yt-dlp",
        published_at="2026-11-30T01:00:00+00:00",
        strategy_used="yt_dlp_tiktok",
    )
    monkeypatch.setattr(
        "super_crawl.adapters.tiktok.search_tiktok_opencli",
        AsyncMock(
            return_value=ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url="ai",
                items=[truncated_item],
                strategy_used="opencli_tiktok",
            )
        ),
    )
    monkeypatch.setattr(
        "super_crawl.adapters.tiktok.fetch_tiktok_video_ytdlp",
        AsyncMock(
            return_value=ScrapeResult(
                ok=True,
                platform=Platform.TIKTOK,
                query_or_url=truncated_item.url,
                items=[full_item],
            )
        ),
    )
    res = await search_tiktok(ctx, "ai", limit=5, backend="opencli")
    assert res.ok is True
    assert res.items[0].text == "Full enriched caption from yt-dlp"
    assert "+yt_dlp_enrich" in (res.items[0].strategy_used or "")


# ---------------------------------------------------------------------------
# TT-20..TT-27: Canonical archive dedup, comments, optional deps isolation, exports, secrets
# ---------------------------------------------------------------------------


def test_tt16_canonicalize_archive_url_dedups_fts5(tmp_path: Path) -> None:
    u1 = "https://www.tiktok.com/@tiktok/video/7710348513128828191?_t=8abc&_r=1&is_from_webapp=1&sender_device=pc"
    u2 = "https://www.tiktok.com/@tiktok/video/7710348513128828191?utm_source=copy"
    assert (
        canonicalize_archive_url(u1) == "https://www.tiktok.com/@tiktok/video/7710348513128828191"
    )
    assert canonicalize_archive_url(u1) == canonicalize_archive_url(u2)

    store = CacheStore(tmp_path / "cache.db")
    store.index_items(
        [IntelItem(platform=Platform.TIKTOK, url=u1, text="unique tiktok benchmark phrase")]
    )
    store.index_items(
        [IntelItem(platform=Platform.TIKTOK, url=u2, text="unique tiktok benchmark phrase updated")]
    )
    hits = store.search_archive("benchmark phrase")
    assert len(hits) == 1
    assert (
        canonicalize_archive_url(hits[0].url)
        == "https://www.tiktok.com/@tiktok/video/7710348513128828191"
    )
    assert hits[0].text == "unique tiktok benchmark phrase updated"


async def test_tt17_comments_fixture_service_and_missing_tiktokapi_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = normalize_tiktok_comment(
        {
            "cid": "9001",
            "text": "Quá xịn!",
            "create_time": 1796002200,
            "digg_count": 7,
            "reply_comment_total": 2,
            "reply_id": "0",
            "user": {"unique_id": "nguoidung", "nickname": "Người Dùng", "sec_uid": "MS4wLjAB"},
        },
        "7710348513128828191",
    )
    assert c.kind == "comment"
    assert c.metrics.likes == 7
    assert c.metrics.replies == 2
    assert "parent_comment_id" not in c.extra
    assert c.extra["parent_video_id"] == "7710348513128828191"

    reply = normalize_tiktok_comment(
        {"cid": "9002", "reply_id": "9001", "text": "Đồng ý"}, "7710348513128828191"
    )
    assert reply.extra["parent_comment_id"] == "9001"

    # When neither service_url nor TikTokApi exists -> UNSUPPORTED cleanly
    real_import = importlib.import_module

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "TikTokApi":
            raise ModuleNotFoundError("No module named 'TikTokApi'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    ctx_none = _make_ctx(tmp_path, opencli_bin="missing-opencli")
    res_none = await fetch_tiktok_comments(
        ctx_none, "7710348513128828191", "https://www.tiktok.com/@tiktok/video/7710348513128828191"
    )
    assert res_none.ok is False
    assert res_none.error_code == ErrorCode.UNSUPPORTED

    # Service endpoint happy path + cursor
    async def svc(url: str, **kwargs: Any) -> HttpResponse:
        assert "/tiktok/comments" in url
        assert kwargs["headers"]["Authorization"] == "Bearer secret-tok-xyz"
        return HttpResponse(
            status_code=200,
            url=url,
            headers={},
            text=json.dumps(
                {
                    "comments": [
                        {
                            "cid": "9001",
                            "text": "Great video!",
                            "digg_count": 0,
                            "reply_comment_total": 0,
                        }
                    ],
                    "cursor": "20",
                    "has_more": True,
                }
            ),
        )

    ctx_svc = _make_ctx(
        tmp_path,
        http=_FakeHttp(svc),
        tiktok_service_url="https://svc.local",
        tiktok_service_token="secret-tok-xyz",
    )
    res_svc = await fetch_tiktok_comments_by_url(
        ctx_svc, "https://www.tiktok.com/@tiktok/video/7710348513128828191"
    )
    assert res_svc.ok is True
    assert res_svc.next_cursor == "20"
    assert res_svc.items[0].metrics.likes == 0


def test_tt18_exports_include_comments_and_shares_zero_preserved() -> None:
    res = ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url="https://www.tiktok.com/@tiktok/video/1",
        items=[
            IntelItem(
                platform=Platform.TIKTOK,
                url="https://www.tiktok.com/@tiktok/video/1",
                text="hello",
                author=AuthorInfo(handle="tiktok"),
                metrics=MetricsInfo(likes=10, views=200, comments=0, shares=5),
            )
        ],
    )
    csv_out = render_items(res.items, OutputFormat.CSV)
    assert "likes,reposts,replies,comments,shares,views" in csv_out.splitlines()[0]
    assert ",10,,,0,5,200," in csv_out
    jsonl_out = render_items(res.items, OutputFormat.JSONL)
    assert '"shares":5' in jsonl_out or '"shares": 5' in jsonl_out
    md_out = res.to_markdown()
    assert "comments=0" in md_out
    assert "shares=5" in md_out
    js_out = res.model_dump_json(indent=2)
    assert '"shares": 5' in js_out


async def test_tt19_secrets_never_leak_and_profile_author_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNISIFT_TIKTOK_MS_TOKEN", "SUPER_SECRET_MS_TOKEN_999")
    monkeypatch.setenv("OMNISIFT_TIKTOK_SERVICE_TOKEN", "SUPER_SECRET_SVC_TOKEN_999")
    monkeypatch.setenv("OMNISIFT_HOME", str(tmp_path))

    from typer.testing import CliRunner

    from super_crawl.cli import app

    cli_res = CliRunner().invoke(app, ["doctor"])
    assert cli_res.exit_code == 0
    assert "SUPER_SECRET_MS_TOKEN_999" not in cli_res.stdout
    assert "SUPER_SECRET_SVC_TOKEN_999" not in cli_res.stdout

    # Profile author verification rejects unrelated author entries
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/yt-dlp")

    async def wrong_author(*_: Any, **__: Any) -> tuple[dict[str, Any], ErrorCode, str | None]:
        return (
            {
                "entries": [
                    {"id": "1", "uploader": "someone_else", "description": "wrong"},
                ]
            },
            ErrorCode.NONE,
            None,
        )

    monkeypatch.setattr("super_crawl.adapters.tiktok_ytdlp._run_ytdlp_json", wrong_author)
    ctx = _make_ctx(tmp_path)
    prof = await fetch_tiktok_profile_ytdlp(ctx, "targetuser", limit=5)
    assert prof.ok is False


async def test_tt20_opencli_empty_shell_or_auth_wall_classified_honestly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/opencli")
    ctx = _make_ctx(tmp_path)

    class _LoginProc:
        returncode = 1

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b"Error: TikTok session expired - login required"

    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=_LoginProc()))
    res = await search_tiktok_opencli(ctx, "ai tools", limit=5)
    assert res.ok is False
    assert res.error_code == ErrorCode.SESSION_EXPIRED

    # Direct HTTP shell without yt-dlp falls back safely without marking HTTP 200 HTML shell as ok
    async def shell_http(url: str, **_: Any) -> HttpResponse:
        return HttpResponse(status_code=200, url=url, headers={}, text="<html><body></body></html>")

    ctx_no_yt = _make_ctx(tmp_path, http=_FakeHttp(shell_http), yt_dlp_bin="missing-bin")
    monkeypatch.setattr("shutil.which", lambda _: None)
    res_fetch = await fetch_tiktok_url(
        ctx_no_yt, "https://www.tiktok.com/@tiktok/video/7710348513128828191"
    )
    assert res_fetch.ok is False
    assert res_fetch.error_code == ErrorCode.UNSUPPORTED


async def test_tt21_cache_key_isolation_in_client_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = OmniConfig(home_dir=tmp_path)
    client = OmniClient(cfg)
    calls: list[str | None] = []

    async def fake_multi(ctx: AdapterContext, query: str, **kwargs: Any) -> ScrapeResult:
        calls.append(kwargs.get("cursor"))
        cur = kwargs.get("cursor") or "p1"
        return ScrapeResult(
            ok=True,
            platform=Platform.TIKTOK,
            query_or_url=query,
            items=[
                IntelItem(
                    platform=Platform.TIKTOK, url=f"https://www.tiktok.com/@a/video/{cur}", text=cur
                )
            ],
        )

    monkeypatch.setattr("super_crawl.router.multi_search", fake_multi)
    r1 = await client.search("ai", sources=["tiktok"], cursor=None)
    r2 = await client.search("ai", sources=["tiktok"], cursor="c2")
    assert r1.items[0].text == "p1"
    assert r2.items[0].text == "c2"
    assert calls == [None, "c2"]


# ---------------------------------------------------------------------------
# v0.4.1 Regression & Hardening Tests (Audit Fixes 1..7)
# ---------------------------------------------------------------------------


def test_v041_distinct_comments_and_legacy_migration_preserve_data(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "archive.db"
    # Legacy schema simulation (primary key = url, no archive_key)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE intel_archive (
                url TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL,
                author TEXT NOT NULL,
                published_at TEXT NOT NULL,
                strategy_used TEXT NOT NULL,
                item_json TEXT NOT NULL,
                indexed_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE intel_archive_fts USING fts5(
                url UNINDEXED,
                platform,
                title,
                text,
                author
            )
            """
        )
        legacy_video = IntelItem(
            platform=Platform.TIKTOK,
            kind="video",
            id="7074717081563942186",
            url="https://www.tiktok.com/@davidteathercodes/video/7074717081563942186",
            text="Legacy preserved video",
        )
        conn.execute(
            "INSERT INTO intel_archive VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                legacy_video.url,
                "tiktok",
                "video",
                "",
                legacy_video.text,
                "davidteathercodes",
                "",
                "yt_dlp_tiktok",
                legacy_video.model_dump_json(),
                1000.0,
            ),
        )

    store = CacheStore(db_path)
    comments = [
        normalize_tiktok_comment(
            {"cid": cid, "text": text, "user": {"unique_id": "same_author"}},
            "7074717081563942186",
        )
        for cid, text in [
            ("101", "first unique comment alpha"),
            ("102", "second unique comment beta"),
        ]
    ]
    store.index_items(comments)
    with sqlite3.connect(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM intel_archive").fetchone()[0]
    assert total == 3  # 1 legacy video + 2 distinct comments preserved!
    assert len(store.search_archive("unique comment")) == 2
    assert len(store.search_archive("Legacy preserved video")) == 1


def test_v041_opencli_plays_maps_to_views_and_100char_caption_flagged() -> None:
    hundred_chars = "A" * 100
    items, _ = parse_opencli_search_json(
        json.dumps(
            [
                {
                    "url": "https://www.tiktok.com/@a/video/123",
                    "author": "a",
                    "desc": hundred_chars,
                    "plays": 999,
                }
            ]
        )
    )
    assert items[0].metrics.views == 999
    assert items[0].extra.get("caption_truncated") is True
    assert items[0].extra.get("completeness") == "partial"


async def test_v041_backend_precedence_and_explicit_service_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from super_crawl.adapters import tiktok

    ctx_web = _make_ctx(tmp_path, tiktok_search_backend="web")
    browser = AsyncMock(
        return_value=ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url="AI tools",
            error_code=ErrorCode.UNSUPPORTED,
        )
    )
    monkeypatch.setattr(tiktok, "search_tiktok_opencli", browser)
    monkeypatch.setattr("super_crawl.adapters.search.ddg_search", AsyncMock(return_value=[]))
    monkeypatch.setattr("super_crawl.adapters.search.searxng_search", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        "super_crawl.adapters.gnews.google_news_rss_query", AsyncMock(return_value=[])
    )
    await search_tiktok(ctx_web, "AI tools")
    assert browser.await_count == 0

    ctx_svc = _make_ctx(
        tmp_path,
        tiktok_fetch_backend="service",
        tiktok_service_url="http://127.0.0.1:9999",
    )
    fake_res = ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url="https://www.tiktok.com/@a/video/123",
        items=[
            IntelItem(platform=Platform.TIKTOK, id="123", url="https://www.tiktok.com/@a/video/123")
        ],
    )
    ytdlp_spy = AsyncMock(return_value=fake_res)
    svc_spy = AsyncMock(return_value=fake_res)
    monkeypatch.setattr(tiktok, "fetch_tiktok_video_ytdlp", ytdlp_spy)
    monkeypatch.setattr(tiktok, "_fetch_video_via_service", svc_spy)
    await fetch_tiktok_url(ctx_svc, "https://www.tiktok.com/@a/video/123")
    assert svc_spy.await_count == 1
    assert ytdlp_spy.await_count == 0


async def test_v041_storage_state_cursor_and_timeout_for_comments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from super_crawl.adapters import tiktok_api

    captured: dict[str, Any] = {}

    class Video:
        async def comments(self, **kwargs: Any) -> Any:
            captured["comments"] = kwargs
            yield SimpleNamespace(
                as_dict={"cid": "101", "text": "Example", "user": {"unique_id": "a"}},
                cursor=50,
            )

    class Api:
        async def __aenter__(self) -> Api:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def create_sessions(self, **kwargs: Any) -> None:
            captured["sessions"] = kwargs

        def video(self, **kwargs: Any) -> Video:
            return Video()

    monkeypatch.setattr(
        tiktok_api.importlib, "import_module", lambda name: SimpleNamespace(TikTokApi=Api)
    )
    state = tmp_path / "state.json"
    state.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
    ctx = _make_ctx(tmp_path, tiktok_storage_state_path=str(state))
    res = await fetch_tiktok_comments(
        ctx, "123", "https://www.tiktok.com/@a/video/123", limit=2, cursor="25"
    )
    assert res.ok is True
    assert captured["sessions"].get("context_options", {}).get("storage_state") == str(state)
    assert captured["comments"].get("cursor") == 25
    assert res.next_cursor == "50"

    # Bad cursor rejected
    bad_cur = await fetch_tiktok_comments(
        ctx, "123", "https://www.tiktok.com/@a/video/123", cursor="abc"
    )
    assert bad_cur.ok is False
    assert bad_cur.error_code == ErrorCode.PARSE_ERROR

    # Missing state file rejected safely
    ctx_missing = _make_ctx(tmp_path, tiktok_storage_state_path=str(tmp_path / "missing.json"))
    miss_res = await fetch_tiktok_comments(
        ctx_missing, "123", "https://www.tiktok.com/@a/video/123"
    )
    assert miss_res.ok is False
    assert miss_res.error_code == ErrorCode.AUTH_WALL


async def test_v041_http200_error_envelope_shortlink_t_and_no_cursor_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. HTTP 200 error envelope must NOT collapse into NO_RESULTS
    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/opencli")

    class _ErrEnvelopeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return json.dumps({"ok": False, "error": {"code": "AUTH_REQUIRED"}}).encode(), b""

    monkeypatch.setattr(
        "asyncio.create_subprocess_exec", AsyncMock(return_value=_ErrEnvelopeProc())
    )
    ctx = _make_ctx(tmp_path)
    res_env = await search_tiktok_opencli(ctx, "ai tools")
    assert res_env.ok is False
    assert res_env.error_code == ErrorCode.AUTH_WALL

    # 2. Cursor rejected honestly without calling subprocess
    res_cur = await search_tiktok_opencli(ctx, "ai tools", cursor="2")
    assert res_cur.ok is False
    assert res_cur.error_code == ErrorCode.UNSUPPORTED

    # 3. Official host /t/... shortlink resolves
    async def t_handler(url: str, **_: Any) -> HttpResponse:
        if "/t/ZSrTest" in url:
            return HttpResponse(
                status_code=302,
                url=url,
                headers={"location": "https://www.tiktok.com/@tiktok/video/7710348513128828191"},
                text="",
            )
        return HttpResponse(status_code=200, url=url, headers={}, text="")

    ctx_t = _make_ctx(tmp_path, http=_FakeHttp(t_handler))
    resolved, err, _ = await resolve_tiktok_shortlink(ctx_t, "https://www.tiktok.com/t/ZSrTest/")
    assert err == ErrorCode.NONE
    assert resolved == "https://www.tiktok.com/@tiktok/video/7710348513128828191"


async def test_v041_gnews_rss_decode_relevance_and_partial_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from super_crawl.adapters import tiktok

    gnews_hits = [
        IntelItem(
            platform=Platform.TIKTOK,
            kind="search_hit",
            url="https://news.google.com/rss/articles/CBM_OFFTOPIC?oc=5",
            title="Samsung USDC promo offer - TikTok",
            text="Samsung promo",
            author=AuthorInfo(name="TikTok"),
            published_at="Fri, 27 Nov 2026 16:00:00 GMT",
            strategy_used="gnews_site_tiktok",
        ),
        IntelItem(
            platform=Platform.TIKTOK,
            kind="search_hit",
            url="https://news.google.com/rss/articles/CBM_RELEVANT?oc=5",
            title="Best AI tools for developers #aitools - TikTok",
            text="Best AI tools guide",
            author=AuthorInfo(name="TikTok"),
            published_at="Sat, 28 Nov 2026 15:00:00 GMT",
            strategy_used="gnews_site_tiktok",
        ),
        IntelItem(
            platform=Platform.TIKTOK,
            kind="search_hit",
            url="https://news.google.com/rss/articles/CBM_UNRESOLVED?oc=5",
            title="AI tools workflow tips - TikTok",
            text="AI tools workflow",
            author=AuthorInfo(name="TikTok"),
            published_at="Sun, 29 Nov 2026 10:00:00 GMT",
            strategy_used="gnews_site_tiktok",
        ),
    ]

    async def fake_decode(_ctx: Any, url: str) -> str:
        if "CBM_RELEVANT" in url:
            return "https://www.tiktok.com/@creator/video/7710348513128828191"
        return url

    async def fake_ytdlp(_ctx: Any, url: str, **_: Any) -> ScrapeResult:
        return ScrapeResult(
            ok=True,
            platform=Platform.TIKTOK,
            query_or_url=url,
            items=[
                IntelItem(
                    platform=Platform.TIKTOK,
                    kind="video",
                    id="7710348513128828191",
                    url=url,
                    text="Real full TikTok video caption for AI tools",
                    author=AuthorInfo(name="Creator", handle="creator"),
                    published_at="2026-11-28T15:00:00+00:00",
                    metrics=MetricsInfo(likes=50, views=1000, comments=3, shares=2),
                    strategy_used="yt_dlp_tiktok",
                )
            ],
        )

    monkeypatch.setattr(
        "super_crawl.adapters.gnews.google_news_rss_query", AsyncMock(return_value=gnews_hits)
    )
    monkeypatch.setattr("super_crawl.adapters.gnews.decode_google_news_url", fake_decode)
    monkeypatch.setattr(tiktok, "fetch_tiktok_video_ytdlp", fake_ytdlp)

    ctx = _make_ctx(tmp_path, tiktok_search_backend="web")
    res = await search_tiktok(ctx, "AI tools", limit=5)
    assert res.ok is True
    assert len(res.items) == 2  # Samsung promo dropped!
    assert res.items[0].kind == "video"
    assert res.items[0].id == "7710348513128828191"
    assert res.items[1].kind == "reference"
    assert res.items[1].published_at is None  # feed time moved to extra["feed_published_at"]
    assert res.items[1].extra.get("feed_published_at") == "Sun, 29 Nov 2026 10:00:00 GMT"
    assert res.incomplete is True
    assert res.coverage == "web_index_partial"


# ---------------------------------------------------------------------------
# v0.4.2 Hardening Tests (Bridge Preflight, Generic Captions, Web Errors)
# ---------------------------------------------------------------------------


async def test_v042_opencli_bridge_preflight_fast_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/opencli")
    seen_cmds: list[tuple[Any, ...]] = []

    class _DaemonProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return (
                json.dumps(
                    {
                        "ok": True,
                        "data": {"running": True, "extensionConnected": False},
                    }
                ).encode(),
                b"",
            )

    async def fake_exec(*args: Any, **_: Any) -> _DaemonProc:
        seen_cmds.append(args)
        return _DaemonProc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    ctx = _make_ctx(tmp_path)
    res = await search_tiktok_opencli(ctx, "macOS tips", limit=3)
    assert res.ok is False
    assert res.error_code == ErrorCode.UNSUPPORTED
    assert "extensionConnected=false" in (res.error_message or "")
    assert len(seen_cmds) == 1
    assert seen_cmds[0][1:] == ("daemon", "status")


def test_v042_generic_tiktok_caption_marked_partial() -> None:
    sample = {
        "id": "7530928462639402258",
        "extractor": "TikTok",
        "uploader": "iphone_da_nang_tao_247",
        "description": "",
        "title": "TikTok video #7530928462639402258",
        "timestamp": 1753430925,
    }
    item = normalize_ytdlp_tiktok_entry(sample)
    assert item.extra["completeness"] == "partial"
    assert item.extra["generic_caption"] is True
    assert "description" in item.extra["missing_fields"]
    assert "generic_caption" in item.extra["missing_fields"]
    assert item.tags == []


async def test_v042_gnews_http429_reports_rate_limited_not_no_results(tmp_path: Path) -> None:
    async def rate_limited_http(url: str, **_: Any) -> HttpResponse:
        return HttpResponse(status_code=429, url=url, headers={}, text="Too Many Requests")

    ctx = _make_ctx(tmp_path, http=_FakeHttp(rate_limited_http), tiktok_search_backend="web")
    res = await search_tiktok(ctx, "macOS tips", limit=3)
    assert res.ok is False
    assert res.error_code == ErrorCode.RATE_LIMITED
    assert any(
        pe.provider == "gnews_rss" and pe.code == ErrorCode.RATE_LIMITED
        for pe in res.provider_errors
    )


# ---------------------------------------------------------------------------
# v0.4.3 Chrome Bridge Network/DOM & Muse Tests
# ---------------------------------------------------------------------------


async def test_v043_opencli_stdout_json_error_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from super_crawl.adapters.tiktok_browser import _run_opencli

    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/opencli")

    class _SyntaxErrProc:
        returncode = 1

        async def communicate(self) -> tuple[bytes, bytes]:
            return (
                json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "code": "UNKNOWN",
                            "message": "SyntaxError: Failed to execute 'json' on 'Response': Unexpected end of JSON input",
                            "exitCode": 1,
                        },
                    }
                ).encode(),
                b"",
            )

    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=_SyntaxErrProc()))
    ctx = _make_ctx(tmp_path)
    out, err_code, err_msg = await _run_opencli(
        ctx, ["tiktok", "search", "AI tools", "-f", "json"], "AI tools"
    )
    assert out is None
    assert err_code == ErrorCode.PARSE_ERROR
    assert err_msg and "Unexpected end of JSON input" in err_msg


def test_v043_bridge_search_network_status403_and_dom_fallback() -> None:
    from super_crawl.adapters.tiktok_browser import (
        parse_bridge_search_dom_rows,
        parse_bridge_search_network_body,
    )

    body = {
        "status_code": 403,
        "has_more": 1,
        "cursor": 12,
        "data": [
            {
                "type": 1,
                "item": {
                    "id": "7642672766491135239",
                    "desc": "AI tools workflow 2026 #aitools",
                    "createTime": 1780000000,
                    "author": {"uniqueId": "danvmartell", "nickname": "Dan Martell"},
                    "stats": {
                        "diggCount": 120,
                        "playCount": 3400,
                        "commentCount": 5,
                        "shareCount": 9,
                    },
                },
            }
        ],
    }
    items, next_cur, code, msg = parse_bridge_search_network_body(body, limit=5)
    assert code == ErrorCode.NONE
    assert msg is None
    assert len(items) == 1
    assert items[0].strategy_used == "browser_network"
    assert items[0].metrics.views == 3400
    assert next_cur == "12"

    dom_items = parse_bridge_search_dom_rows(
        [
            {
                "href": "https://www.tiktok.com/@matt.elior/video/7695584552596622599",
                "visible_link_text": "32.3K",
            }
        ]
    )
    assert len(dom_items) == 1
    assert dom_items[0].strategy_used == "browser_dom"
    assert dom_items[0].published_at is None
    assert dom_items[0].metrics.views is None  # visible text must NEVER become views
    assert dom_items[0].extra["visible_link_text"] == "32.3K"
    assert dom_items[0].extra["completeness"] == "partial"


def test_v043_bridge_comments_network_0_replies_cursor_auth_and_dom() -> None:
    from super_crawl.adapters.tiktok_api import (
        parse_bridge_comments_dom_rows,
        parse_bridge_comments_network_body,
    )

    bridge_ids = [
        "7074789206867084078",
        "7279840335575302918",
        "7260650496816612123",
        "7074717288016266026",
        "7159209995492688645",
        "7083413871780348673",
        "7110465795592274734",
    ]
    sample_body = {
        "status_code": 0,
        "has_more": 1,
        "cursor": 20,
        "total": 7,
        "comments": [
            {
                "cid": cid,
                "text": f"comment {i}",
                "create_time": 1647220000 + i,
                "digg_count": i,
                "reply_comment_total": 1 if i == 0 else 0,
                "reply_id": "7074789206867084078" if i == 1 else "0",
                "user": {"unique_id": f"u{i}", "nickname": f"User {i}"},
            }
            for i, cid in enumerate(bridge_ids)
        ],
    }
    items, next_cur, has_more, code, _ = parse_bridge_comments_network_body(
        sample_body, "7074717081563942186", limit=20
    )
    assert code == ErrorCode.NONE
    assert [it.id for it in items] == bridge_ids
    assert items[0].strategy_used == "browser_network"
    assert items[1].extra["parent_comment_id"] == "7074789206867084078"
    assert has_more is True and next_cur == "20"

    # 0 comments -> NO_RESULTS
    empty_items, cur2, _, empty_code, _ = parse_bridge_comments_network_body(
        {"status_code": 0, "comments": [], "has_more": 0}, "7074717081563942186"
    )
    assert empty_items == [] and cur2 is None and empty_code == ErrorCode.NO_RESULTS

    # status_code 8 login wall -> AUTH_WALL
    _, _, _, auth_code, _ = parse_bridge_comments_network_body(
        {"status_code": 8, "status_msg": "login required", "comments": []}, "7074717081563942186"
    )
    assert auth_code == ErrorCode.AUTH_WALL

    # DOM fallback marks incomplete and omits timestamps
    dom_c = parse_bridge_comments_dom_rows(
        [{"author": "carlos_bruh3", "text": "First"}], "7074717081563942186"
    )
    assert len(dom_c) == 1
    assert dom_c[0].strategy_used == "browser_dom"
    assert dom_c[0].published_at is None
    assert dom_c[0].extra["completeness"] == "partial"


async def test_v043_tiktokapi_auth_wall_falls_back_to_chrome_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from super_crawl.adapters import tiktok_api

    class FailingApi:
        async def __aenter__(self) -> FailingApi:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def create_sessions(self, **kwargs: Any) -> None:
            raise RuntimeError("TikTok returned empty response / bot challenge")

    monkeypatch.setattr(
        tiktok_api.importlib, "import_module", lambda name: SimpleNamespace(TikTokApi=FailingApi)
    )
    bridge_ok = ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url="https://www.tiktok.com/@davidteathercodes/video/7074717081563942186",
        items=[
            normalize_tiktok_comment(
                {
                    "cid": "7074789206867084078",
                    "text": "First",
                    "user": {"unique_id": "carlos_bruh3"},
                },
                "7074717081563942186",
                strategy="browser_network",
            )
        ],
        strategy_used="browser_network",
    )
    monkeypatch.setattr(
        tiktok_api, "fetch_tiktok_comments_chrome_bridge", AsyncMock(return_value=bridge_ok)
    )
    ctx = _make_ctx(tmp_path, tiktok_ms_token="dummy_token")
    res = await fetch_tiktok_comments(
        ctx,
        "7074717081563942186",
        "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186",
    )
    assert res.ok is True
    assert res.strategy_used == "browser_network"
    assert any(
        pe.provider == "tiktok_api" and pe.code == ErrorCode.AUTH_WALL for pe in res.provider_errors
    )


async def test_v043_muse_config_and_status_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from super_crawl.cli import app
    from super_crawl.mcp_server import super_crawl_status

    cfg_res = CliRunner().invoke(app, ["mcp-config", "--client", "muse"])
    assert cfg_res.exit_code == 0
    parsed_cfg = json.loads(cfg_res.stdout)
    assert "muse_local_mcp_stdio" in parsed_cfg
    assert "muse_online_mcp_stdio" in parsed_cfg
    assert "muse_online_streamable_http" in parsed_cfg

    monkeypatch.setattr(
        "super_crawl.adapters.tiktok_browser.get_opencli_bridge_info",
        AsyncMock(
            return_value={
                "installed": True,
                "running": True,
                "bridge_connected": True,
                "daemon_version": "2.0.3",
                "extension_version": "1.0.27",
                "error": None,
            }
        ),
    )
    status_json = json.loads(await super_crawl_status())
    assert status_json["name"] == "super-crawl"
    assert status_json["version"] == "0.7.0"
    assert status_json["tools_count"] == 16
    assert status_json["mode"] == "local-bridge"
    assert status_json["tiktok"]["opencli_bridge_connected"] is True


@pytest.mark.asyncio
async def test_search_tiktok_preserves_browser_network_strategy_and_opencli_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When OpenCLI fails with PARSE_ERROR and Bridge returns browser_network, preserve both."""
    from super_crawl.adapters import tiktok as tt_mod

    fallback_item = IntelItem(
        platform=Platform.TIKTOK,
        kind="video",
        id="7700000000000000001",
        url="https://www.tiktok.com/@tester/video/7700000000000000001",
        text="AI workflow tips",
        published_at="2026-11-29T00:00:00Z",
        strategy_used="browser_network",
    )

    async def fake_opencli_search(ctx, query: str, *, limit: int = 15, cursor: str | None = None):
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=query,
            error_code=ErrorCode.PARSE_ERROR,
            error_message="SyntaxError: Unexpected end of JSON input",
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok",
                    code=ErrorCode.PARSE_ERROR,
                    message="SyntaxError: Unexpected end of JSON input",
                )
            ],
        )

    async def fake_bridge_search(ctx, query: str, *, limit: int = 15, cursor: str | None = None):
        return ScrapeResult(
            ok=True,
            platform=Platform.TIKTOK,
            query_or_url=query,
            items=[fallback_item],
            strategy_used="browser_network",
            coverage="global",
            degraded=False,
            provider_errors=[
                ProviderError(
                    provider="opencli_tiktok",
                    code=ErrorCode.PARSE_ERROR,
                    message="SyntaxError: Unexpected end of JSON input",
                )
            ],
        )

    async def fake_search_opencli_with_bridge(
        ctx, query: str, *, limit: int = 15, cursor: str | None = None
    ):
        err_res = await fake_opencli_search(ctx, query, limit=limit, cursor=cursor)
        assert not err_res.ok
        return await fake_bridge_search(ctx, query, limit=limit, cursor=cursor)

    monkeypatch.setattr(tt_mod, "search_tiktok_opencli", fake_search_opencli_with_bridge)
    ctx = _make_ctx(tmp_path, tiktok_enrich_top=0)
    res = await tt_mod.search_tiktok(ctx, "AI tools", backend="browser", limit=5)
    assert res.ok is True
    assert res.strategy_used == "browser_network"
    assert res.degraded is False
    assert any(
        e.provider == "opencli_tiktok" and e.code == ErrorCode.PARSE_ERROR
        for e in res.provider_errors
    )


@pytest.mark.asyncio
async def test_v043_bridge_empty_http200_and_slider_captcha_returns_auth_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 200 with body=None and puzzle slider DOM must classify as AUTH_WALL, not PARSE_ERROR."""
    from super_crawl.adapters import tiktok_api as tt_api_mod

    monkeypatch.setattr(
        tt_api_mod,
        "get_opencli_bridge_info",
        AsyncMock(
            return_value={
                "installed": True,
                "running": True,
                "bridge_connected": True,
                "daemon_version": "2.0.3",
                "extension_version": "1.0.27",
                "error": None,
            }
        ),
    )

    async def fake_browser(ctx, args: list[str], *, timeout_sec: float = 12.0):
        cmd = args[0] if args else ""
        if cmd in ("open", "wait", "click", "close"):
            return {"ok": True, "data": {}}, ErrorCode.NONE, None
        if cmd == "network" and "--detail" in args:
            return {"ok": True, "data": {"key": args[2], "body": None}}, ErrorCode.NONE, None
        if cmd == "network":
            return (
                {
                    "ok": True,
                    "data": {
                        "entries": [
                            {
                                "key": "GET www.tiktok.com/api/comment/list/",
                                "status": 200,
                                "url": "https://www.tiktok.com/api/comment/list/?aweme_id=7074717081563942186",
                            }
                        ]
                    },
                },
                ErrorCode.NONE,
                None,
            )
        if cmd == "eval":
            return (
                {
                    "ok": True,
                    "data": json.dumps({"loginWall": True, "noCommentsText": False, "rows": []}),
                },
                ErrorCode.NONE,
                None,
            )
        return None, ErrorCode.UNSUPPORTED, "unexpected command"

    monkeypatch.setattr(tt_api_mod, "run_opencli_browser_json", fake_browser)
    ctx = _make_ctx(tmp_path)
    res = await tt_api_mod.fetch_tiktok_comments_chrome_bridge(
        ctx,
        "7074717081563942186",
        "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186",
        limit=20,
    )
    assert res.ok is False
    assert res.error_code == ErrorCode.AUTH_WALL
    assert any(
        pe.provider == "chrome_bridge_comments" and pe.code == ErrorCode.AUTH_WALL
        for pe in res.provider_errors
    )


def test_v044_comment_url_uses_video_owner_not_commenter_handle() -> None:
    """Comment item URL must point to canonical video URL #comment-<cid>, keeping commenter in author."""
    from super_crawl.adapters.tiktok_api import (
        parse_bridge_comments_dom_rows,
        parse_bridge_comments_network_body,
    )

    video_id = "7074717081563942186"
    source_video_url = (
        "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186?is_from_webapp=1#old"
    )
    raw_comment = {
        "cid": "7279840335575302918",
        "text": "nice vid",
        "create_time": 1694969925,
        "digg_count": 1,
        "user": {"unique_id": "gabrielllvc", "nickname": "gabriel"},
    }

    with_url = normalize_tiktok_comment(
        raw_comment, video_id, strategy="browser_network", video_url=source_video_url
    )
    assert (
        with_url.url
        == "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186#comment-7279840335575302918"
    )
    assert with_url.author is not None
    assert with_url.author.handle == "gabrielllvc"
    assert with_url.author.url == "https://www.tiktok.com/@gabrielllvc"

    without_url = normalize_tiktok_comment(raw_comment, video_id, strategy="tiktok_api")
    assert (
        without_url.url
        == "https://www.tiktok.com/@i/video/7074717081563942186#comment-7279840335575302918"
    )

    net_items, _, _, err_c, _ = parse_bridge_comments_network_body(
        {"status_code": 0, "comments": [raw_comment], "has_more": False},
        video_id,
        video_url=source_video_url,
    )
    assert err_c == ErrorCode.NONE
    assert (
        net_items[0].url
        == "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186#comment-7279840335575302918"
    )

    dom_items = parse_bridge_comments_dom_rows(
        [{"text": "nice vid", "author": "gabriel"}],
        video_id,
        video_url=source_video_url,
    )
    assert dom_items[0].url == "https://www.tiktok.com/@davidteathercodes/video/7074717081563942186"
