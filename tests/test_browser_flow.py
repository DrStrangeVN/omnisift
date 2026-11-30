from __future__ import annotations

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
