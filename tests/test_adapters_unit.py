"""Unit tests for v0.2.0 adapters: Jina fallback, structured extract, crawler, GitHub, knowledge, and social."""

from __future__ import annotations

import json
from dataclasses import dataclass

from super_crawl.adapters.base import AdapterContext
from super_crawl.adapters.bluesky import parse_bsky_post
from super_crawl.adapters.crawler import crawl_site, map_site, parse_sitemap_locs
from super_crawl.adapters.facebook import is_fb_auth_wall, parse_facebook_html, to_mbasic_url
from super_crawl.adapters.github import parse_github_issue_payload, parse_github_repo_payload
from super_crawl.adapters.knowledge import parse_arxiv_atom, parse_wikipedia_opensearch
from super_crawl.adapters.reddit import parse_reddit_listing
from super_crawl.adapters.rss import parse_rss_xml
from super_crawl.adapters.telegram import parse_telegram_channel_html
from super_crawl.adapters.web import (
    extract_web_markdown,
    fetch_web_url,
    parse_jina_response,
    parse_structured_html,
)
from super_crawl.adapters.x_twitter import (
    parse_fxtwitter_tweet,
    parse_nitter_rss,
    parse_syndication_html,
)
from super_crawl.adapters.youtube import extract_youtube_video_id
from super_crawl.config import OmniConfig
from super_crawl.http_client import HttpResponse


@dataclass
class _StubHttp:
    routes: dict[str, HttpResponse]

    async def get(self, url: str, **kwargs: object) -> HttpResponse:
        if url in self.routes:
            return self.routes[url]
        return HttpResponse(status_code=404, url=url, text="", headers={})


def test_parse_fxtwitter_tweet_with_quote_and_reply_meta() -> None:
    payload = {
        "id": "999",
        "url": "https://x.com/alice/status/999",
        "text": "Testing omnisift",
        "created_at": "2026-01-01T00:00:00Z",
        "likes": 42,
        "retweets": 7,
        "replies": 3,
        "views": 1200,
        "replying_to": "bob",
        "replying_to_status": "888",
        "author": {"name": "Alice", "screen_name": "alice"},
        "media": {"all": [{"type": "photo", "url": "https://pbs.twimg.com/media/1.jpg"}]},
        "quote": {"text": "Quoted line", "author": {"screen_name": "bob"}},
    }
    item = parse_fxtwitter_tweet(payload)
    assert item.id == "999"
    assert item.extra["replying_to"] == "bob"
    assert "[Quoted @bob]: Quoted line" in item.text
    assert item.metrics is not None and item.metrics.likes == 42


