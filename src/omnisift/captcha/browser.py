"""Attach to the exact Bridge target; never launch or close the user's browser."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
from typing import Any
from urllib.parse import urlsplit

DETECT_JS = r"""() => {
  const visible = e => !!e && getComputedStyle(e).visibility !== 'hidden' &&
    getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0 &&
    e.getBoundingClientRect().height > 0;
  const wrappers = [...document.querySelectorAll('#captcha_container, .captcha_verify_container, [id*="captcha-verify"], [class*="captcha-verify"]')];
  const wrapper = wrappers.find(visible);
  const text = document.body?.innerText || '';
  const captcha = !!wrapper || /drag the slider to fit|fit the puzzle|complete the captcha|verify to continue/i.test(text);
  const login = location.pathname.startsWith('/login') || /enter (the )?verification code|two.step verification/i.test(text);
  return {captcha, login, url:location.href};
}"""

CAPTURE_JS = r"""() => {
  const visible = e => !!e && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0 && getComputedStyle(e).visibility !== 'hidden';
  const first = selectors => [...document.querySelectorAll(selectors)].find(visible);
  const image = e => e?.tagName === 'IMG' ? e : e?.querySelector('img');
  const bg = image(first('#captcha-verify-image, .captcha_verify_img--wrapper img, .captcha-verify-image'));
  const piece = image(first('.captcha_verify_img_slide, [class*="captcha"] [class*="slide"] img'));
  const inner = first('img[class*="whirl-inner"], img[class*="rotate-inner"], img[alt*="inner"]');
  const outer = first('img[class*="whirl-outer"], img[class*="rotate-outer"], img[alt*="outer"]');
  const handle = first('.secsdk-captcha-drag-icon, .captcha-slider-btn, [class*="captcha"] [class*="drag-icon"]');
  const track = first('.captcha_verify_slide--slidebar, [class*="captcha"] [class*="slidebar"]');
  const rect = e => {const b=e?.getBoundingClientRect(); return b?{x:b.x,y:b.y,width:b.width,height:b.height}:null};
  const kind = inner && outer ? 'rotate' : bg && piece ? 'puzzle' : 'unknown';
  return {type:kind, sources: kind==='rotate'?[outer.currentSrc,inner.currentSrc]:bg&&piece?[bg.currentSrc,piece.currentSrc]:[],
    background:rect(bg||outer),piece:rect(piece),handle:rect(handle),track:rect(track)};
}"""


class BrowserExecutor:
    def __init__(self, endpoint: str, target_id: str):
        parsed = urlsplit(endpoint)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("cdp_endpoint_must_be_loopback")
        self.endpoint = endpoint
        self.target_id = target_id
        self.playwright: Any = None
        self.page: Any = None

    async def __aenter__(self):
        try:
            async_playwright = importlib.import_module("playwright.async_api").async_playwright
        except ImportError:
            raise ValueError("install_omnisift_captcha_extra") from None
        self.playwright = await async_playwright().start()
        try:
            browser = await self.playwright.chromium.connect_over_cdp(self.endpoint, timeout=8000)
            for context in browser.contexts:
                for page in context.pages:
                    cdp = await context.new_cdp_session(page)
                    try:
                        info = await cdp.send("Target.getTargetInfo")
                    finally:
                        await cdp.detach()
                    if info["targetInfo"]["targetId"] == self.target_id:
                        self.page = page
                        return self
            raise ValueError("checkpoint_tab_missing")
        except BaseException:
            await self.playwright.stop()
            raise

    async def __aexit__(self, *_):
        if self.playwright:
            await self.playwright.stop()

    async def detect(self) -> dict:
        return await self.page.evaluate(DETECT_JS)

    async def capture(self) -> dict:
        data = await self.page.evaluate(CAPTURE_JS)
        if data["type"] == "unknown" or not data["handle"] or not data["track"]:
            raise ValueError("unsupported_challenge")
        images = []
        for url in data["sources"]:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            domains = (
                "tiktok.com",
                "tiktokcdn.com",
                "tiktokcdn-us.com",
                "byteoversea.com",
                "ibyteimg.com",
                "ibytedtos.com",
            )
            if parsed.scheme != "https" or not any(
                host == d or host.endswith("." + d) for d in domains
            ):
                raise ValueError("unsupported_challenge_image_origin")
            response = await self.page.request.get(url, timeout=10000)
            if not response.ok:
                raise ValueError("challenge_image_unavailable")
            raw = await response.body()
            if len(raw) > 2_000_000:
                raise ValueError("challenge_image_too_large")
            images.append(base64.b64encode(raw).decode())
        data["images"] = images
        data["fingerprint"] = hashlib.sha256(json.dumps(images).encode()).hexdigest()
        bg = data["background"]
        if not bg or not 0 < bg["width"] <= 1000 or not 0 < bg["height"] <= 1000:
            raise ValueError("unsupported_challenge_geometry")
        screenshot = await self.page.screenshot(clip=bg, scale="css", type="png", timeout=8000)
        if len(screenshot) > 600_000:
            raise ValueError("challenge_image_too_large")
        data["screenshot"] = base64.b64encode(screenshot).decode()
        data["screenshot_width"] = bg["width"]
        return data

    async def apply(self, challenge: dict, answer: dict) -> None:
        current = await self.capture()
        if current["fingerprint"] != challenge["fingerprint"]:
            raise ValueError("challenge_changed")
        handle, track, bg = current["handle"], current["track"], current["background"]
        if "angle" in answer:
            distance = answer["angle"] / 360 * (track["width"] - handle["width"])
        elif "local_gap_proportion" in answer:
            piece = current["piece"]
            distance = (
                bg["x"]
                + answer["local_gap_proportion"] * bg["width"]
                - (piece["x"] + piece["width"] * answer["piece_centre_proportion"])
            )
        elif "gap_x" in answer:
            piece = current["piece"]
            distance = bg["x"] + answer["gap_x"] - (piece["x"] + piece["width"] / 2)
        else:
            distance = answer["proportion"] * bg["width"]
        if not 0 <= distance <= track["width"]:
            raise ValueError("invalid_solution_geometry")
        x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
        await self.page.mouse.move(x, y)
        await self.page.mouse.down()
        try:
            await self.page.mouse.move(x + distance, y, steps=30)
        finally:
            await self.page.mouse.up()
