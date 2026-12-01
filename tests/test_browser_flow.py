from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from super_crawl.adapters.base import AdapterContext
from super_crawl.browser_flow import BrowserFlow, FlowError, collect, ingest_comments
from super_crawl.captcha.store import CheckpointStore
from super_crawl.config import OmniConfig
from super_crawl.models import ErrorCode

URL = "https://www.tiktok.com/@owner/video/12345"


def body(ids, *, cursor=20, more=False, replies=False):
    return {
        "status_code": 0,
        "cursor": cursor,
        "has_more": int(more),
        "comments": [
            {
                "cid": str(i),
                "text": f"text-{i}",
                "user": {"unique_id": "viewer"},
                "reply_comment_total": 2 if replies else 0,
                "reply_comment": [{"cid": str(i) + "1", "text": "preview"}] if replies else [],
            }
            for i in ids
        ],
    }


@pytest.fixture
def context(tmp_path):
    return AdapterContext(config=OmniConfig(home_dir=tmp_path), http=None)


async def test_buffer_pagination_no_loss_replay_and_scope(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    upstream = AsyncMock(return_value=body(range(8)))
    monkeypatch.setattr(BrowserFlow, "next_body", upstream)
    ids = []
    cursor = None
    for n in range(4):
        result = await collect(context, "comments", URL, limit=2, cursor=cursor)
        assert result.ok
        ids.extend(i.id for i in result.items)
        if n == 1:
            replay = await collect(context, "comments", URL, limit=2, cursor=cursor)
            assert [i.id for i in replay.items] == [i.id for i in result.items]
        cursor = result.next_cursor
        assert bool(cursor) == (n < 3)
    assert ids == [str(i) for i in range(8)]
    assert upstream.await_count == 1


async def test_root_and_reply_preview_dedup(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    calls = []

    async def next_body(self, parent):
        calls.append(parent["id"] if parent else None)
        return body([11, 12]) if parent else body([1], replies=True)

    monkeypatch.setattr(BrowserFlow, "next_body", next_body)
    result = await collect(context, "comments", URL, include_replies=True, limit=100)
    assert [i.id for i in result.items] == ["1", "11", "12"]
    assert [i.extra.get("parent_comment_id") for i in result.items] == [None, "1", "1"]
    assert all(i.url.startswith(URL + "#comment-") for i in result.items)
    assert not result.incomplete
    assert result.progress["replies_collected"] == 2
    assert calls == [None, "1"]


async def test_failure_keeps_checkpoint_and_resume_does_not_reopen(context, monkeypatch):
    starts = []

    async def start(self):
        starts.append(self.state["started"])
        self.state["started"] = True

    async def blocked(self, parent):
        raise FlowError(ErrorCode.CAPTCHA_REQUIRED, "captcha_key_missing")

    monkeypatch.setattr(BrowserFlow, "start", start)
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "next_body", blocked)
    first = await collect(context, "comments", URL)
    assert first.error_code == ErrorCode.CAPTCHA_REQUIRED
    assert first.incomplete and first.next_cursor
    monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(return_value=body([1, 2])))
    second = await collect(context, "comments", URL, cursor=first.next_cursor)
    assert second.ok and not second.incomplete
    assert starts == [False, True]


def test_schema_invalid_is_not_empty(context):
    store = CheckpointStore(context.config)
    _, state = store.create("comments", URL, False)
    for invalid in ({"status_code": 0}, {"comments": {}}):
        with pytest.raises(FlowError) as e:
            ingest_comments(state, invalid)
        assert e.value.code == ErrorCode.PARSE_ERROR


