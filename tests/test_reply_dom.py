from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from super_crawl.adapters.base import AdapterContext
from super_crawl.browser_flow import BrowserFlow, FlowError
from super_crawl.captcha.store import CheckpointStore
from super_crawl.config import OmniConfig


@pytest_asyncio.fixture
async def dom_page():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as pw:
        chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        try:
            browser = await pw.chromium.launch(
                executable_path=str(chrome) if await asyncio.to_thread(chrome.exists) else None,
            )
        except playwright.Error as exc:
            pytest.skip(f"Browser unavailable for DOM regression: {exc}")
        page = await browser.new_page()
        await page.goto("about:blank")
        yield page
        await browser.close()


def row(text: str, handle: str = "viewer") -> str:
    return (
        f'<article><a href="https://www.tiktok.com/@{handle}">author</a><section>'
        f'<p data-e2e="comment-level-1">{text}</p>'
        '<button data-key-interaction="comment_view_replies" '
        "onclick=\"this.dataset.clicked='yes'\">View 1 reply</button></section></article>"
    )


async def open_on_page(page, tmp_path, text, *, roots=None):
    config = OmniConfig(home_dir=tmp_path)
    store = CheckpointStore(config)
    _, state = store.create("comments", "https://www.tiktok.com/@o/video/123", True)
    state["root_matches"] = roots or {}
    flow = BrowserFlow(AdapterContext(config=config, http=None), state, store)

    async def evaluate(expression):
        value = await page.evaluate(expression)
        return json.loads(value) if isinstance(value, str) else value

    flow.evaluate = evaluate
    await flow.open_thread({"id": "1", "text": text, "handle": "viewer", "opened": False})


@pytest.mark.parametrize(
    "api,display",
    [
        ("I love chatgpt[Red heart][Red heart][Red heart]", "I love chatgpt"),
        ("Great ❤️ tool", "Great tool"),
        ("Great[smile] tool", "Great tool"),
        ("Great\n  tool", "Great tool"),
    ],
)
async def test_reply_matches_display_text_without_emoji(dom_page, tmp_path, api, display):
    await dom_page.set_content(row(display, "other") + row(display))
    await open_on_page(dom_page, tmp_path, api)
    clicked = await dom_page.locator('button[data-clicked="yes"]').count()
    assert clicked == 1
    assert (
        await dom_page.locator("article").nth(1).locator("button").get_attribute("data-clicked")
        == "yes"
    )


async def test_reply_does_not_click_ambiguous_same_author(dom_page, tmp_path):
    await dom_page.set_content(row("Same") + row("Same"))
    with pytest.raises(FlowError) as error:
        await open_on_page(dom_page, tmp_path, "Same[Red heart]")
    assert error.value.reason == "reply_thread_ambiguous"
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0


async def test_reply_avoids_collision_with_unmounted_api_root(dom_page, tmp_path):
    await dom_page.set_content(row("Same"))
    roots = {
        "1": {"text": "Same[Red heart]", "handle": "viewer"},
        "2": {"text": "Same", "handle": "viewer"},
    }
    with pytest.raises(FlowError) as error:
        await open_on_page(dom_page, tmp_path, "Same[Red heart]", roots=roots)
    assert error.value.reason == "reply_thread_ambiguous"
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0


async def test_reply_preserves_literal_bracketed_words(dom_page, tmp_path):
    await dom_page.set_content(row("Plan"))
    with pytest.raises(FlowError):
        await open_on_page(dom_page, tmp_path, "Plan[paid]")
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0


async def test_reply_continuation_clicks_parent_view_more(dom_page, tmp_path):
    await dom_page.set_content(
        row("Thread").replace("View 1 reply", "View 1 more") + row("Other", "other")
    )
    config = OmniConfig(home_dir=tmp_path)
    store = CheckpointStore(config)
    _, state = store.create("comments", "https://www.tiktok.com/@o/video/123", True)
    flow = BrowserFlow(AdapterContext(config=config, http=None), state, store)

    async def evaluate(expression):
        value = await dom_page.evaluate(expression)
        return json.loads(value) if isinstance(value, str) else value

    flow.evaluate = evaluate
    flow.check = AsyncMock()
    flow.command = AsyncMock()
    response = {"comments": [{"cid": "11"}], "has_more": 0}
    flow.capture = SimpleNamespace(
        entries=[
            {
                "key": "reply-page",
                "timestamp": 1,
                "url": "https://www.tiktok.com/api/comment/list/reply/?aweme_id=123&comment_id=1&cursor=4",
                "status": 200,
                "body": response,
            }
        ]
    )
    result = await flow.next_body(
        {"id": "1", "text": "Thread", "handle": "viewer", "cursor": "4", "opened": True}
    )
    assert result == {"comments": [{"cid": "11"}], "has_more": 0}
    assert (
        await dom_page.locator("article").nth(0).locator("button").get_attribute("data-clicked")
        == "yes"
    )
    assert (
        await dom_page.locator("article").nth(1).locator("button").get_attribute("data-clicked")
        is None
    )


async def test_reply_never_clicks_hide_as_load_more(dom_page, tmp_path):
    await dom_page.set_content(row("Thread").replace("View 1 reply", "Hide"))
    with pytest.raises(FlowError):
        await open_on_page(dom_page, tmp_path, "Thread")
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0


async def test_reply_matches_emoji_only_root_and_blocks_duplicate_emoji_only(dom_page, tmp_path):
    await dom_page.set_content(row("", "other") + row(""))
    await open_on_page(dom_page, tmp_path, "[Red heart][Red heart]")
    assert (
        await dom_page.locator("article").nth(1).locator("button").get_attribute("data-clicked")
        == "yes"
    )

    # Duplicate emoji-only roots from same author must abort as ambiguous.
    await dom_page.set_content(row(""))
    with pytest.raises(FlowError) as error:
        await open_on_page(
            dom_page,
            tmp_path,
            "[Red heart][Red heart]",
            roots={
                "1": {"text": "[Red heart][Red heart]", "handle": "viewer"},
                "2": {"text": "❤️", "handle": "viewer"},
            },
        )
    assert error.value.reason == "reply_thread_ambiguous"
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0


async def test_reply_handles_malformed_links_and_case_insensitive_handle(dom_page, tmp_path):
    html = (
        '<article><a href="javascript:void(0)">bad</a>'
        '<a href="https://www.tiktok.com/@Viewer">author</a><section>'
        '<p data-e2e="comment-level-1">Nice tool</p>'
        '<button data-key-interaction="comment_view_replies" '
        "onclick=\"this.dataset.clicked='yes'\">View 2 replies</button></section></article>"
    )
    await dom_page.set_content(html)
    await open_on_page(dom_page, tmp_path, "Nice tool [thumbs up]")
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 1


@pytest.mark.parametrize("hide_label", ["Ẩn", "Ocultar", "非表示"])
async def test_reply_excludes_localized_hide_buttons(dom_page, tmp_path, hide_label):
    await dom_page.set_content(row("Thread").replace("View 1 reply", hide_label))
    with pytest.raises(FlowError):
        await open_on_page(dom_page, tmp_path, "Thread")
    assert await dom_page.locator('button[data-clicked="yes"]').count() == 0