def test_parse_syndication_and_nitter_rss() -> None:
    next_data = {
        "props": {
            "pageProps": {
                "timeline": {
                    "entries": [
                        {
                            "content": {
                                "tweet": {
                                    "id_str": "111",
                                    "full_text": "Hello from syndication",
                                    "favorite_count": 10,
                                    "retweet_count": 2,
                                    "reply_count": 1,
                                    "user": {
                                        "screen_name": "tester",
                                        "name": "Tester",
                                        "followers_count": 500,
                                    },
                                }
                            }
                        }
                    ]
                }
            }
        }
    }
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></html>'
    profile, items = parse_syndication_html(html, "tester")
    assert profile is not None and profile.followers == 500
    assert len(items) == 1

    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>@demo</title>
    <item>
      <title>Demo post</title>
      <link>https://xcancel.com/demo/status/555#m</link>
      <description><![CDATA[<p>Body <b>bold</b></p>]]></description>
      <author>@demo</author>
    </item></channel></rss>"""
    rss_items = parse_nitter_rss(xml)
    assert rss_items[0].url == "https://x.com/demo/status/555"


def test_facebook_reddit_bluesky_telegram_youtube_parsers() -> None:
    assert (
        to_mbasic_url("https://www.facebook.com/nintendo") == "https://mbasic.facebook.com/nintendo"
    )
    assert is_fb_auth_wall(
        "<html><body>You must log in to continue</body></html>", "https://m.facebook.com/login/"
    )
    fb_html = """<html><head><meta property="og:title" content="Public Tech Page" /></head>
    <body><article>New release v2.0 is now live for everyone.<a href="/posts/123">Read</a></article></body></html>"""
    profile, items = parse_facebook_html(fb_html, "https://www.facebook.com/tech", "fb_mbasic")
    assert profile is not None and len(items) == 1

    reddit_items = parse_reddit_listing(
        {
            "data": {
                "children": [
                    {
                        "kind": "t3",
                        "data": {
                            "id": "abc",
                            "title": "Python 3.12 tips",
                            "selftext": "Use uv",
                            "permalink": "/r/Python/comments/abc/tips/",
                            "author": "pydev",
                            "score": 99,
                            "num_comments": 12,
                            "subreddit": "Python",
                        },
                    }
                ]
            }
        }
    )
    assert reddit_items[0].metrics is not None and reddit_items[0].metrics.likes == 99

    bsky_item = parse_bsky_post(
        {
            "uri": "at://did:plc:xyz/app.bsky.feed.post/3k2",
            "author": {"handle": "alice.bsky.social", "displayName": "Alice"},
            "record": {"text": "Hello Bluesky!"},
        }
    )
    assert bsky_item.url == "https://bsky.app/profile/alice.bsky.social/post/3k2"

    tg_html = """
    <div class="tgme_channel_info_header_title">Demo Channel</div>
    <div class="tgme_channel_info_counter"><span class="counter_value">12.5K</span></div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="demochannel/42">
        <div class="tgme_widget_message_text">First announcement</div>
        <a class="tgme_widget_message_date" href="https://t.me/demochannel/42"></a>
        <span class="tgme_widget_message_views">1.2K</span>
      </div>
    </div>"""
    tg_profile, tg_items = parse_telegram_channel_html(tg_html, "demochannel")
    assert tg_profile is not None and tg_profile.followers == 12500
    assert tg_items[0].metrics is not None and tg_items[0].metrics.views == 1200

    assert extract_youtube_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    rss_items = parse_rss_xml(
        "<rss version='2.0'><channel><item><title>Feed Item</title><link>https://example.com/1</link><description>Hello</description></item></channel></rss>",
        "https://example.com/rss",
    )
    assert rss_items[0].title == "Feed Item"


async def test_web_jina_fallback_and_structured_extract() -> None:
    title, text, _ = extract_web_markdown(
        "<html><head><title>Article</title></head><body><main><p>Main content paragraph with enough words to extract cleanly.</p></main></body></html>",
        "https://example.com/post",
    )
    assert title == "Article" and "Main content paragraph" in text

    jina_title, jina_body, jina_pub = parse_jina_response(
        "Title: Demo\nPublished Time: 2026-01-01\nMarkdown Content:\n# Heading\nHello world body.",
        "https://protected.example",
    )
    assert jina_title == "Demo" and jina_pub == "2026-01-01" and "Hello world body." in jina_body

    stub = _StubHttp(
        routes={
            "https://cf.example/post": HttpResponse(
                status_code=403,
                url="https://cf.example/post",
                text="<html><title>Just a moment...</title></html>",
                headers={},
            ),
            "https://r.jina.ai/https://cf.example/post": HttpResponse(
                status_code=200,
                url="https://r.jina.ai/https://cf.example/post",
                text="Title: Bypassed\nMarkdown Content:\nClean markdown extracted via Jina Reader fallback.",
                headers={},
            ),
        }
    )
    ctx = AdapterContext(config=OmniConfig(), http=stub)  # type: ignore[arg-type]
    res = await fetch_web_url(ctx, "https://cf.example/post")
    assert res.ok and res.strategy_used == "jina_reader"
    assert res.items[0].title == "Bypassed"

    structured_html = """<html><head>
      <title>Shop</title>
      <script type="application/ld+json">{"@type":"Product","name":"Widget"}</script>
    </head><body>
      <h1>Widget Pro</h1>
      <a href="/buy">Buy Now</a>
      <table><tr><th>Plan</th><th>Price</th></tr><tr><td>Free</td><td>$0</td></tr></table>
    </body></html>"""
    ext = parse_structured_html(structured_html, "https://shop.example", css_selectors={"h1": "h1"})
    assert ext.ok and ext.json_ld[0]["@type"] == "Product"
    assert ext.matches["h1"] == ["Widget Pro"]
    assert ext.tables[0][1] == ["Free", "$0"]
    assert "https://shop.example/buy" in ext.links


async def test_map_site_and_crawl_site() -> None:
    xml = "<urlset><url><loc>https://docs.example/guide</loc></url></urlset>"
    children, pages = parse_sitemap_locs(xml)
    assert children == [] and pages == ["https://docs.example/guide"]

    stub = _StubHttp(
        routes={
            "https://docs.example/robots.txt": HttpResponse(
                status_code=200,
                url="https://docs.example/robots.txt",
                text="Sitemap: https://docs.example/sitemap.xml",
                headers={},
            ),
            "https://docs.example/sitemap.xml": HttpResponse(
                status_code=200,
                url="https://docs.example/sitemap.xml",
                text=xml,
                headers={},
            ),
            "https://docs.example": HttpResponse(
                status_code=200,
                url="https://docs.example",
                text="<html><title>Home</title><body><main><p>Welcome to the docs home page with full details.</p><a href='/guide'>Guide</a></main></body></html>",
                headers={"content-type": "text/html"},
            ),
            "https://docs.example/guide": HttpResponse(
                status_code=200,
                url="https://docs.example/guide",
                text="<html><title>Guide</title><body><main><p>Step by step guide content for users.</p></main></body></html>",
                headers={"content-type": "text/html"},
            ),
        }
    )
    ctx = AdapterContext(config=OmniConfig(), http=stub)  # type: ignore[arg-type]
    sm = await map_site(ctx, "https://docs.example", limit=20)
    assert sm.ok and "https://docs.example/guide" in sm.urls

    crawled = await crawl_site(ctx, "https://docs.example", max_pages=5, max_depth=1, concurrency=2)
    assert crawled.ok and len(crawled.items) == 2


def test_github_and_knowledge_parsers() -> None:
    repo_item = parse_github_repo_payload(
        {
            "id": 1,
            "full_name": "astral-sh/uv",
            "html_url": "https://github.com/astral-sh/uv",
            "description": "Fast Python package manager",
            "language": "Rust",
            "stargazers_count": 50000,
            "forks_count": 1500,
            "open_issues_count": 200,
            "topics": ["python", "rust"],
            "owner": {"login": "astral-sh"},
        },
        readme_text="# uv\nFast installer.",
    )
    assert repo_item.title == "astral-sh/uv"
    assert "## README" in repo_item.text

    issue_item = parse_github_issue_payload(
        {
            "number": 10,
            "title": "Add MCP support",
            "body": "Please add MCP",
            "user": {"login": "tri"},
        },
        comments=[{"user": {"login": "dev"}, "body": "Shipped in v0.2"}],
    )
    assert "[@dev]: Shipped in v0.2" in issue_item.text

    wiki_items = parse_wikipedia_opensearch(
        [
            "MCP",
            ["Model Context Protocol"],
            ["Open standard"],
            ["https://en.wikipedia.org/wiki/Model_Context_Protocol"],
        ]
    )
    assert len(wiki_items) == 1 and wiki_items[0].title == "Model Context Protocol"

    arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2601.00001v1</id>
        <title>Agentic Web Scraping</title>
        <summary>We study zero-login scraping.</summary>
        <published>2026-01-01T00:00:00Z</published>
        <author><name>Alice Smith</name></author>
        <link href="http://arxiv.org/abs/2601.00001v1" rel="alternate" type="text/html"/>
        <link title="pdf" href="http://arxiv.org/pdf/2601.00001v1" rel="related" type="application/pdf"/>
      </entry>
    </feed>"""
    arxiv_items = parse_arxiv_atom(arxiv_xml, limit=5)
    assert len(arxiv_items) == 1
    assert arxiv_items[0].title == "Agentic Web Scraping"
    assert arxiv_items[0].media[0].kind == "pdf"