async def test_unresolved_reply_does_not_starve_other_threads(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())
    roots = body([1, 2], replies=True)
    for root in roots["comments"]:
        root["reply_comment"] = []
        root["reply_comment_total"] = 1
    _, state = CheckpointStore(context.config).create("comments", URL, True)
    ingest_comments(state, roots)
    store = CheckpointStore(context.config)
    store.save(state)

    async def next_body(self, parent):
        if parent["id"] == "1":
            raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "reply_thread_ambiguous")
        return body([21])

    monkeypatch.setattr(BrowserFlow, "next_body", next_body)
    first = await collect(
        context,
        "comments",
        URL,
        include_replies=True,
        limit=100,
        max_pages=3,
        cursor=store.token(state),
    )
    assert [item.id for item in first.items] == ["1", "2", "21"]
    assert first.incomplete and first.next_cursor
    assert first.progress["threads_pending"] == 1
    assert first.progress["thread_errors"] == [
        {"parent_comment_id": "1", "reason": "reply_thread_ambiguous"}
    ]
    replay = await collect(
        context, "comments", URL, include_replies=True, limit=100, cursor=store.token(state)
    )
    assert [item.id for item in replay.items] == ["1", "2", "21"]
    monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(return_value=body([11])))
    final = await collect(
        context, "comments", URL, include_replies=True, limit=100, cursor=first.next_cursor
    )
    assert [item.id for item in final.items] == ["11"]
    assert not final.incomplete and final.next_cursor is None


async def test_single_source_mcp_preserves_parse_error(tmp_path, monkeypatch):
    from super_crawl.mcp_server import SearchInput, super_crawl_search

    monkeypatch.setenv("SUPER_CRAWL_HOME", str(tmp_path))
    monkeypatch.setattr(
        "super_crawl.adapters.tiktok_browser.get_opencli_bridge_info",
        AsyncMock(return_value={"bridge_connected": True}),
    )
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())
    monkeypatch.setattr(
        BrowserFlow, "next_body", AsyncMock(return_value={"status_code": 0, "data": {}})
    )
    result = json.loads(
        await super_crawl_search(
            SearchInput(
                query="AI",
                sources=["tiktok"],
                backend="browser",
                response_format="json",
                use_cache=False,
            )
        )
    )
    assert result["ok"] is False
    assert result["error_code"] == "PARSE_ERROR"
    assert result["error_message"] == "search_schema_invalid"


