"""Comprehensive unit tests for omnisift v0.3.0 upgrades."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.search import multi_search
from super_crawl.adapters.x_session import (
    parse_twitter_cli_json,
    search_x_official_api,
    search_x_twitter_cli,
)
from super_crawl.adapters.x_twitter import (
    STATUS_RE,
    fetch_x_profile,
    fetch_x_status,
    parse_cdn_syndication_tweet,
    parse_fxembed_v2_status,
    parse_twitter_oembed,
    syndication_token,
)
from super_crawl.cache import CacheStore
from super_crawl.config import OmniConfig
from super_crawl.http_client import HttpResponse
from super_crawl.models import ErrorCode, IntelItem, Platform, ProviderError, ScrapeResult
from super_crawl.router import OmniClient
from super_crawl.timefilter import (
    filter_items_by_window,
    parse_item_timestamp,
    resolve_time_window,
)


def test_x_status_regex_variants() -> None:
    for url in (
        "https://x.com/nhutqui2309/status/2122510785717162216",
        "https://x.com/i/web/status/2122510785717162216",
        "https://x.com/i/status/2122510785717162216",
        "https://twitter.com/jack/statuses/20",
        "https://x.com/nhutqui2309/status/2122510785717162216/photo/1",
    ):
        m = STATUS_RE.search(url)
        assert m is not None
        assert m.group("id") in ("2122510785717162216", "20")


def test_fxembed_v2_cdn_and_oembed_parsers() -> None:
    st = {
        "type": "status",
        "id": "123",
        "url": "https://x.com/simonw/status/123",
        "text": "FxEmbed v2 post",
        "likes": 50,
        "reposts": 12,
        "replies": 4,
        "views": 1000,
        "bookmarks": 9,
        "created_at": "Mon Nov 30 00:37:18 +0000 2026",
        "author": {"screen_name": "simonw", "name": "Simon Willison"},
    }
    item = parse_fxembed_v2_status(st)
    assert item.metrics is not None and item.metrics.reposts == 12
    assert item.author is not None and item.author.handle == "simonw"

    tok = syndication_token("2122510785717162216")
    assert len(tok) >= 4
    cdn_item = parse_cdn_syndication_tweet(
        {
            "id_str": "2122510785717162216",
            "text": "CDN tweet body",
            "favorite_count": 84,
            "conversation_count": 14,
            "created_at": "2026-11-17T02:03:00.000Z",
            "user": {"screen_name": "nhutqui2309", "name": "Nhut Qui", "is_blue_verified": True},
            "quoted_tweet": {"text": "Quoted text", "user": {"screen_name": "other"}},
        }
    )
    assert "[Quoted @other]: Quoted text" in cdn_item.text
    assert cdn_item.metrics is not None and cdn_item.metrics.likes == 84

    oembed_item = parse_twitter_oembed(
        {
            "url": "https://twitter.com/jack/status/20",
            "author_name": "jack",
            "author_url": "https://twitter.com/jack",
            "html": '<blockquote><p lang="en">just setting up my twttr</p></blockquote>',
        },
        "https://x.com/jack/status/20",
        "20",
    )
    assert oembed_item.text == "just setting up my twttr"
    assert oembed_item.author is not None and oembed_item.author.handle == "jack"


async def test_fetch_x_status_falls_back_to_cdn_syndication() -> None:
    @dataclass
    class _CascadeHttp:
        async def get(self, url: str, **kwargs: object) -> HttpResponse:
            if "cdn.syndication.twimg.com" in url:
                return HttpResponse(
                    status_code=200,
                    url=url,
                    text=json.dumps(
                        {
                            "id_str": "20",
                            "text": "just setting up my twttr",
                            "favorite_count": 100,
                            "user": {"screen_name": "jack", "name": "jack"},
                        }
                    ),
                    headers={},
                )
            return HttpResponse(status_code=404, url=url, text="not found", headers={})

    ctx = AdapterContext(config=OmniConfig(), http=_CascadeHttp())  # type: ignore[arg-type]
    res = await fetch_x_status(ctx, "i", "20", original_url="https://x.com/i/web/status/20")
    assert res.ok and res.strategy_used == "cdn_syndication"
    assert res.items[0].text == "just setting up my twttr"


async def test_fetch_x_profile_fxembed_v2_enforces_limit_and_cursor() -> None:
    statuses = [
        {
            "type": "status",
            "id": str(i),
            "url": f"https://x.com/simonw/status/{i}",
            "text": f"Post #{i}",
            "likes": i,
            "reposts": 1,
            "created_at": "Mon Nov 30 00:37:18 +0000 2026",
            "author": {
                "screen_name": "simonw",
                "name": "Simon",
                "description": "Datasette",
                "followers": 90000,
                "following": 500,
                "statuses": 12000,
                "verification": {"verified": True},
            },
        }
        for i in range(18)
    ]

    @dataclass
    class _Fx2Http:
        async def get(self, url: str, **kwargs: object) -> HttpResponse:
            return HttpResponse(
                status_code=200,
                url=url,
                text=json.dumps(
                    {"code": 200, "results": statuses, "cursor": {"bottom": "NEXT_CUR_1"}}
                ),
                headers={},
            )

    ctx = AdapterContext(config=OmniConfig(), http=_Fx2Http())  # type: ignore[arg-type]
    res = await fetch_x_profile(ctx, "simonw", limit=5)
    assert res.ok and res.strategy_used == "fxembed_v2_timeline"
    assert len(res.items) == 5
    assert res.next_cursor == "NEXT_CUR_1"
    assert res.profile is not None and res.profile.followers == 90000


def test_timefilter_utc7_and_missing_timestamps() -> None:
    now_utc = datetime(2026, 11, 30, 3, 0, 0, tzinfo=UTC)  # 10:00 ICT (UTC+7)
    since_dt, until_dt = resolve_time_window("morning", None, "Asia/Ho_Chi_Minh", now=now_utc)
    assert since_dt == datetime(2026, 11, 29, 17, 0, 0, tzinfo=UTC)
    assert until_dt == now_utc

    assert parse_item_timestamp("Mon Nov 30 00:37:18 +0000 2026") is not None
    items = [
        IntelItem(
            platform=Platform.X,
            url="https://x.com/a/status/1",
            text="In window",
            published_at="2026-11-30T01:00:00Z",  # 08:00 ICT
        ),
        IntelItem(
            platform=Platform.X,
            url="https://x.com/a/status/2",
            text="Too old",
            published_at="2026-11-29T16:00:00Z",  # 23:00 ICT prev day
        ),
        IntelItem(
            platform=Platform.X,
            url="https://x.com/a/status/3",
            text="No timestamp",
            published_at=None,
        ),
    ]
    matched, missing = filter_items_by_window(items, since_dt, until_dt)
    assert [m.url for m in matched] == ["https://x.com/a/status/1"]
    assert missing == 1


def test_provider_health_circuit_breaker(tmp_path: Path) -> None:
    store = CacheStore(tmp_path / "cache.db")
    assert store.is_provider_available("nitter:https://xcancel.com") == (True, 0)

    store.record_provider_failure(
        "nitter:https://xcancel.com",
        ErrorCode.RATE_LIMITED,
        "HTTP 429",
        retry_after_seconds=120,
    )
    avail, rem = store.is_provider_available("nitter:https://xcancel.com")
    assert avail is False and 1 <= rem <= 120

    health = store.get_provider_health()
    assert health[0]["status"] == "cooldown"

    store.record_provider_success("nitter:https://xcancel.com")
    assert store.is_provider_available("nitter:https://xcancel.com") == (True, 0)
    assert store.reset_provider_health() == 1


async def test_x_session_twitter_cli_and_official_api(tmp_path: Path, monkeypatch: object) -> None:
    raw_cli = json.dumps(
        {
            "data": [
                {
                    "id": "555",
                    "text": "Realtime tweet",
                    "createdAt": "2026-11-30T02:00:00Z",
                    "author": {"screenName": "dev", "name": "Dev"},
                    "metrics": {"likes": 7, "retweets": 2},
                }
            ]
        }
    )
    parsed = parse_twitter_cli_json(raw_cli)
    assert len(parsed) == 1 and parsed[0].url == "https://x.com/dev/status/555"

    # Mock subprocess for search_x_twitter_cli (both success and SESSION_EXPIRED)
    class _FakeProc:
        def __init__(self, rc: int, out: bytes, err: bytes) -> None:
            self.returncode = rc
            self._out = out
            self._err = err

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._out, self._err

    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/twitter")  # type: ignore[attr-defined]

    async def ok_exec(*args: object, **kwargs: object) -> _FakeProc:
        return _FakeProc(0, raw_cli.encode(), b"")

    monkeypatch.setattr("asyncio.create_subprocess_exec", ok_exec)  # type: ignore[attr-defined]
    ctx = AdapterContext(config=OmniConfig(home_dir=tmp_path, x_bearer_token="tok"), http=None)  # type: ignore[arg-type]
    ok_res = await search_x_twitter_cli(ctx, "AI", limit=5)
    assert ok_res.ok and ok_res.items[0].id == "555"

    async def expired_exec(*args: object, **kwargs: object) -> _FakeProc:
        return _FakeProc(1, b"", b"401 Unauthorized: cookie expired")

    monkeypatch.setattr("asyncio.create_subprocess_exec", expired_exec)  # type: ignore[attr-defined]
    exp_res = await search_x_twitter_cli(ctx, "AI", limit=5)
    assert not exp_res.ok and exp_res.error_code == ErrorCode.SESSION_EXPIRED

    # Official API mock (200 empty -> NO_RESULTS, 429 -> RATE_LIMITED)
    @dataclass
    class _OfficialHttp:
        code: int
        body: str

        async def get(self, url: str, **kwargs: object) -> HttpResponse:
            return HttpResponse(
                status_code=self.code,
                url=url,
                text=self.body,
                headers={"retry-after": "60"} if self.code == 429 else {},
            )

    ctx_empty = AdapterContext(
        config=OmniConfig(home_dir=tmp_path, x_bearer_token="tok"),
        http=_OfficialHttp(200, '{"meta":{"result_count":0}}'),  # type: ignore[arg-type]
    )
    res_empty = await search_x_official_api(ctx_empty, "nothing")
    assert not res_empty.ok and res_empty.error_code == ErrorCode.NO_RESULTS

    ctx_429 = AdapterContext(
        config=OmniConfig(home_dir=tmp_path, x_bearer_token="tok"),
        http=_OfficialHttp(429, "{}"),  # type: ignore[arg-type]
    )
    res_429 = await search_x_official_api(ctx_429, "ai")
    assert not res_429.ok and res_429.error_code == ErrorCode.RATE_LIMITED
    assert res_429.provider_errors[0].retry_after == 60


async def test_multi_search_preserves_provider_errors_and_watchlist_run(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    client = OmniClient(OmniConfig(home_dir=tmp_path))

    async def fake_search_x(*args: object, **kwargs: object) -> ScrapeResult:
        return ScrapeResult(
            ok=False,
            platform=Platform.X,
            query_or_url="ai",
            error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
            error_message="503 from upstream",
            provider_errors=[
                ProviderError(
                    provider="fx_search", code=ErrorCode.UPSTREAM_UNAVAILABLE, message="503"
                )
            ],
        )

    async def fake_hn(*args: object, **kwargs: object) -> list[IntelItem]:
        return [
            IntelItem(
                platform=Platform.WEB,
                url="https://news.ycombinator.com/item?id=1",
                title="HN Hit",
                text="Details",
                published_at="2026-11-30T02:00:00Z",
            )
        ]

    monkeypatch.setattr("super_crawl.adapters.x_twitter.search_x", fake_search_x)  # type: ignore[attr-defined]
    monkeypatch.setattr("super_crawl.adapters.search.hackernews_search", fake_hn)  # type: ignore[attr-defined]

    ms = await multi_search(client.ctx, "ai", sources=["x", "hn"], limit_per_source=5)
    assert ms.ok and ms.degraded is True
    assert ms.coverage == "global"
    assert len(ms.provider_errors) == 1
    assert ms.provider_errors[0].provider == "fx_search"

    # Watchlist CRUD + run
    client.watchlists.add_entry("tech", Platform.X, "@simonw", label="Simon")
    client.watchlists.add_entry("tech", Platform.TELEGRAM, "durov")
    assert len(client.watchlists.get_watchlist("tech")) == 2

    async def fake_profile(plat: Platform, handle: str, **kwargs: object) -> ScrapeResult:
        if plat == Platform.X:
            return ScrapeResult(
                ok=True,
                platform=Platform.X,
                query_or_url=handle,
                items=[
                    IntelItem(
                        platform=Platform.X,
                        id="900",
                        url="https://x.com/simonw/status/900",
                        text="Recent X update",
                        published_at="2026-11-30T02:00:00Z",
                    )
                ],
                strategy_used="fxembed_v2_timeline",
            )
        return ScrapeResult(
            ok=False,
            platform=plat,
            query_or_url=handle,
            error_code=ErrorCode.AUTH_WALL,
            error_message="Private channel",
        )

    monkeypatch.setattr(client, "profile", fake_profile)  # type: ignore[attr-defined]
    wl_res = await client.run_watchlist("tech", since="2026-11-30", timezone="Asia/Ho_Chi_Minh")
    assert wl_res.ok and wl_res.coverage == "watchlist" and wl_res.degraded is True
    assert len(wl_res.items) == 1
    assert len(wl_res.provider_errors) == 1
    assert client.cache.stats()["archive_items"] >= 1