async def test_google_news_decode_and_locale_detection() -> None:
    from super_crawl.adapters.gnews import (
        decode_google_news_url,
        has_vietnamese_chars,
        is_google_news_article_url,
    )

    assert has_vietnamese_chars("google ultra thủ thuật") is True
    assert has_vietnamese_chars("google ai ultra tips") is False
    assert is_google_news_article_url("https://news.google.com/rss/articles/CBMi123?oc=5") is True
    assert is_google_news_article_url("https://news.google.com/rss/search?q=ai") is False

    @dataclass
    class _GNewsHttp:
        async def get(self, url: str, **kwargs: object) -> HttpResponse:
            return HttpResponse(
                status_code=200,
                url=url,
                text='<div data-n-a-sg="SIG123" data-n-a-ts="1700000000"></div>',
                headers={},
            )

        async def post(self, url: str, **kwargs: object) -> HttpResponse:
            return HttpResponse(
                status_code=200,
                url=url,
                text=r')]}\'\n[["wrb.fr","Fbv4je","[\"garturlres\",\"https://x.com/superalesha/status/123\",1]"]]',
                headers={},
            )

    ctx = AdapterContext(config=OmniConfig(), http=_GNewsHttp())  # type: ignore[arg-type]
    decoded = await decode_google_news_url(
        ctx, "https://news.google.com/rss/articles/CBMiTestArt?oc=5"
    )
    assert decoded == "https://x.com/superalesha/status/123"
