"""Cross-platform zero-login OSINT username reconnaissance (inspired by Maigret/Sherlock)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from bs4 import BeautifulSoup

from omnisift.adapters.base import AdapterContext
from omnisift.models import OsintHit, OsintReport


@dataclass(frozen=True, slots=True)
class PlatformProbe:
    """Definition for probing whether a public username exists on a platform."""

    name: str
    url_template: str
    not_found_markers: tuple[str, ...] = ()
    impersonate: str | None = "chrome"


DEFAULT_PROBES: tuple[PlatformProbe, ...] = (
    PlatformProbe("GitHub", "https://github.com/{u}", ("not found",)),
    PlatformProbe("GitLab", "https://gitlab.com/{u}", ("sign in", "404")),
    PlatformProbe(
        "Bluesky",
        "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={u}",
        ("profile not found", "invalidrequest"),
        impersonate=None,
    ),
    PlatformProbe("Reddit", "https://www.reddit.com/user/{u}/about.json", ("notfound",)),
    PlatformProbe("Telegram", "https://t.me/{u}", ("if you have telegram, you can contact",)),
    PlatformProbe("YouTube", "https://www.youtube.com/@{u}", ("404 not found",)),
    PlatformProbe("Dev.to", "https://dev.to/{u}", ("page not found",)),
    PlatformProbe("Medium", "https://medium.com/@{u}", ("404", "page not found")),
    PlatformProbe("HackerNews", "https://news.ycombinator.com/user?id={u}", ("no such user",)),
    PlatformProbe("Keybase", "https://keybase.io/{u}", ("404", "not found")),
    PlatformProbe("PyPI", "https://pypi.org/user/{u}/", ("page not found", "client challenge")),
    PlatformProbe(
        "TikTok",
        "https://www.tiktok.com/@{u}",
        ("couldn't find this account", "verify to continue"),
    ),
    PlatformProbe(
        "Instagram",
        "https://www.instagram.com/{u}/",
        ("page isn't available", "login • instagram"),
    ),
    PlatformProbe(
        "X",
        "https://syndication.twitter.com/srv/timeline-profile/screen-name/{u}",
        ("__next_data__",),
    ),
)


async def _probe_one(ctx: AdapterContext, probe: PlatformProbe, username: str) -> OsintHit:
    target_url = probe.url_template.format(u=username)
    # Telegram t.me/{u} returns 200 even if missing, unless tgme_page_title exists;
    # X syndication needs inverted check (exists ONLY if __NEXT_DATA__ contains entries)
    try:
        resp = await ctx.http.get(
            target_url,
            impersonate=probe.impersonate,
            retries=0,
        )
        code = resp.status_code
        body_lower = resp.text[:15000].lower()

        if probe.name == "X":
            exists = code == 200 and '"entries":[' in body_lower and '"tweet"' in body_lower
            return OsintHit(
                platform="X",
                username=username,
                url=f"https://x.com/{username}",
                exists=exists,
                status_code=code,
            )

        if probe.name == "Telegram":
            soup = BeautifulSoup(resp.text, "lxml")
            title_el = soup.select_one(".tgme_page_title")
            exists = code == 200 and title_el is not None
            return OsintHit(
                platform="Telegram",
                username=username,
                url=f"https://t.me/{username}",
                exists=exists,
                status_code=code,
                title=title_el.get_text(" ", strip=True) if title_el else None,
            )

        if code == 404 or code >= 500:
            return OsintHit(
                platform=probe.name,
                username=username,
                url=target_url,
                exists=False,
                status_code=code,
            )

        if code == 200:
            if probe.name == "Bluesky":
                data = resp.json()
                return OsintHit(
                    platform="Bluesky",
                    username=username,
                    url=f"https://bsky.app/profile/{data.get('handle', username)}",
                    exists=bool(data.get("did")),
                    status_code=code,
                    title=data.get("displayName"),
                )
            if probe.name == "Reddit":
                data = resp.json()
                u_data = data.get("data") or {}
                exists = bool(u_data.get("name"))
                return OsintHit(
                    platform="Reddit",
                    username=username,
                    url=f"https://www.reddit.com/user/{username}",
                    exists=exists,
                    status_code=code,
                    title=u_data.get("name"),
                )

            has_missing_marker = any(m in body_lower for m in probe.not_found_markers)
            soup = BeautifulSoup(resp.text[:20000], "lxml")
            title = soup.title.string.strip() if soup.title and soup.title.string else None
            if title and any(
                w in title.lower()
                for w in ("client challenge", "just a moment", "attention required")
            ):
                has_missing_marker = True
            return OsintHit(
                platform=probe.name,
                username=username,
                url=target_url,
                exists=not has_missing_marker,
                status_code=code,
                title=title,
            )

        return OsintHit(
            platform=probe.name,
            username=username,
            url=target_url,
            exists=False,
            status_code=code,
        )
    except Exception as exc:
        return OsintHit(
            platform=probe.name,
            username=username,
            url=target_url,
            exists=False,
            error=str(exc),
        )


async def check_username_osint(ctx: AdapterContext, username: str) -> OsintReport:
    """Concurrently check username presence across 14+ public platforms without login."""
    clean_user = username.lstrip("@").strip()
    hits = list(
        await asyncio.gather(*(_probe_one(ctx, probe, clean_user) for probe in DEFAULT_PROBES))
    )
    found = sum(1 for h in hits if h.exists)
    return OsintReport(
        username=clean_user,
        found_count=found,
        checked_count=len(hits),
        hits=hits,
    )
