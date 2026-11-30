# TikTok reply matching and pagination — review handoff

Base: `6479ee66df54763db1c1568787942f9e21364ef7` (main, version0.6.0).
Branch: `worker/tiktok-reply-matching`.

## Resulting behavior

`BrowserFlow.open_thread` now matches the visible root after whitespace and emoji normalization, requires the author in the same root container, and refuses ambiguous matches. Literal bracketed words are preserved. Matching metadata is retained for every collected root so another root from the same author cannot be mistaken for an unmounted target after normalization. Older checkpoints reconstruct this metadata from saved responses and pending threads.

An unresolved thread remains pending and appears in `progress.thread_errors`; other pending threads can be attempted within the same call budget. Unresolved threads never imply a complete conversation.

Reply continuation clicks the parent thread's “View … more” control. Scrolling alone did not trigger TikTok's next reply request. “Hide”/“Ẩn” controls sharing the same interaction attribute are excluded.

Single-source TikTok search preserves its concrete error code and matching provider message, including `PARSE_ERROR/search_schema_invalid`. Multi-source aggregation keeps its existing priority policy.

## Validation performed

- Watched8 regression cases fail before the first fix, and2 continuation/hide cases fail before the pagination fix.
- Ruff lint/format, Ty on `src`, full pytest: **114 passed**, and wheel/sdist build passed after the final code edit.
-9 DOM cases run JavaScript in real headless Chrome: hidden emoji tokens, Unicode emoji, whitespace, wrong author, visible duplicate roots, an unmounted API collision, literal bracketed words, loading more in the correct thread, and not clicking Hide.
- Collector test verifies another thread is collected when the first is unresolved, replay is stable, and later resume finishes without duplicates.
- MCP regression verifies `PARSE_ERROR` survives the search wrapper.
- Fresh MCP sessions on the modified checkout: small sample still returns8 root+6 reply; search returns30 unique videos across3 pages; numeric cursor remains rejected.

Live large sample: `https://www.tiktok.com/@matt.elior/video/7695584552596622599`.

- Before fix:134 root+10 reply,4 pending, repeated `reply_thread_not_found` on a root whose API text contained `[Red heart]` tokens absent from DOM.
- With emoji matching fixed, further live reading exposed `page_no_progress` on a thread with5 advertised replies. DOM had a real “View1more” control; continuation had only scrolled.
- After the continuation fix, fresh collection plus resumed checkpoint returned **153 unique IDs =134 root+19 reply**, `threads_pending=0`, `incomplete=false`, `next_cursor=null`, `stop_reason=complete`.
- Complete here means upstream reply pages ended. Initial root counters summed to24 replies, while19 actual reply records were returned. The5-record difference remains unexplained; do not attribute it to hidden/deleted data without evidence or claim all advertised replies were collected. Per-thread counts are included in the local handoff artifacts.
- No live CAPTCHA was encountered or solved; paid fallback remained disabled.

## Reproduce and review

```bash
git fetch origin worker/tiktok-reply-matching
git diff origin/main...origin/worker/tiktok-reply-matching
uv sync --extra captcha-local
uv run ruff check src tests
uv run ruff format --check src tests
uv run ty check src --output-format concise
uv run pytest -q
uv build
```

Check out the branch in a suitable clean checkout before running the code. Start a fresh MCP process; an already running MCP process can retain imported pre-fix code. Do not reset or overwrite local changes.

DOM tests skip if Playwright or a usable Chromium browser is unavailable. On the validation Mac all9 DOM cases executed; there were no skips in the114-test suite. Install Chromium with Playwright on CI when these cases must be mandatory.

With Chrome Bridge connected and loopback CDP available, collect the sample with `include_replies=true`, `limit=50`, `max_pages=3`, then resume exact `next_cursor` until null. Inspect `incomplete`, `stop_reason`, `thread_errors` and parent IDs; `ok=true` can still contain partial data with an error. Validate the small sample `https://www.tiktok.com/@cuong404.mmo/video/7658276451254324500` and three search pages as regressions.

## Review focus and limits

1. Check ambiguity handling when the same author posts identical text or text differing only by emoji. Prefer an unresolved result over a wrong parent.
2. Inspect the custom emoji allowlist and localized Hide labels. Unknown bracketed tokens remain literal. Other UI languages and every custom emoji are not verified.
3. A root absent from the mounted DOM remains unresolved; there is no claim of complete virtualization recovery. The scheduler avoids starving other threads.
4. Keep global CAPTCHA/login/session errors terminal for the call; only reply-location errors may defer a single thread.
5. Investigate24 advertised versus19 returned replies before making a stronger completeness claim. Upstream end-of-page flags alone cannot explain the discrepancy.
6. Review and choose the release/version update before integration into main. This branch does not merge or release itself and leaves the package version0.6.0.

Requested scope was to fix the verified issues and hand code to Anti for review/update. No automatic main merge, publication of a release, or claim that Anti has already reviewed is made.