async def test_search_buffer_does_not_skip_upstream_tail(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    response = {
        "status_code": 0,
        "has_more": False,
        "cursor": 12,
        "data": [
            {"type": 1, "item": {"id": str(i), "url": f"https://www.tiktok.com/@o/video/{i}"}}
            for i in range(12)
        ],
    }
    upstream = AsyncMock(return_value=response)
    monkeypatch.setattr(BrowserFlow, "next_body", upstream)
    first = await collect(context, "search", "AI", limit=5)
    second = await collect(context, "search", "AI", limit=5, cursor=first.next_cursor)
    third = await collect(context, "search", "AI", limit=5, cursor=second.next_cursor)
    assert len({i.id for r in [first, second, third] for i in r.items}) == 12
    assert third.next_cursor is None
    assert upstream.await_count == 1


async def test_wrong_scope_and_numeric_cursor_never_restarts(context, monkeypatch):
    start = AsyncMock()
    monkeypatch.setattr(BrowserFlow, "start", start)
    bad = await collect(context, "comments", URL, cursor="20")
    assert bad.error_code == ErrorCode.UNSUPPORTED
    start.assert_not_awaited()


async def test_query_string_video_url_matches_aweme_id_and_canonicalizes(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    url_with_query = f"{URL}?is_from_webapp=1&sender_device=pc#old"
    flow_capture = [
        {
            "key": "k1",
            "url": "https://www.tiktok.com/api/comment/list/?aweme_id=12345&cursor=0",
            "status": 200,
            "body": body([101, 102], cursor=2, more=False),
        }
    ]

    async def fake_start(self):
        self.capture = type("_Cap", (), {"entries": flow_capture})()
        self.state["started"] = True

    monkeypatch.setattr(BrowserFlow, "start", fake_start)
    monkeypatch.setattr(BrowserFlow, "check", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())
    res = await collect(context, "comments", url_with_query, limit=10)
    assert res.ok
    assert [i.id for i in res.items] == ["101", "102"]
    assert res.items[0].extra["parent_video_id"] == "12345"
    assert res.items[0].url == f"{URL}#comment-101"


async def test_buffered_drain_skips_browser_start_and_tracks_stop_reasons(context, monkeypatch):
    starts = 0

    async def fake_start(self):
        nonlocal starts
        starts += 1
        self.state["started"] = True

    monkeypatch.setattr(BrowserFlow, "start", fake_start)
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(return_value=body(range(8))))

    first = await collect(context, "comments", URL, limit=2)
    assert first.ok and first.progress["stop_reason"] == "limit_reached"
    second = await collect(context, "comments", URL, limit=2, cursor=first.next_cursor)
    assert second.ok and second.progress["stop_reason"] == "limit_reached"
    third = await collect(context, "comments", URL, limit=2, cursor=second.next_cursor)
    assert third.ok and third.progress["stop_reason"] == "limit_reached"
    fourth = await collect(context, "comments", URL, limit=2, cursor=third.next_cursor)
    assert fourth.ok and fourth.progress["stop_reason"] == "complete"
    assert fourth.next_cursor is None
    assert starts == 1

    store = CheckpointStore(context.config)
    rows = store.connect().execute("SELECT state FROM flows").fetchall()
    assert json.loads(rows[-1][0])["closed"] is True

    # Page limit stop_reason when max_pages=1 exhausted before reaching limit
    monkeypatch.setattr(
        BrowserFlow, "next_body", AsyncMock(return_value=body([90, 91], cursor=2, more=True))
    )
    limited = await collect(context, "comments", URL, limit=10, max_pages=1)
    assert limited.ok
    assert limited.progress["stop_reason"] == "page_limit"


def test_zero_reply_comments_not_queued_in_threads(context):
    store = CheckpointStore(context.config)
    _, state = store.create("comments", URL, True)
    ingest_comments(state, body([1, 2], replies=False))
    assert state["threads"] == []


async def test_search_check_allows_plus_query_and_search_top(context, monkeypatch):
    state = {"operation": "search", "target": "C++", "session": "s1"}
    flow = BrowserFlow(context, state, CheckpointStore(context.config))
    monkeypatch.setattr(
        flow,
        "evaluate",
        AsyncMock(
            return_value={
                "url": "https://www.tiktok.com/search/top?q=C%2B%2B",
                "login": False,
                "captcha": False,
            }
        ),
    )
    await flow.check()


async def test_search_auto_falls_back_when_stateful_unsupported_but_os1_never_falls_back(
    context, monkeypatch
):
    from super_crawl.adapters import tiktok as tt_mod
    from super_crawl.adapters import tiktok_browser as tb_mod

    monkeypatch.setattr(
        tb_mod,
        "get_opencli_bridge_info",
        AsyncMock(return_value={"bridge_connected": True}),
    )
    monkeypatch.setattr(
        "super_crawl.browser_flow.collect",
        AsyncMock(
            return_value=tt_mod.ScrapeResult(
                ok=False,
                platform=tt_mod.Platform.TIKTOK,
                query_or_url="AI",
                error_code=ErrorCode.UNSUPPORTED,
                error_message="cdp unreachable",
            )
        ),
    )
    fallback_spy = AsyncMock(
        return_value=tt_mod.ScrapeResult(
            ok=True,
            platform=tt_mod.Platform.TIKTOK,
            query_or_url="AI",
            strategy_used="opencli_tiktok",
            items=[
                tt_mod.IntelItem(
                    platform=tt_mod.Platform.TIKTOK,
                    kind="video",
                    id="7700",
                    url="https://www.tiktok.com/@a/video/7700",
                    published_at="2026-11-30T00:00:00Z",
                )
            ],
        )
    )
    monkeypatch.setattr(tt_mod, "search_tiktok_opencli", fallback_spy)

    auto_res = await tt_mod.search_tiktok(context, "AI", backend="auto", limit=5)
    assert auto_res.ok and fallback_spy.await_count == 1

    os1_res = await tt_mod.search_tiktok(
        context, "AI", backend="auto", cursor="os1_" + "a" * 32 + "_1", limit=5
    )
    assert not os1_res.ok and os1_res.error_code == ErrorCode.UNSUPPORTED
    assert fallback_spy.await_count == 1


def test_router_archives_os1_items_without_ttl_caching_and_store_prunes_expired(tmp_path):
    from super_crawl.models import IntelItem, Platform, ScrapeResult
    from super_crawl.router import OmniClient

    client = OmniClient(OmniConfig(home_dir=tmp_path))
    item = IntelItem(
        platform=Platform.TIKTOK,
        kind="comment",
        id="c1",
        url=f"{URL}#comment-c1",
        text="hello archived",
    )
    res = ScrapeResult(
        ok=True,
        platform=Platform.TIKTOK,
        query_or_url=URL,
        items=[item],
        next_cursor="os1_" + "b" * 32 + "_1",
    )
    client._cache_and_archive("ttl-key", URL, res, use_cache=True)
    assert client.cache.get("ttl-key") is None
    assert client.cache.search_archive("hello archived", limit=5)

    store = CheckpointStore(client.config)
    _, expired_closed = store.create("comments", URL, False)
    expired_closed["expires"] = 1.0
    expired_closed["closed"] = True
    store.save(expired_closed)
    assert store.prune_expired() == 1
    _, active = store.create("comments", URL, False)
    # Also verify lazy prune inside create() cleans up expired rows automatically.
    expired_closed["id"] = "deadbeef" * 4
    store.save(expired_closed)
    store.create("comments", URL, False)
    assert (
        len(
            store.connect()
            .execute("SELECT id FROM flows WHERE id=?", (expired_closed["id"],))
            .fetchall()
        )
        == 0
    )
    assert store.load(store.token(active), "comments", URL, False)["id"] == active["id"]


async def test_s1_ingest_search_mixed_403_and_error_classifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: Mixed HTTP200/status_code=403 with valid items returns degraded items + cursor; empty/auth walls still fail."""
    from super_crawl.adapters import tiktok_browser as tb_mod
    from super_crawl.browser_flow import ingest_search
    from super_crawl.mcp_server import SearchInput, super_crawl_search

    page1 = {
        "status_code": 403,
        "status_msg": "partial upstream warning",
        "has_more": True,
        "cursor": 12,
        "data": [
            {
                "type": 1,
                "item": {
                    "id": str(7100 + i),
                    "desc": f"AI tool {i}",
                    "createTime": 1796000000 + i,
                    "author": {"uniqueId": f"u{i}"},
                },
            }
            for i in range(3)
        ],
    }
    page2 = {
        "status_code": 0,
        "has_more": False,
        "cursor": 24,
        "data": [
            {
                "type": 1,
                "item": {
                    "id": str(7200 + i),
                    "desc": f"AI tool p2 {i}",
                    "createTime": 1796000100 + i,
                    "author": {"uniqueId": f"v{i}"},
                },
            }
            for i in range(2)
        ],
    }

    ctx = AdapterContext(config=OmniConfig(home_dir=tmp_path), http=None)
    store = CheckpointStore(ctx.config)

    # 1) Empty 403 -> UPSTREAM_UNAVAILABLE (not NO_RESULTS, not fake success)
    _, s_empty = store.create("search", "AI tools", False)
    with pytest.raises(FlowError) as err_empty:
        ingest_search(s_empty, {"status_code": 403, "data": []})
    assert err_empty.value.code == ErrorCode.UPSTREAM_UNAVAILABLE

    # 2) Explicit auth/captcha envelope even if items present -> AUTH_WALL
    _, s_auth = store.create("search", "AI tools", False)
    with pytest.raises(FlowError) as err_auth:
        ingest_search(s_auth, {**page1, "status_code": 8, "status_msg": "login required"})
    assert err_auth.value.code == ErrorCode.AUTH_WALL

    _, s_cap = store.create("search", "AI tools", False)
    with pytest.raises(FlowError) as err_cap:
        ingest_search(s_cap, {**page1, "status_msg": "Please verify captcha"})
    assert err_cap.value.code == ErrorCode.CAPTCHA_REQUIRED

    # 3) Clean status_code=0 -> ok, not degraded, no provider_errors
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(return_value=page2))
    clean_res = await collect(ctx, "search", "AI tools", limit=5)
    assert clean_res.ok and clean_res.degraded is False and clean_res.provider_errors == []

    # 4) Full MCP tool path for S1 mixed 403 page 1 -> resume page 2 with distinct IDs
    monkeypatch.setenv("SUPER_CRAWL_HOME", str(tmp_path))
    monkeypatch.setattr(
        tb_mod, "get_opencli_bridge_info", AsyncMock(return_value={"bridge_connected": True})
    )
    monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(side_effect=[page1, page2]))
    raw_m1 = await super_crawl_search(
        SearchInput(
            query="AI tools",
            sources=["tiktok"],
            backend="browser",
            limit_per_source=5,
            max_pages=1,
            response_format="json",
            use_cache=False,
        )
    )
    m1 = json.loads(raw_m1)
    assert m1["ok"] is True
    assert m1["degraded"] is True
    assert any("upstream_search_status_code=403" in pe["message"] for pe in m1["provider_errors"])
    assert len(m1["items"]) == 3
    assert m1["next_cursor"].startswith("os1_")

    raw_m2 = await super_crawl_search(
        SearchInput(
            query="AI tools",
            sources=["tiktok"],
            backend="browser",
            cursor=m1["next_cursor"],
            limit_per_source=5,
            max_pages=1,
            response_format="json",
            use_cache=False,
        )
    )
    m2 = json.loads(raw_m2)
    ids1 = {it["id"] for it in m1["items"]}
    ids2 = {it["id"] for it in m2["items"]}
    assert m2["ok"] is True and len(ids2) == 2 and ids1.isdisjoint(ids2)


async def test_s2_invalid_and_numeric_cursors_reject_without_legacy_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2: Stateful comments & search reject numeric/invalid/expired/mismatched cursors without falling back to legacy."""
    from super_crawl.adapters import tiktok as tt_mod
    from super_crawl.adapters import tiktok_browser as tb_mod
    from super_crawl.mcp_server import (
        CommentsInput,
        SearchInput,
        super_crawl_comments,
        super_crawl_search,
    )

    monkeypatch.setenv("SUPER_CRAWL_HOME", str(tmp_path))
    monkeypatch.setattr(
        tb_mod, "get_opencli_bridge_info", AsyncMock(return_value={"bridge_connected": True})
    )
    legacy_comments_spy = AsyncMock()
    legacy_search_spy = AsyncMock()
    monkeypatch.setattr(tt_mod, "fetch_tiktok_comments", legacy_comments_spy)
    monkeypatch.setattr(tt_mod, "search_tiktok_opencli", legacy_search_spy)

    # Seed expired & wrong-target/scope valid checkpoints
    cfg = OmniConfig(home_dir=tmp_path)
    store = CheckpointStore(cfg)
    tok_expired, st_exp = store.create("comments", URL, False)
    st_exp["expires"] = 1.0
    store.save(st_exp)
    tok_other_url, _ = store.create("comments", "https://www.tiktok.com/@other/video/999", False)
    tok_root_only, _ = store.create("comments", URL, False)

    for bad_cur in ("20", "40", "os1_bad", tok_expired, tok_other_url, tok_root_only):
        raw = await super_crawl_comments(
            CommentsInput(
                url=URL,
                limit=2,
                cursor=bad_cur,
                include_replies=(bad_cur == tok_root_only),
                response_format="json",
                use_cache=False,
            )
        )
        parsed = json.loads(raw)
        assert parsed["ok"] is False
        assert parsed["error_code"] == ErrorCode.UNSUPPORTED.value
        assert parsed["items"] == []

    assert legacy_comments_spy.await_count == 0

    # Same S2 guard for search via MCP & adapter
    tok_search_other, _ = store.create("search", "other query", False)
    for bad_s_cur in ("12", "24", "os1_bad", tok_search_other):
        raw_s = await super_crawl_search(
            SearchInput(
                query="AI tools",
                sources=["tiktok"],
                backend="auto",
                cursor=bad_s_cur,
                limit_per_source=5,
                response_format="json",
                use_cache=False,
            )
        )
        parsed_s = json.loads(raw_s)
        assert parsed_s["ok"] is False
        assert parsed_s["error_code"] == ErrorCode.UNSUPPORTED.value
        assert parsed_s["items"] == []

    assert legacy_search_spy.await_count == 0

    # Explicit service URL retains its own numeric cursor contract
    svc_spy = AsyncMock(
        return_value=tt_mod.ScrapeResult(
            ok=True,
            platform=tt_mod.Platform.TIKTOK,
            query_or_url=URL,
            strategy_used="tiktok_service",
            items=[],
        )
    )
    monkeypatch.setattr(tt_mod, "fetch_tiktok_comments", svc_spy)
    svc_ctx = AdapterContext(
        config=OmniConfig(home_dir=tmp_path, tiktok_service_url="https://svc.local"), http=None
    )
    await tt_mod.fetch_tiktok_comments_by_url(svc_ctx, URL, limit=5, cursor="25")
    assert svc_spy.await_count == 1


async def test_n1_captcha_vs_login_expired_rate_limit_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N1: Envelope CAPTCHA classifies as CAPTCHA_REQUIRED with retry_after; bare verify/login stays AUTH_WALL."""
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())

    ctx = AdapterContext(config=OmniConfig(home_dir=tmp_path), http=None)

    async def run_case(payload: dict) -> Any:
        monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(return_value=payload))
        return await collect(ctx, "search", "AI tools", limit=5, max_pages=1)

    res_cap = await run_case(
        {"status_code": 403, "status_msg": "Please verify captcha", "data": []}
    )
    assert res_cap.error_code == ErrorCode.CAPTCHA_REQUIRED
    assert res_cap.incomplete is True
    assert res_cap.next_cursor is not None
    assert res_cap.progress["retry_after"] is not None

    # Bare "verify" for account/login verification must NOT be conflated with CAPTCHA
    res_verify_login = await run_case(
        {"status_code": 403, "status_msg": "Please verify your login", "data": []}
    )
    assert res_verify_login.error_code == ErrorCode.AUTH_WALL
    assert res_verify_login.progress["retry_after"] is None

    res_login = await run_case({"status_code": 8, "status_msg": "login required", "data": []})
    assert res_login.error_code == ErrorCode.AUTH_WALL
    assert res_login.progress["retry_after"] is None

    res_exp = await run_case({"status_code": 401, "status_msg": "session expired", "data": []})
    assert res_exp.error_code == ErrorCode.SESSION_EXPIRED
    assert res_exp.progress["retry_after"] is None

    res_rl = await run_case({"status_code": 429, "status_msg": "rate limit exceeded", "data": []})
    assert res_rl.error_code == ErrorCode.RATE_LIMITED
    assert res_rl.progress["retry_after"] is None


async def test_n2_empty_and_nonvideo_search_pages_preserve_cursor_and_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N2: Empty/type=2 search page with has_more=1 & progressing cursor preserves cursor instead of fake complete."""
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "command", AsyncMock())

    ctx = AdapterContext(config=OmniConfig(home_dir=tmp_path), http=None)
    page_empty = {"status_code": 0, "data": [], "cursor": 12, "has_more": 1}
    page_nonvideo = {
        "status_code": 0,
        "data": [{"type": 2, "user_list": []}],
        "cursor": 12,
        "has_more": 1,
    }
    page_videos = {
        "status_code": 0,
        "cursor": 24,
        "has_more": 0,
        "data": [
            {
                "type": 1,
                "item": {
                    "id": "8100",
                    "desc": "Page 2 video",
                    "createTime": 1796000200,
                    "author": {"uniqueId": "p2user"},
                },
            }
        ],
    }

    # 1) max_pages=2 advances cleanly past empty page 1 and non-video page 1
    for p1 in (page_empty, page_nonvideo):
        monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(side_effect=[p1, page_videos]))
        res = await collect(ctx, "search", "AI tools", limit=5, max_pages=2)
        assert res.ok is True
        assert [i.id for i in res.items] == ["8100"]
        assert res.incomplete is False
        assert res.next_cursor is None
        assert res.progress["stop_reason"] == "complete"

    # 2) max_pages=1 stops with incomplete=True, page_limit, valid cursor -> resume returns page 2
    for p1 in (page_empty, page_nonvideo):
        monkeypatch.setattr(BrowserFlow, "next_body", AsyncMock(side_effect=[p1, page_videos]))
        r1 = await collect(ctx, "search", "AI tools", limit=5, max_pages=1)
        assert r1.ok is False
        assert r1.error_code == ErrorCode.NO_RESULTS
        assert r1.incomplete is True
        assert r1.progress["roots_complete"] is False
        assert r1.progress["stop_reason"] == "page_limit"
        assert r1.next_cursor and r1.next_cursor.startswith("os1_")

        r2 = await collect(ctx, "search", "AI tools", limit=5, cursor=r1.next_cursor, max_pages=1)
        assert r2.ok is True
        assert [i.id for i in r2.items] == ["8100"]
        assert r2.incomplete is False
        assert r2.progress["stop_reason"] == "complete"

    # 3) has_more=0 + empty data ends honestly as complete
    monkeypatch.setattr(
        BrowserFlow,
        "next_body",
        AsyncMock(return_value={"status_code": 0, "data": [], "cursor": 0, "has_more": 0}),
    )
    r_done = await collect(ctx, "search", "AI tools", limit=5, max_pages=1)
    assert r_done.ok is False and r_done.error_code == ErrorCode.NO_RESULTS
    assert r_done.incomplete is False and r_done.next_cursor is None
    assert r_done.progress["stop_reason"] == "complete"

    # 4) Stuck cursor with has_more=1 stops with cursor_no_progress
    monkeypatch.setattr(
        BrowserFlow,
        "next_body",
        AsyncMock(return_value={"status_code": 0, "data": [], "cursor": 0, "has_more": 1}),
    )
    r_stuck = await collect(ctx, "search", "AI tools", limit=5, max_pages=1)
    assert r_stuck.error_code == ErrorCode.UPSTREAM_UNAVAILABLE
    assert r_stuck.progress["stop_reason"] == "cursor_no_progress"

    # 5) Invalid data container schema raises PARSE_ERROR
    monkeypatch.setattr(
        BrowserFlow,
        "next_body",
        AsyncMock(return_value={"status_code": 0, "data": {}, "has_more": 0}),
    )
    r_bad = await collect(ctx, "search", "AI tools", limit=5, max_pages=1)
    assert r_bad.error_code == ErrorCode.PARSE_ERROR


