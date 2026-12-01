"""TLS-fingerprint-impersonating stealth async HTTP client (curl_cffi + httpx fallback)."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from curl_cffi import CurlOpt
from curl_cffi.requests import AsyncSession

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,vi;q=0.8",
    "Cache-Control": "no-cache",
}

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


@dataclass(slots=True)
class HttpResponse:
    """Unified HTTP response wrapper."""

    status_code: int
    url: str
    text: str
    headers: dict[str, str]

    def json(self) -> Any:
        """Parse body as JSON."""
        import json

        return json.loads(self.text)


def _is_loopback_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in LOOPBACK_HOSTS


class StealthHttpClient:
    """Async HTTP client using Chrome TLS impersonation via curl_cffi, with httpx fallback."""

    def __init__(self, timeout: float = 20.0, proxy_url: str | None = None) -> None:
        self.timeout = timeout
        self.proxy_url = proxy_url

    def _resolve_proxy(self, url: str) -> tuple[str | None, bool]:
        """Resolve effective proxy URL and whether NO_PROXY env vars should be bypassed."""
        if _is_loopback_host(url):
            return None, True

        scheme = urlparse(url).scheme.lower()
        candidate = self.proxy_url
        if not candidate:
            if scheme == "https":
                candidate = (
                    os.environ.get("HTTPS_PROXY")
                    or os.environ.get("https_proxy")
                    or os.environ.get("HTTP_PROXY")
                    or os.environ.get("http_proxy")
                )
            else:
                candidate = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
            if not candidate:
                candidate = os.environ.get("ALL_PROXY") or os.environ.get("all_proxy")  # noqa: SIM112

        candidate = candidate.strip() if candidate else None
        respect_no_proxy = (
            os.environ.get("SUPER_CRAWL_RESPECT_NO_PROXY")
            or os.environ.get("OMNISIFT_RESPECT_NO_PROXY")
            or ""
        )
        if candidate and respect_no_proxy != "1":
            return candidate, True
        return candidate, False

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        impersonate: str | None = "chrome",
        retries: int = 2,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        """Fetch URL via GET using browser TLS impersonation, falling back to httpx."""
        return await self._request(
            "GET",
            url,
            headers=headers,
            params=params,
            impersonate=impersonate,
            retries=retries,
            follow_redirects=follow_redirects,
        )

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: str | bytes | dict[str, Any] | None = None,
        impersonate: str | None = "chrome",
        retries: int = 1,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        """Send POST request using browser TLS impersonation, falling back to httpx."""
        return await self._request(
            "POST",
            url,
            headers=headers,
            params=params,
            data=data,
            impersonate=impersonate,
            retries=retries,
            follow_redirects=follow_redirects,
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: str | bytes | dict[str, Any] | None = None,
        impersonate: str | None = "chrome",
        retries: int = 2,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        merged_headers = {**DEFAULT_HEADERS, **(headers or {})}
        last_exc: Exception | None = None

        for attempt in range(retries + 1):
            try:
                if impersonate:
                    return await self._request_curl_cffi(
                        method,
                        url,
                        headers=merged_headers,
                        params=params,
                        data=data,
                        impersonate=impersonate,
                        follow_redirects=follow_redirects,
                    )
                return await self._request_httpx(
                    method,
                    url,
                    headers=merged_headers,
                    params=params,
                    data=data,
                    follow_redirects=follow_redirects,
                )
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    await asyncio.sleep(0.6 * (attempt + 1))

        if impersonate:
            try:
                return await self._request_httpx(
                    method,
                    url,
                    headers=merged_headers,
                    params=params,
                    data=data,
                    follow_redirects=follow_redirects,
                )
            except Exception as exc:
                last_exc = exc

        assert last_exc is not None
        raise last_exc

    async def _request_curl_cffi(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None,
        data: str | bytes | dict[str, Any] | None,
        impersonate: str,
        follow_redirects: bool,
    ) -> HttpResponse:
        effective_proxy, bypass_no_proxy = self._resolve_proxy(url)
        curl_opts: dict[int, Any] | None = None
        if bypass_no_proxy:
            curl_opts = {int(CurlOpt.NOPROXY): "*" if effective_proxy is None else ""}

        async with AsyncSession(
            impersonate=impersonate,  # type: ignore[arg-type]
            timeout=self.timeout,
            proxy=effective_proxy,
            curl_options=curl_opts,
        ) as session:
            resp = await session.request(
                method,  # type: ignore[arg-type]
                url,
                headers=headers,
                params=params,
                data=data,
                allow_redirects=follow_redirects,
            )
            return HttpResponse(
                status_code=int(resp.status_code),
                url=str(resp.url),
                text=resp.text,
                headers={str(k).lower(): str(v) for k, v in resp.headers.items()},
            )

    async def _request_httpx(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None,
        data: str | bytes | dict[str, Any] | None,
        follow_redirects: bool,
    ) -> HttpResponse:
        effective_proxy, bypass_no_proxy = self._resolve_proxy(url)
        async with httpx.AsyncClient(
            timeout=self.timeout,
            proxy=effective_proxy,
            trust_env=not bypass_no_proxy,
            follow_redirects=follow_redirects,
        ) as client:
            if isinstance(data, dict):
                resp = await client.request(method, url, headers=headers, params=params, data=data)
            else:
                resp = await client.request(
                    method, url, headers=headers, params=params, content=data
                )
            return HttpResponse(
                status_code=resp.status_code,
                url=str(resp.url),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
            )
