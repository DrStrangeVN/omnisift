"""Optional foreground worker for bounded retries of paused browser jobs."""

from __future__ import annotations

import os
import time

from super_crawl.captcha.store import CheckpointStore


def job_summaries(config) -> list[dict]:
    return [
        {
            "resume_token": CheckpointStore.token(s),
            "operation": s["operation"],
            "stop_reason": s["last_error"],
            "retry_after": s["retry_after"],
            "expires": s["expires"],
            "worker_retries": s.get("worker_retries", 0),
        }
        for s in CheckpointStore(config).pending()
    ]


async def run_due(client) -> list[dict]:
    from super_crawl.browser_flow import collect

    config = client.config
    store = CheckpointStore(config)
    from super_crawl.adapters.tiktok_browser import run_opencli_browser_json

    with store.lock():
        for expired in store.expired()[:5]:
            await run_opencli_browser_json(
                client.ctx, ["close", "--session", expired["session"]], timeout_sec=5
            )
            expired["closed"], expired["retry_after"] = True, None
            store.save(expired)
    if config.captcha_mode != "auto" or not (
        config.captcha_primary == "local"
        or config.captcha_fallback == "local"
        or (config.captcha_allow_paid and (config.sadcaptcha_api_key or config.twocaptcha_api_key))
    ):
        return [{"status": "not_ready", "reason": "configure_captcha_mode_and_provider_key"}]
    reports = []
    for state in store.pending():
        if state["retry_after"] > time.time():
            continue
        if state["expires"] < time.time() or state.get("worker_retries", 0) >= 2:
            with store.lock():
                state["retry_after"] = None
                state["last_error"] = (
                    "checkpoint_expired"
                    if state["expires"] < time.time()
                    else "deferred_retry_limit"
                )
                store.save(state)
            reports.append({"status": "stopped", "reason": state["last_error"]})
            continue
        token = store.token(state)
        # Claims are checked under the same lock as collection to prevent two workers
        # consuming or charging the same revision concurrently.
        try:
            with store.lock():
                current = store.load(
                    token, state["operation"], state["target"], state["include_replies"]
                )
                if (
                    current["revision"] != state["revision"]
                    or not current.get("retry_after")
                    or current["retry_after"] > time.time()
                ):
                    continue
                current["worker_retries"] = current.get("worker_retries", 0) + 1
                current["retry_after"] = time.time() + 120
                store.save(current)
            result = await collect(
                client.ctx,
                state["operation"],
                state["target"],
                limit=100,
                include_replies=state["include_replies"],
                cursor=token,
                max_pages=10,
            )
        except (ValueError, BlockingIOError):
            reports.append({"status": "busy_or_expired"})
            continue
        result_file = store.path.parent / f"recovered-{state['id']}.jsonl"
        fd = os.open(result_file, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(result.model_dump_json() + "\n")
        if result.next_cursor and result.progress.get("stop_reason") == "page_limit":
            with store.lock():
                current = store.load(
                    result.next_cursor,
                    state["operation"],
                    state["target"],
                    state["include_replies"],
                )
                current["retry_after"] = time.time() + 30
                store.save(current)
        reports.append(
            {
                "status": "partial" if result.incomplete else "complete",
                "items": len(result.items),
                "next_cursor": result.next_cursor,
                "result_file": str(result_file),
            }
        )
    return reports
