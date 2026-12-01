"""Bounded recovery in the existing target with persistent attempt/cost accounting."""

from __future__ import annotations

import asyncio
import time

import httpx

from super_crawl.captcha.browser import BrowserExecutor
from super_crawl.captcha.providers import solve
from super_crawl.captcha.store import CheckpointStore
from super_crawl.config import OmniConfig


async def recover(config: OmniConfig, state: dict, store: CheckpointStore) -> str:
    state["captcha_encounters"] += 1
    if config.captcha_mode != "auto":
        return "captcha_solver_disabled"
    keys = {
        "local": "",
        "sadcaptcha": config.sadcaptcha_api_key,
        "2captcha": config.twocaptcha_api_key,
    }
    providers = list(
        dict.fromkeys(
            p
            for p in (config.captcha_primary, config.captcha_fallback)
            if p == "local" or (config.captcha_allow_paid and keys.get(p))
        )
    )
    if not providers:
        return "captcha_key_missing"
    if not state.get("target_id"):
        return "checkpoint_tab_missing"
    last = "captcha_not_accepted"
    try:
        async with asyncio.timeout(config.captcha_timeout_seconds):
            async with BrowserExecutor(config.captcha_cdp_url, state["target_id"]) as browser:
                for provider in providers:
                    if state["captcha_attempts"] >= config.captcha_max_attempts:
                        return "captcha_attempt_limit"
                    if not (await browser.detect())["captcha"]:
                        return "cleared"
                    challenge = await browser.capture()
                    if provider in ("local", "2captcha") and challenge["type"] != "puzzle":
                        last = "captcha_subtype_unsupported"
                        continue
                    if provider != "local" and not store.reserve(
                        state["id"], config.captcha_attempt_cost_usd
                    ):
                        return "captcha_budget_limit"
                    if provider != "local":
                        state["captcha_paid_submissions"] = (
                            state.get("captcha_paid_submissions", 0) + 1
                        )
                    state["captcha_attempts"] += 1
                    store.save(state)
                    try:
                        key = keys[provider]
                        assert key is not None
                        async with httpx.AsyncClient(
                            follow_redirects=False, trust_env=False
                        ) as client:
                            answer = await solve(provider, key, challenge, client)
                        await browser.apply(challenge, answer)
                        for _ in range(10):
                            await asyncio.sleep(0.5)
                            detected = await browser.detect()
                            if detected["login"]:
                                return "login_required"
                            if not detected["captcha"]:
                                state["captcha_verified"] += 1
                                state["captcha_verified_at_seen"] = len(state["seen"])
                                store.save(state)
                                return "cleared"
                    except (ValueError, httpx.HTTPError) as exc:
                        last = str(exc) if isinstance(exc, ValueError) else "provider_network_error"
    except TimeoutError:
        last = "captcha_recovery_timeout"
    except Exception:
        last = "captcha_executor_unavailable"
    state["retry_after"] = time.time() + 900
    return last
