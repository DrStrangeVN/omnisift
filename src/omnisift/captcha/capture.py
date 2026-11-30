"""Capture completed responses without draining OpenCLI's incomplete-response buffer."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import uuid
from urllib.parse import urlsplit


class NetworkCapture:
    def __init__(self, page):
        self.page = page
        self.entries: list[dict] = []
        self.responses: dict = {}
        self.tasks: set = set()
        self.prefix = uuid.uuid4().hex
        self.cdp = None

    async def start(self):
        self.cdp = await self.page.context.new_cdp_session(self.page)
        self.cdp.on("Network.responseReceived", self.received)
        self.cdp.on("Network.loadingFinished", self.finished)
        await self.cdp.send("Network.enable")

    def received(self, event):
        response = event["response"]
        u = urlsplit(response["url"])
        if u.hostname not in ("www.tiktok.com", "tiktok.com"):
            return
        if u.path not in (
            "/api/search/general/full/",
            "/api/search/item/full/",
            "/api/comment/list/",
            "/api/comment/list/reply/",
        ):
            return
        self.responses[event["requestId"]] = response

    def finished(self, event):
        ident = event["requestId"]
        if ident in self.responses:
            task = asyncio.create_task(self.read_body(ident))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def read_body(self, ident):
        response = self.responses.pop(ident)
        try:
            assert self.cdp is not None
            body = await self.cdp.send("Network.getResponseBody", {"requestId": ident})
            raw = base64.b64decode(body["body"]) if body.get("base64Encoded") else body["body"]
            if len(raw) > 5_000_000:
                return
            payload = json.loads(raw)
        except Exception:
            return
        self.entries.append(
            {
                "key": self.prefix + ident,
                "url": response["url"],
                "status": response["status"],
                "body": payload,
            }
        )

    async def close(self):
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.cdp:
            with contextlib.suppress(Exception):
                await self.cdp.detach()
