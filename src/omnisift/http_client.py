"""TLS-fingerprint-impersonating stealth async HTTP client (curl_cffi + httpx fallback)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
from curl_cffi.requests import AsyncSession

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,vi;q=0.8",
    "Cache-Control": "no-cache",
}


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


class StealthHttpClient:
    """Async HTTP client using Chrome TLS impersonation via curl_cffi, with httpx fallback."""

    def __init__(self, timeout: float = 20.0, proxy_url: str | None = None) -> None:
        self.timeout = timeout
        self.proxy_url = proxy_url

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
        """Fetch URL using browser TLS impersonation, falling back to httpx if needed."""
        merged_headers = {**DEFAULT_HEADERS, **(headers or {})}
        last_exc: Exception | None = None

        for attempt in range(retries + 1):
            try:
                if impersonate:
                    return await self._get_curl_cffi(
                        url,
                        headers=merged_headers,
                        params=params,
                        impersonate=impersonate,
                        follow_redirects=follow_redirects,
                    )
                return await self._get_httpx(
                    url,
                    headers=merged_headers,
                    params=params,
                    follow_redirects=follow_redirects,
                )
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    await asyncio.sleep(0.6 * (attempt + 1))

        # Final fallback to httpx if curl_cffi failed unexpectedly
        if impersonate:
            try:
                return await self._get_httpx(
                    url,
                    headers=merged_headers,
                    params=params,
                    follow_redirects=follow_redirects,
                )
            except Exception as exc:
                last_exc = exc

        assert last_exc is not None
        raise last_exc

    async def _get_curl_cffi(
        self,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None,
        impersonate: str,
        follow_redirects: bool,
    ) -> HttpResponse:
        async with AsyncSession(
            impersonate=impersonate,  # type: ignore[arg-type]
            timeout=self.timeout,
            proxy=self.proxy_url,
        ) as session:
            resp = await session.get(
                url,
                headers=headers,
                params=params,
                allow_redirects=follow_redirects,
            )
            return HttpResponse(
                status_code=int(resp.status_code),
                url=str(resp.url),
                text=resp.text,
                headers={str(k).lower(): str(v) for k, v in resp.headers.items()},
            )

    async def _get_httpx(
        self,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None,
        follow_redirects: bool,
    ) -> HttpResponse:
        async with httpx.AsyncClient(
            timeout=self.timeout,
            proxy=self.proxy_url,
            follow_redirects=follow_redirects,
        ) as client:
            resp = await client.get(url, headers=headers, params=params)
            return HttpResponse(
                status_code=resp.status_code,
                url=str(resp.url),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
            )
