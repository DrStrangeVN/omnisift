from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from omnisift.adapters.base import AdapterContext
from omnisift.browser_flow import BrowserFlow, FlowError, collect, ingest_comments
from omnisift.captcha.store import CheckpointStore
from omnisift.config import OmniConfig
from omnisift.models import ErrorCode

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
    from omnisift.adapters import tiktok as tt_mod
    from omnisift.adapters import tiktok_browser as tb_mod

    monkeypatch.setattr(
        tb_mod,
        "get_opencli_bridge_info",
        AsyncMock(return_value={"bridge_connected": True}),
    )
    monkeypatch.setattr(
        "omnisift.browser_flow.collect",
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
    from omnisift.models import IntelItem, Platform, ScrapeResult
    from omnisift.router import OmniClient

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