async def test_reply_advertised_vs_collected_discrepancy_telemetry(context, monkeypatch):
    monkeypatch.setattr(BrowserFlow, "start", AsyncMock())
    monkeypatch.setattr(BrowserFlow, "disconnect", AsyncMock())

    roots_mismatch = body([1], replies=True)
    roots_mismatch["comments"][0]["reply_comment"] = []
    roots_mismatch["comments"][0]["reply_comment_total"] = 5
    roots_mismatch["has_more"] = 0

    replies_partial = {
        "comments": [
            {"cid": "11", "text": "r1", "user": {"unique_id": "u11"}},
            {"cid": "12", "text": "r2", "user": {"unique_id": "u12"}},
            {"cid": "13", "text": "r3", "user": {"unique_id": "u13"}},
        ],
        "has_more": 0,
        "cursor": 3,
    }
    monkeypatch.setattr(
        BrowserFlow, "next_body", AsyncMock(side_effect=[roots_mismatch, replies_partial])
    )
    res = await collect(context, "comments", URL, include_replies=True, limit=50, max_pages=3)
    assert not res.incomplete and res.next_cursor is None
    assert res.progress["replies_collected"] == 3
    assert res.progress["replies_advertised"] == 5
    assert res.progress["reply_count_discrepancies"] == [
        {"parent_comment_id": "1", "advertised": 5, "collected": 3}
    ]

    # When collected == advertised, reply_count_discrepancies must be omitted.
    roots_exact = body([1], replies=True)
    roots_exact["comments"][0]["reply_comment"] = []
    roots_exact["comments"][0]["reply_comment_total"] = 3
    roots_exact["has_more"] = 0
    monkeypatch.setattr(
        BrowserFlow, "next_body", AsyncMock(side_effect=[roots_exact, replies_partial])
    )
    res_exact = await collect(context, "comments", URL, include_replies=True, limit=50, max_pages=3)
    assert not res_exact.incomplete
    assert res_exact.progress["replies_collected"] == 3
    assert res_exact.progress["replies_advertised"] == 3
    assert "reply_count_discrepancies" not in res_exact.progress
