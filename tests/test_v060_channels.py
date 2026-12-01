"""Offline unit and contract tests for OmniSift v0.6.0 channels, Wayback fallback, llms.txt, and 22-platform OSINT."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.bilibili import (
    fetch_bilibili_url,
    parse_bilibili_popular_json,
    search_bilibili,
)
from super_crawl.adapters.crawler import map_site, parse_llms_txt_urls
from super_crawl.adapters.instagram import fetch_instagram_url, parse_instagram_embed_html
from super_crawl.adapters.linkedin import (
    fetch_linkedin_url,
    parse_linkedin_guest_jobs_html,
    parse_linkedin_json_ld,
)
from super_crawl.adapters.newsletters import (
    fetch_medium_url,
    fetch_substack_url,
    parse_substack_archive_json,
    parse_substack_post_json,
)
from super_crawl.adapters.osint import DEFAULT_PROBES, check_username_osint
from super_crawl.adapters.search import multi_search
from super_crawl.adapters.tech_community import (
    fetch_huggingface_url,
    fetch_lemmy_url,
    fetch_lobsters_url,
    fetch_package_url,
    fetch_stackoverflow_url,
    normalize_npm_package,
    normalize_pypi_package,
    parse_devto_articles,
    parse_hf_daily_papers,
    parse_hf_models,
    parse_itunes_podcasts,
    parse_lemmy_posts,
    parse_lobsters_stories,
    parse_stackexchange_items,
    search_devto,
    search_huggingface,
    search_lemmy,
    search_lobsters,
    search_packages,
    search_podcasts,
    search_stackoverflow,
)
from super_crawl.adapters.threads import (
    fetch_threads_url,
    parse_threads_embedded_json,
    search_threads,
)
from super_crawl.adapters.web import fetch_via_wayback, fetch_web_url
from super_crawl.config import OmniConfig, load_config
from super_crawl.http_client import HttpResponse
from super_crawl.mcp_server import (
    ProfileInput,
    ResearchInput,
    SearchInput,
    WatchlistManageInput,
    super_crawl_status,
)
from super_crawl.models import ErrorCode, IntelItem, Platform
from super_crawl.router import OmniClient, detect_platform


@dataclass
class _RouteStubHttp:
    routes: dict[str, HttpResponse] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        params = kwargs.get("params")
        key = url
        if isinstance(params, dict) and params:
            qs = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
            key_with_qs = f"{url}?{qs}"
            self.calls.append(key_with_qs)
            if key_with_qs in self.routes:
                return self.routes[key_with_qs]
        else:
            self.calls.append(url)
        if key in self.routes:
            return self.routes[key]
        return HttpResponse(status_code=404, url=url, text="", headers={})


def _make_ctx(
    tmp_path: Path, routes: dict[str, HttpResponse]
) -> tuple[AdapterContext, _RouteStubHttp]:
    http = _RouteStubHttp(routes=routes)
    cfg = OmniConfig(home_dir=tmp_path)
    return AdapterContext(config=cfg, http=http), http  # type: ignore[arg-type]


def test_detect_platform_v060_urls_and_blog_guard() -> None:
    assert detect_platform("https://www.threads.com/@zuck/post/CuW6-7Ky_fR") == Platform.THREADS
    assert detect_platform("https://threads.net/@simonw") == Platform.THREADS
    assert detect_platform("https://www.instagram.com/p/C12345/") == Platform.INSTAGRAM
    assert detect_platform("https://oneusefulthing.substack.com/p/ai-tools") == Platform.SUBSTACK
    assert detect_platform("https://medium.com/@netflixtechblog/scaling") == Platform.MEDIUM
    assert detect_platform("https://engineering.medium.com/some-post") == Platform.MEDIUM
    assert detect_platform("https://www.linkedin.com/jobs/view/123456") == Platform.LINKEDIN
    assert detect_platform("https://www.bilibili.com/video/BV1xx411c7mD") == Platform.BILIBILI
    assert detect_platform("https://b23.tv/abc123") == Platform.BILIBILI
    assert detect_platform("https://huggingface.co/papers") == Platform.HUGGINGFACE
    assert detect_platform("https://hf.co/meta-llama/Llama-3.1-8B") == Platform.HUGGINGFACE
    assert detect_platform("https://dev.to/t/python") == Platform.DEVTO
    assert detect_platform("https://stackoverflow.com/questions/11227809") == Platform.STACKOVERFLOW
    assert detect_platform("https://lobste.rs/hottest.json") == Platform.LOBSTERS
    assert detect_platform("https://lemmy.world/c/technology") == Platform.LEMMY
    assert detect_platform("https://fediverse.example.org/post/987654") == Platform.LEMMY
    assert detect_platform("https://pypi.org/project/httpx/") == Platform.PACKAGE
    assert detect_platform("https://www.npmjs.com/package/zod") == Platform.PACKAGE
    # Ensure generic blog slugs `/post/<slug>` stay WEB rather than colliding with Lemmy.
    assert detect_platform("https://example.com/post/my-blog-post") == Platform.WEB


def test_parse_threads_embedded_json_and_profile_metrics() -> None:
    payload = {
        "require": [
            [
                "ScheduledServerJS",
                {
                    "thread_items": [
                        {
                            "post": {
                                "pk": "314159",
                                "code": "CuW6-7Ky_fR",
                                "caption": {"text": "First post on Threads."},
                                "taken_at": 1700000000,
                                "like_count": 4200,
                                "text_post_app_info": {
                                    "direct_reply_count": 120,
                                    "repost_count": 45,
                                    "quote_count": 12,
                                },
                                "user": {
                                    "username": "zuck",
                                    "full_name": "Mark Zuckerberg",
                                    "follower_count": 1000000,
                                    "biography": "Building.",
                                    "is_verified": True,
                                },
                            }
                        }
                    ]
                },
            ]
        ]
    }
    html = f'<html><script type="application/json">{json.dumps(payload)}</script></html>'
    profile, items = parse_threads_embedded_json(
        html, "https://www.threads.com/@zuck/post/CuW6-7Ky_fR"
    )
    assert profile is not None
    assert profile.platform == Platform.THREADS
    assert profile.handle == "zuck"
    assert profile.followers == 1000000
    assert profile.verified is True
    assert len(items) == 1
    assert items[0].url == "https://www.threads.com/@zuck/post/CuW6-7Ky_fR"
    assert items[0].metrics is not None
    assert items[0].metrics.likes == 4200
    assert items[0].metrics.replies == 120
    assert items[0].metrics.reposts == 45
    assert items[0].published_at is not None


async def test_threads_search_hydrates_top_posts(tmp_path: Path, monkeypatch: Any) -> None:
    post_url = "https://www.threads.com/@alice/post/AbCd123"
    html = (
        '<meta property="og:title" content="@alice on Threads" />'
        '<meta property="og:description" content="Hydrated Threads post body" />'
    )
    ctx, _ = _make_ctx(
        tmp_path,
        {post_url: HttpResponse(status_code=200, url=post_url, text=html, headers={})},
    )

    async def fake_ddg(query: str, **kwargs: Any) -> list[IntelItem]:
        return [
            IntelItem(
                platform=Platform.THREADS,
                kind="post",
                url=post_url,
                title="Stub hit",
                text="Snippet",
                strategy_used="ddg_site_threads",
            )
        ]

    monkeypatch.setattr("super_crawl.adapters.search.ddg_search", fake_ddg)
    res = await search_threads(ctx, "ai tools", limit=3)
    assert res.ok is True
    assert res.items[0].text == "Hydrated Threads post body"
    res404 = await fetch_threads_url(ctx, "https://www.threads.com/@missing/post/NONE")
    assert res404.ok is False and res404.error_code == ErrorCode.NOT_FOUND


async def test_instagram_embed_ytdlp_and_authwall(tmp_path: Path, monkeypatch: Any) -> None:
    embed_html = """
    <html><body>
      <a class="Username">instagram</a>
      <div class="Caption"><a class="CaptionUsername">instagram</a>Hello world!</div>
      <div class="SocialProof"><a>1,234 likes</a></div>
      <img class="EmbeddedMediaImage" src="https://cdn.example.com/ig.jpg" />
    </body></html>
    """
    parsed = parse_instagram_embed_html(
        embed_html, "https://www.instagram.com/p/Ctest1/embed/captioned/"
    )
    assert parsed is not None
    assert parsed.platform == Platform.INSTAGRAM
    assert parsed.text == "Hello world!"
    assert parsed.metrics is not None and parsed.metrics.likes == 1234
    assert parsed.media and parsed.media[0].url == "https://cdn.example.com/ig.jpg"

    ctx, _ = _make_ctx(
        tmp_path,
        {
            "https://www.instagram.com/p/Ctest1/embed/captioned/": HttpResponse(
                status_code=200,
                url="https://www.instagram.com/p/Ctest1/embed/captioned/",
                text=embed_html,
                headers={},
            )
        },
    )
    ok_res = await fetch_instagram_url(ctx, "https://www.instagram.com/p/Ctest1/")
    assert ok_res.ok is True and ok_res.strategy_used == "instagram_embed"

    # Mock embed failure -> yt-dlp hit
    ctx_yt, _ = _make_ctx(tmp_path, {})

    async def fake_ytdlp(_ctx: AdapterContext, url: str) -> IntelItem | None:
        return IntelItem(
            platform=Platform.INSTAGRAM,
            kind="video",
            url=url,
            text="Reel from ytdlp",
            strategy_used="instagram_ytdlp",
        )

    monkeypatch.setattr("super_crawl.adapters.instagram._fetch_instagram_ytdlp", fake_ytdlp)
    yt_res = await fetch_instagram_url(ctx_yt, "https://www.instagram.com/reel/Creel1/")
    assert yt_res.ok is True and yt_res.strategy_used == "yt_dlp_instagram"

    # Mock all blocked -> AUTH_WALL
    async def no_ytdlp(_ctx: AdapterContext, _url: str) -> IntelItem | None:
        return None

    monkeypatch.setattr("super_crawl.adapters.instagram._fetch_instagram_ytdlp", no_ytdlp)
    blocked = await fetch_instagram_url(ctx_yt, "https://www.instagram.com/p/Private1/")
    assert blocked.ok is False and blocked.error_code == ErrorCode.AUTH_WALL


async def test_substack_and_medium_parsers_and_fallbacks(tmp_path: Path, monkeypatch: Any) -> None:
    raw_post = {
        "id": 91,
        "slug": "future-of-work",
        "title": "Future of Work",
        "canonical_url": "https://oneusefulthing.org/p/future-of-work",
        "body_html": "<p>Real newsletter paragraph.</p>",
        "post_date": "2026-11-29T10:00:00Z",
        "reaction_count": 88,
        "comment_count": 12,
        "restacks": 5,
        "publishedBylines": [{"name": "Ethan Mollick", "handle": "emollick"}],
    }
    post_item = parse_substack_post_json(raw_post, "https://oneusefulthing.org/p/future-of-work")
    assert post_item.platform == Platform.SUBSTACK
    assert post_item.metrics is not None and post_item.metrics.likes == 88
    assert post_item.author is not None and post_item.author.handle == "emollick"

    arch = parse_substack_archive_json({"posts": [raw_post]}, "https://oneusefulthing.org", limit=5)
    assert len(arch) == 1 and arch[0].url == "https://oneusefulthing.org/p/future-of-work"

    ctx, _ = _make_ctx(
        tmp_path,
        {
            "https://oneusefulthing.org/api/v1/posts/future-of-work": HttpResponse(
                status_code=200,
                url="https://oneusefulthing.org/api/v1/posts/future-of-work",
                text=json.dumps(raw_post),
                headers={},
            )
        },
    )
    sub_res = await fetch_substack_url(ctx, "https://oneusefulthing.org/p/future-of-work")
    assert sub_res.ok is True and sub_res.strategy_used == "substack_post_api"

    # Medium: RSS profile feed & article Jina fallback
    rss_xml = """<?xml version="1.0"?><rss version="2.0"><channel><title>Tech</title>
    <item><title>Scaling Queue</title><link>https://medium.com/@eng/scaling-1</link><description>Fast feed</description></item>
    </channel></rss>"""
    ctx_med, _ = _make_ctx(
        tmp_path,
        {
            "https://medium.com/feed/@eng": HttpResponse(
                status_code=200,
                url="https://medium.com/feed/@eng",
                text=rss_xml,
                headers={"content-type": "application/xml"},
            ),
            "https://r.jina.ai/https://medium.com/@eng/scaling-1": HttpResponse(
                status_code=200,
                url="https://r.jina.ai/https://medium.com/@eng/scaling-1",
                text="Title: Scaling Queue\n\nMarkdown Content:\n"
                + ("Detailed Medium article body. " * 10),
                headers={"content-type": "text/plain"},
            ),
        },
    )
    med_res = await fetch_medium_url(ctx_med, "https://medium.com/@eng")
    assert med_res.ok is True and med_res.items[0].platform == Platform.MEDIUM
    assert med_res.profile is not None and med_res.profile.strategy_used == "medium_rss"
    med_art = await fetch_medium_url(ctx_med, "https://medium.com/@eng/scaling-1")
    assert med_art.ok is True and "jina" in (med_art.strategy_used or "")


async def test_linkedin_parsers_and_authwall(tmp_path: Path) -> None:
    html_ld = """
    <html><head><script type="application/ld+json">
    {"@type":"Article","headline":"Agent Systems","articleBody":"Structured LinkedIn article","author":{"name":"Ada"},"datePublished":"2026-11-28"}
    </script></head><body></body></html>
    """
    ld_items = parse_linkedin_json_ld(html_ld, "https://www.linkedin.com/pulse/agent-systems")
    assert len(ld_items) == 1
    assert ld_items[0].strategy_used == "linkedin_json_ld"
    assert ld_items[0].author is not None and ld_items[0].author.name == "Ada"

    jobs_html = """
    <div class="base-card">
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/ai-engineer-998877?trk=x">View</a>
      <h3 class="base-search-card__title">AI Engineer</h3>
      <h4 class="base-search-card__subtitle">Acme Labs</h4>
      <span class="job-search-card__location">Remote</span>
      <time datetime="2026-11-25"></time>
    </div>
    """
    jobs = parse_linkedin_guest_jobs_html(jobs_html, limit=5)
    assert len(jobs) == 1 and jobs[0].id == "998877" and jobs[0].title == "AI Engineer"

    ctx_wall, _ = _make_ctx(
        tmp_path,
        {
            "https://www.linkedin.com/in/private-user": HttpResponse(
                status_code=999,
                url="https://www.linkedin.com/in/private-user",
                text="<html><title>Sign In | LinkedIn</title></html>",
                headers={},
            )
        },
    )
    wall = await fetch_linkedin_url(ctx_wall, "https://www.linkedin.com/in/private-user")
    assert wall.ok is False and wall.error_code == ErrorCode.AUTH_WALL


async def test_bilibili_parsers_fetch_and_search(tmp_path: Path, monkeypatch: Any) -> None:
    pop_payload = {
        "code": 0,
        "data": {
            "list": [
                {
                    "bvid": "BV1xx411c7mD",
                    "title": "Demo Video",
                    "desc": "Description text",
                    "pubdate": 1700000000,
                    "tname": "Tech",
                    "owner": {"mid": 42, "name": "UPMaster"},
                    "stat": {"view": 5000, "like": 300, "reply": 20, "favorite": 100, "share": 10},
                }
            ]
        },
    }
    pop_items = parse_bilibili_popular_json(pop_payload, limit=5)
    assert len(pop_items) == 1 and pop_items[0].id == "BV1xx411c7mD"
    assert pop_items[0].metrics is not None and pop_items[0].metrics.views == 5000

    ctx, _ = _make_ctx(
        tmp_path,
        {
            "https://api.bilibili.com/x/web-interface/popular?pn=1&ps=5": HttpResponse(
                status_code=200,
                url="https://api.bilibili.com/x/web-interface/popular",
                text=json.dumps(pop_payload),
                headers={},
            )
        },
    )
    pop_res = await fetch_bilibili_url(ctx, "https://www.bilibili.com/v/popular/all", limit=5)
    assert pop_res.ok is True and pop_res.items[0].id == "BV1xx411c7mD"

    async def fake_ddg(query: str, **kwargs: Any) -> list[IntelItem]:
        return [
            IntelItem(
                platform=Platform.BILIBILI,
                kind="video",
                url="https://www.bilibili.com/video/BV1xx411c7mD",
                title="Demo Video",
                text="Found on web",
                strategy_used="ddg_site_bilibili",
            )
        ]

    monkeypatch.setattr("super_crawl.adapters.search.ddg_search", fake_ddg)
    srch = await search_bilibili(ctx, "demo", limit=3)
    assert srch.ok is True and srch.items[0].platform == Platform.BILIBILI


async def test_tech_community_all_seven_parsers_and_fetch_search(tmp_path: Path) -> None:
    hf_papers = parse_hf_daily_papers(
        [
            {
                "title": "Paper One",
                "publishedAt": "2026-11-29T00:00:00Z",
                "numComments": 4,
                "submittedBy": {"name": "ak", "fullname": "AK"},
                "paper": {
                    "id": "2611.00001",
                    "ai_summary": "Short summary",
                    "upvotes": 42,
                    "authors": [{"name": "Alice"}],
                    "ai_keywords": ["agents"],
                },
            }
        ]
    )
    assert (
        len(hf_papers) == 1 and hf_papers[0].id == "2611.00001" and hf_papers[0].metrics.likes == 42
    )  # type: ignore[union-attr]

    hf_models = parse_hf_models(
        [
            {
                "id": "meta-llama/Llama-3",
                "likes": 100,
                "downloads": 5000,
                "pipeline_tag": "text-generation",
            }
        ]
    )
    assert len(hf_models) == 1 and hf_models[0].url == "https://huggingface.co/meta-llama/Llama-3"

    dev_articles = parse_devto_articles(
        [
            {
                "id": 7,
                "url": "https://dev.to/a/b",
                "title": "Dev Post",
                "description": "Summary",
                "tag_list": "python,ai",
                "user": {"username": "alice"},
                "public_reactions_count": 9,
            }
        ]
    )
    assert len(dev_articles) == 1 and dev_articles[0].tags == ["python", "ai"]

    so_items = parse_stackexchange_items(
        {
            "items": [
                {
                    "question_id": 11,
                    "link": "https://stackoverflow.com/questions/11",
                    "title": "Async help",
                    "score": 15,
                    "answer_count": 2,
                    "view_count": 900,
                    "creation_date": 1700000000,
                    "tags": ["python"],
                    "owner": {"display_name": "bob"},
                }
            ]
        }
    )
    assert len(so_items) == 1 and so_items[0].metrics.replies == 2  # type: ignore[union-attr]

    lob_items = parse_lobsters_stories(
        [
            {
                "short_id": "abc",
                "title": "Rust Compiler",
                "url": "https://example.com/r",
                "short_id_url": "https://lobste.rs/s/abc",
                "submitter_user": "jdoe",
                "score": 30,
                "comment_count": 8,
                "tags": ["rust"],
            }
        ]
    )
    assert len(lob_items) == 1 and lob_items[0].id == "abc"

    lemmy_items = parse_lemmy_posts(
        {
            "posts": [
                {
                    "post": {
                        "id": 55,
                        "ap_id": "https://lemmy.world/post/55",
                        "name": "Selfhost",
                        "body": "Notes",
                    },
                    "counts": {"score": 19, "comments": 3},
                    "creator": {"name": "mod"},
                    "community": {"name": "selfhosted"},
                }
            ]
        }
    )
    assert len(lemmy_items) == 1 and lemmy_items[0].tags == ["selfhosted"]

    pods = parse_itunes_podcasts(
        {
            "results": [
                {
                    "collectionId": 101,
                    "collectionName": "Latent Space",
                    "artistName": "swyx",
                    "collectionViewUrl": "https://podcasts.apple.com/us/podcast/id101",
                    "feedUrl": "https://feeds.example.com/ls.xml",
                    "primaryGenreName": "Technology",
                    "trackCount": 120,
                }
            ]
        }
    )
    assert len(pods) == 1 and pods[0].extra["feed_url"] == "https://feeds.example.com/ls.xml"

    pypi = normalize_pypi_package(
        {
            "info": {
                "name": "httpx",
                "version": "0.28.0",
                "summary": "Async HTTP",
                "keywords": "http,async",
                "package_url": "https://pypi.org/project/httpx/",
            }
        }
    )
    npm = normalize_npm_package(
        {
            "name": "zod",
            "dist-tags": {"latest": "3.24.0"},
            "description": "Schema validation",
            "time": {"3.24.0": "2026-01-01T00:00:00Z"},
        }
    )
    assert pypi is not None and pypi.id == "pypi:httpx"
    assert npm is not None and npm.id == "npm:zod"

    # Verify HTTP fetch + search functions end-to-end against stubbed HTTP responses
    routes = {
        "https://huggingface.co/api/daily_papers": HttpResponse(
            status_code=200,
            url="https://huggingface.co/api/daily_papers",
            text=json.dumps([{"title": "P1", "paper": {"id": "2611.1", "summary": "S1"}}]),
            headers={},
        ),
        "https://huggingface.co/api/models": HttpResponse(
            status_code=200,
            url="https://huggingface.co/api/models",
            text=json.dumps([{"id": "org/llama", "downloads": 10}]),
            headers={},
        ),
        "https://dev.to/api/articles": HttpResponse(
            status_code=200,
            url="https://dev.to/api/articles",
            text=json.dumps([{"id": 1, "url": "https://dev.to/x/y", "title": "Py"}]),
            headers={},
        ),
        "https://api.stackexchange.com/2.3/search/advanced": HttpResponse(
            status_code=200,
            url="https://api.stackexchange.com/2.3/search/advanced",
            text=json.dumps(
                {
                    "items": [
                        {
                            "question_id": 2,
                            "link": "https://stackoverflow.com/questions/2",
                            "title": "Q",
                        }
                    ]
                }
            ),
            headers={},
        ),
        "https://api.stackexchange.com/2.3/questions/1122": HttpResponse(
            status_code=200,
            url="https://api.stackexchange.com/2.3/questions/1122",
            text=json.dumps(
                {
                    "items": [
                        {
                            "question_id": 1122,
                            "link": "https://stackoverflow.com/questions/1122",
                            "title": "Sorted",
                            "body": "<p>Body</p>",
                        }
                    ]
                }
            ),
            headers={},
        ),
        "https://lobste.rs/hottest.json": HttpResponse(
            status_code=200,
            url="https://lobste.rs/hottest.json",
            text=json.dumps(
                [{"short_id": "x1", "title": "Python Tool", "url": "https://lobste.rs/s/x1"}]
            ),
            headers={},
        ),
        "https://lemmy.world/api/v3/search": HttpResponse(
            status_code=200,
            url="https://lemmy.world/api/v3/search",
            text=json.dumps(
                {
                    "posts": [
                        {"post": {"id": 9, "ap_id": "https://lemmy.world/post/9", "name": "Rust"}}
                    ]
                }
            ),
            headers={},
        ),
        "https://lemmy.world/api/v3/post": HttpResponse(
            status_code=200,
            url="https://lemmy.world/api/v3/post",
            text=json.dumps(
                {
                    "post_view": {
                        "post": {"id": 9, "ap_id": "https://lemmy.world/post/9", "name": "Rust"}
                    }
                }
            ),
            headers={},
        ),
        "https://itunes.apple.com/search": HttpResponse(
            status_code=200,
            url="https://itunes.apple.com/search",
            text=json.dumps(
                {
                    "results": [
                        {
                            "collectionId": 5,
                            "collectionName": "AI Pod",
                            "collectionViewUrl": "https://podcasts.apple.com/id5",
                        }
                    ]
                }
            ),
            headers={},
        ),
        "https://pypi.org/pypi/httpx/json": HttpResponse(
            status_code=200,
            url="https://pypi.org/pypi/httpx/json",
            text=json.dumps({"info": {"name": "httpx", "version": "0.28.0"}}),
            headers={},
        ),
        "https://registry.npmjs.org/-/v1/search": HttpResponse(
            status_code=200,
            url="https://registry.npmjs.org/-/v1/search",
            text=json.dumps(
                {
                    "objects": [
                        {
                            "package": {
                                "name": "zod",
                                "version": "3.24.0",
                                "links": {"npm": "https://www.npmjs.com/package/zod"},
                            }
                        }
                    ]
                }
            ),
            headers={},
        ),
    }
    ctx, _ = _make_ctx(tmp_path, routes)
    assert (await fetch_huggingface_url(ctx, "https://huggingface.co/papers")).ok is True
    assert (await search_huggingface(ctx, "llama", limit=5)).ok is True
    assert (await search_devto(ctx, "python", limit=5)).ok is True
    assert (
        await fetch_stackoverflow_url(ctx, "https://stackoverflow.com/questions/1122")
    ).ok is True
    assert (await search_stackoverflow(ctx, "httpx", limit=5)).ok is True
    assert (await fetch_lobsters_url(ctx, "https://lobste.rs/hottest")).ok is True
    assert (await search_lobsters(ctx, "python", limit=5)).ok is True
    assert (await fetch_lemmy_url(ctx, "https://lemmy.world/post/9")).ok is True
    assert (await search_lemmy(ctx, "rust", limit=5)).ok is True
    assert (await search_podcasts(ctx, "ai", limit=5)).ok is True
    assert (await fetch_package_url(ctx, "https://pypi.org/project/httpx/")).ok is True
    assert (await search_packages(ctx, "zod", limit=5)).ok is True


async def test_wayback_third_tier_web_fallback_and_llms_txt_discovery(tmp_path: Path) -> None:
    target = "https://archived.example.com/old-article"
    snap_url = f"https://web.archive.org/web/20250101000000/{target}"
    wayback_meta = {
        "archived_snapshots": {
            "closest": {"available": True, "url": snap_url, "timestamp": "20250101000000"}
        }
    }
    routes = {
        f"https://archive.org/wayback/available?url={target}": HttpResponse(
            status_code=200,
            url="https://archive.org/wayback/available",
            text=json.dumps(wayback_meta),
            headers={},
        ),
        snap_url: HttpResponse(
            status_code=200,
            url=snap_url,
            text="<html><head><title>Old Article</title></head><body><article><p>Recovered content from Internet Archive snapshot with enough body characters to pass trafilatura extraction cleanly.</p></article></body></html>",
            headers={"content-type": "text/html"},
        ),
        "https://docs.example.com/llms.txt": HttpResponse(
            status_code=200,
            url="https://docs.example.com/llms.txt",
            text="# Docs\n- [Guide](https://docs.example.com/guide)\n- https://docs.example.com/api\n",
            headers={},
        ),
        "https://docs.example.com/sitemap.xml": HttpResponse(
            status_code=404, url="https://docs.example.com/sitemap.xml", text="", headers={}
        ),
        "https://docs.example.com/": HttpResponse(
            status_code=200,
            url="https://docs.example.com/",
            text='<html><body><a href="/about">About</a></body></html>',
            headers={},
        ),
    }
    ctx, _ = _make_ctx(tmp_path, routes)
    wb = await fetch_via_wayback(ctx, target)
    assert wb is not None and wb.ok is True and wb.strategy_used == "wayback_machine"
    assert wb.items[0].extra["wayback_timestamp"] == "20250101000000"

    web_res = await fetch_web_url(ctx, target)
    assert web_res.ok is True and web_res.strategy_used == "wayback_machine"

    llms_urls = parse_llms_txt_urls(
        "- [Quickstart](/quickstart)\n- [Ref](https://docs.example.com/ref)",
        "https://docs.example.com",
    )
    assert llms_urls == ["https://docs.example.com/quickstart", "https://docs.example.com/ref"]

    mapped = await map_site(ctx, "https://docs.example.com", limit=10)
    assert mapped.ok is True
    assert "llms_txt" in mapped.sources
    assert "https://docs.example.com/guide" in mapped.urls


async def test_osint_22_platforms_and_json_detection(tmp_path: Path) -> None:
    assert len(DEFAULT_PROBES) == 22
    routes = {
        "https://huggingface.co/api/models?author=torvalds&limit=1": HttpResponse(
            status_code=200,
            url="https://huggingface.co/api/models?author=torvalds&limit=1",
            text=json.dumps([{"id": "torvalds/demo"}]),
            headers={},
        ),
        "https://torvalds.substack.com/api/v1/archive?limit=1": HttpResponse(
            status_code=200,
            url="https://torvalds.substack.com/api/v1/archive?limit=1",
            text=json.dumps([]),
            headers={},
        ),
        "https://api.stackexchange.com/2.3/users?inname=torvalds&site=stackoverflow&pagesize=1": HttpResponse(
            status_code=200,
            url="https://api.stackexchange.com/2.3/users",
            text=json.dumps(
                {
                    "items": [
                        {
                            "display_name": "torvalds",
                            "link": "https://stackoverflow.com/users/1/torvalds",
                        }
                    ]
                }
            ),
            headers={},
        ),
    }
    ctx, _ = _make_ctx(tmp_path, routes)
    res = await check_username_osint(ctx, "torvalds")
    assert res.checked_count == 22
    by_name = {h.platform: h for h in res.hits}
    assert by_name["HuggingFace"].exists is True
    assert by_name["Substack"].exists is False
    assert by_name["StackOverflow"].exists is True


async def test_router_profile_search_and_mcp_v060_contracts(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Check Pydantic input schemas accept v0.6.0 platforms & sources
    p_in = ProfileInput(platform="threads", handle="zuck")
    assert p_in.platform == "threads"
    s_in = SearchInput(
        query="agents", sources=["huggingface", "devto", "stackoverflow", "lobsters", "packages"]
    )
    assert len(s_in.sources) == 5
    r_in = ResearchInput(topic="agents", sources=["huggingface", "lobsters", "substack"])
    assert len(r_in.sources) == 3
    w_in = WatchlistManageInput(action="add", name="ai", platform="devto", target="ben")
    assert w_in.platform == "devto"

    # Check status tool reports v0.7.0 / super-crawl
    status = json.loads(await super_crawl_status())
    assert status["name"] == "super-crawl"
    assert status["version"] == "0.7.0"

    # Check OmniClient.profile routes new v0.6.0 platforms cleanly
    monkeypatch.setenv("SUPER_CRAWL_HOME", str(tmp_path))
    client = OmniClient(OmniConfig(home_dir=tmp_path))
    routes = {
        "https://dev.to/api/articles": HttpResponse(
            status_code=200,
            url="https://dev.to/api/articles",
            text=json.dumps(
                [
                    {
                        "id": 1,
                        "url": "https://dev.to/ben/hi",
                        "title": "Hi",
                        "user": {"username": "ben"},
                    }
                ]
            ),
            headers={},
        )
    }
    client.http = _RouteStubHttp(routes=routes)  # type: ignore[assignment]
    client.ctx = AdapterContext(config=client.config, http=client.http)
    prof_res = await client.profile(Platform.DEVTO, "ben", limit=5, use_cache=False)
    assert prof_res.ok is True and prof_res.items[0].platform == Platform.DEVTO

    # Check multi_search routes new sources cleanly
    async def ok_hf(_ctx: AdapterContext, q: str, limit: int = 8) -> Any:
        from super_crawl.models import ScrapeResult

        return ScrapeResult(
            ok=True,
            platform=Platform.HUGGINGFACE,
            query_or_url=q,
            items=[
                IntelItem(
                    platform=Platform.HUGGINGFACE, url="https://huggingface.co/a/b", title="M"
                )
            ],
        )

    monkeypatch.setattr("super_crawl.adapters.tech_community.search_huggingface", ok_hf)
    ms_res = await multi_search(client.ctx, "agents", sources=["huggingface"], limit_per_source=3)
    assert ms_res.ok is True and ms_res.items[0].platform == Platform.HUGGINGFACE


def test_config_super_crawl_env_precedence_and_legacy_fallback(
    tmp_path: Path, monkeypatch: Any
) -> None:
    legacy_home = tmp_path / "legacy"
    new_home = tmp_path / "new"
    monkeypatch.setenv("OMNISIFT_HOME", str(legacy_home))
    monkeypatch.setenv("OMNISIFT_PROXY", "http://legacy:8080")
    cfg_legacy = load_config()
    assert cfg_legacy.home_dir == legacy_home
    assert cfg_legacy.proxy_url == "http://legacy:8080"

    monkeypatch.setenv("SUPER_CRAWL_HOME", str(new_home))
    monkeypatch.setenv("SUPER_CRAWL_PROXY", "http://new:8080")
    cfg_new = load_config()
    assert cfg_new.home_dir == new_home
    assert cfg_new.proxy_url == "http://new:8080"
