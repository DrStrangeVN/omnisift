"""Zero-login tech, AI, developer, and creator community adapters.

Covers Hugging Face, Dev.to, Stack Overflow / Stack Exchange, Lobste.rs,
Lemmy, iTunes Podcasts, and PyPI / npm package registries.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlparse

from super_crawl.adapters.base import AdapterContext, strip_html
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ScrapeResult,
)


def _iso_unix(val: Any) -> str | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
        try:
            return datetime.fromtimestamp(float(val), tz=UTC).isoformat()
        except (ValueError, OSError):
            return None
    return None


# ---------------------------------------------------------------------------
# Hugging Face (Papers, Models, Datasets, Spaces)
# ---------------------------------------------------------------------------


def parse_hf_daily_papers(payload: Any, *, limit: int = 15) -> list[IntelItem]:
    """Normalize `https://huggingface.co/api/daily_papers` JSON into IntelItems."""
    if not isinstance(payload, list):
        return []
    items: list[IntelItem] = []
    for entry in payload[:limit]:
        if not isinstance(entry, dict):
            continue
        paper = entry.get("paper") if isinstance(entry.get("paper"), dict) else entry
        pid = str(paper.get("id") or "").strip()
        if not pid:
            continue
        title = str(entry.get("title") or paper.get("title") or "").strip() or None
        summary = str(
            paper.get("ai_summary") or entry.get("summary") or paper.get("summary") or ""
        ).strip()
        sub = entry.get("submittedBy") if isinstance(entry.get("submittedBy"), dict) else {}
        authors = paper.get("authors") or []
        author_names = [a.get("name") for a in authors if isinstance(a, dict) and a.get("name")][:4]
        items.append(
            IntelItem(
                platform=Platform.HUGGINGFACE,
                kind="paper",
                id=pid,
                url=f"https://huggingface.co/papers/{pid}",
                title=title,
                text=summary,
                author=AuthorInfo(
                    name=", ".join(author_names) if author_names else sub.get("fullname"),
                    handle=sub.get("name"),
                )
                if (author_names or sub.get("name"))
                else None,
                published_at=entry.get("publishedAt") or paper.get("publishedAt"),
                metrics=MetricsInfo(
                    likes=paper.get("upvotes"),
                    comments=entry.get("numComments"),
                ),
                tags=list(paper.get("ai_keywords") or [])[:6],
                strategy_used="hf_daily_papers_api",
            )
        )
    return items


def parse_hf_models(
    payload: Any, *, limit: int = 15, kind_label: str = "models"
) -> list[IntelItem]:
    """Normalize Hugging Face `/api/models`, `/api/datasets`, or `/api/spaces` list JSON."""
    if not isinstance(payload, list):
        return []
    items: list[IntelItem] = []
    for row in payload[:limit]:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id") or row.get("modelId") or "").strip()
        if not rid:
            continue
        prefix = "" if kind_label == "models" else f"{kind_label}/"
        author_h = rid.split("/", 1)[0] if "/" in rid else row.get("author")
        pipe = str(row.get("pipeline_tag") or "").strip()
        tags = [str(t) for t in (row.get("tags") or [])[:6] if isinstance(t, str)]
        desc_bits = [p for p in (pipe, ", ".join(tags[:4])) if p]
        items.append(
            IntelItem(
                platform=Platform.HUGGINGFACE,
                kind="repo",
                id=rid,
                url=f"https://huggingface.co/{prefix}{rid}",
                title=rid,
                text=" | ".join(desc_bits) or f"Hugging Face {kind_label[:-1]} {rid}",
                author=AuthorInfo(
                    handle=str(author_h) if author_h else None,
                    url=f"https://huggingface.co/{author_h}" if author_h else None,
                )
                if author_h
                else None,
                published_at=row.get("lastModified") or row.get("createdAt"),
                metrics=MetricsInfo(
                    likes=row.get("likes"),
                    views=row.get("downloads"),
                ),
                tags=tags,
                strategy_used=f"hf_{kind_label}_api",
            )
        )
    return items


async def fetch_huggingface_url(ctx: AdapterContext, url: str, *, limit: int = 15) -> ScrapeResult:
    """Fetch Hugging Face papers, models, datasets, spaces, or author repos without login."""
    parsed = urlparse(url)
    parts = [p for p in parsed.path.strip("/").split("/") if p]

    try:
        if parts and parts[0] == "papers":
            if len(parts) == 1:
                resp = await ctx.http.get(
                    "https://huggingface.co/api/daily_papers",
                    params={"limit": limit},
                    impersonate=None,
                    retries=1,
                )
                if resp.status_code == 200:
                    items = parse_hf_daily_papers(resp.json(), limit=limit)
                    if items:
                        return ScrapeResult(
                            ok=True,
                            platform=Platform.HUGGINGFACE,
                            query_or_url=url,
                            items=items,
                            strategy_used="hf_daily_papers_api",
                        )
            else:
                pid = parts[1]
                resp = await ctx.http.get(
                    f"https://huggingface.co/api/papers/{pid}", impersonate=None, retries=1
                )
                if resp.status_code == 200:
                    d = resp.json()
                    if isinstance(d, dict) and d.get("id"):
                        items = parse_hf_daily_papers([{"paper": d, **d}], limit=1)
                        if items:
                            return ScrapeResult(
                                ok=True,
                                platform=Platform.HUGGINGFACE,
                                query_or_url=url,
                                items=items,
                                strategy_used="hf_paper_api",
                            )

        if parts and parts[0] in ("datasets", "spaces") and len(parts) >= 3:
            kind_lbl = parts[0]
            repo_id = f"{parts[1]}/{parts[2]}"
            resp = await ctx.http.get(
                f"https://huggingface.co/api/{kind_lbl}/{repo_id}", impersonate=None, retries=1
            )
            if resp.status_code == 200:
                items = parse_hf_models([resp.json()], limit=1, kind_label=kind_lbl)
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.HUGGINGFACE,
                        query_or_url=url,
                        items=items,
                        strategy_used=f"hf_{kind_lbl}_api",
                    )

        if len(parts) == 2 and parts[0] not in ("models", "datasets", "spaces", "papers"):
            repo_id = f"{parts[0]}/{parts[1]}"
            resp = await ctx.http.get(
                f"https://huggingface.co/api/models/{repo_id}", impersonate=None, retries=1
            )
            if resp.status_code == 200:
                items = parse_hf_models([resp.json()], limit=1, kind_label="models")
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.HUGGINGFACE,
                        query_or_url=url,
                        items=items,
                        strategy_used="hf_models_api",
                    )

        if len(parts) == 1 and parts[0] not in ("models", "datasets", "spaces", "papers"):
            return await fetch_huggingface_profile(ctx, parts[0], limit=limit)

        resp = await ctx.http.get(
            "https://huggingface.co/api/models",
            params={"sort": "downloads", "direction": -1, "limit": limit},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_hf_models(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.HUGGINGFACE,
                    query_or_url=url,
                    items=items,
                    strategy_used="hf_models_api",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.HUGGINGFACE,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )

    return ScrapeResult(
        ok=False,
        platform=Platform.HUGGINGFACE,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tìm thấy model, dataset, space hoặc paper trên Hugging Face.",
    )


async def fetch_huggingface_profile(
    ctx: AdapterContext, handle: str, *, limit: int = 15
) -> ScrapeResult:
    """List top Hugging Face models published by an org/user without login."""
    clean = handle.lstrip("@").strip()
    try:
        resp = await ctx.http.get(
            "https://huggingface.co/api/models",
            params={"author": clean, "sort": "downloads", "direction": -1, "limit": limit},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_hf_models(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.HUGGINGFACE,
                    query_or_url=clean,
                    items=items,
                    profile=ProfileInfo(
                        platform=Platform.HUGGINGFACE,
                        handle=clean,
                        url=f"https://huggingface.co/{clean}",
                        strategy_used="hf_models_api",
                    ),
                    strategy_used="hf_models_api",
                )
    except Exception:
        pass
    return ScrapeResult(
        ok=False,
        platform=Platform.HUGGINGFACE,
        query_or_url=clean,
        error_code=ErrorCode.NO_RESULTS,
        error_message=f"Không tìm thấy model công khai nào cho '{clean}' trên Hugging Face.",
    )


async def search_huggingface(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search Hugging Face models and daily papers matching query without login."""
    items: list[IntelItem] = []
    try:
        r_mod = await ctx.http.get(
            "https://huggingface.co/api/models",
            params={"search": query, "sort": "downloads", "direction": -1, "limit": limit},
            impersonate=None,
            retries=1,
        )
        if r_mod.status_code == 200:
            items.extend(parse_hf_models(r_mod.json(), limit=limit))
    except Exception:
        pass

    if len(items) < limit:
        try:
            r_pap = await ctx.http.get(
                "https://huggingface.co/api/daily_papers",
                params={"limit": 40},
                impersonate=None,
                retries=0,
            )
            if r_pap.status_code == 200:
                terms = [t for t in query.lower().split() if len(t) > 1]
                for pap in parse_hf_daily_papers(r_pap.json(), limit=40):
                    hay = f"{pap.title or ''} {pap.text}".lower()
                    if any(t in hay for t in terms):
                        items.append(pap)
                    if len(items) >= limit:
                        break
        except Exception:
            pass

    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.HUGGINGFACE,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không có model hoặc paper Hugging Face khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.HUGGINGFACE,
        query_or_url=query,
        items=items[:limit],
        strategy_used="hf_public_api",
    )


# ---------------------------------------------------------------------------
# Dev.to
# ---------------------------------------------------------------------------


def parse_devto_articles(payload: Any, *, limit: int = 15) -> list[IntelItem]:
    """Normalize Dev.to `/api/articles` or single-article JSON into IntelItems."""
    rows = (
        [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    )
    items: list[IntelItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").strip()
        if not url:
            continue
        user = row.get("user") if isinstance(row.get("user"), dict) else {}
        handle = str(user.get("username") or "").strip() or None
        text = str(row.get("body_markdown") or row.get("description") or "").strip()
        raw_tags = row.get("tag_list") or row.get("tags") or []
        tags = (
            [t.strip() for t in raw_tags.split(",") if t.strip()]
            if isinstance(raw_tags, str)
            else [str(t) for t in raw_tags if t]
        )
        items.append(
            IntelItem(
                platform=Platform.DEVTO,
                kind="article",
                id=str(row.get("id") or "") or None,
                url=url,
                title=str(row.get("title") or "").strip() or None,
                text=text[:16000],
                author=AuthorInfo(
                    name=str(user.get("name") or "").strip() or None,
                    handle=handle,
                    url=f"https://dev.to/{handle}" if handle else None,
                    avatar_url=str(user.get("profile_image_90") or user.get("profile_image") or "")
                    or None,
                )
                if user
                else None,
                published_at=row.get("published_at") or row.get("published_timestamp"),
                metrics=MetricsInfo(
                    likes=row.get("public_reactions_count") or row.get("positive_reactions_count"),
                    comments=row.get("comments_count"),
                ),
                tags=tags[:6],
                strategy_used="devto_api",
            )
        )
    return items


async def fetch_devto_url(ctx: AdapterContext, url: str, *, limit: int = 15) -> ScrapeResult:
    """Fetch a Dev.to article (full markdown) or author feed without login."""
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    try:
        if len(parts) >= 2 and parts[0] != "t":
            resp = await ctx.http.get(
                f"https://dev.to/api/articles/{parts[0]}/{parts[1]}", impersonate=None, retries=1
            )
            if resp.status_code == 200:
                items = parse_devto_articles(resp.json(), limit=1)
                if items:
                    return ScrapeResult(
                        ok=True,
                        platform=Platform.DEVTO,
                        query_or_url=url,
                        items=items,
                        strategy_used="devto_api",
                    )
        if len(parts) == 1:
            return await fetch_devto_profile(ctx, parts[0], limit=limit)
        if len(parts) >= 2 and parts[0] == "t":
            return await search_devto(ctx, parts[1], limit=limit)
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.DEVTO,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.DEVTO,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tải được bài viết/tác giả trên Dev.to.",
    )


async def fetch_devto_profile(ctx: AdapterContext, handle: str, *, limit: int = 15) -> ScrapeResult:
    """Fetch recent Dev.to articles for a username without login."""
    clean = handle.lstrip("@").strip()
    try:
        resp = await ctx.http.get(
            "https://dev.to/api/articles",
            params={"username": clean, "per_page": limit},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_devto_articles(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.DEVTO,
                    query_or_url=clean,
                    items=items,
                    profile=ProfileInfo(
                        platform=Platform.DEVTO,
                        handle=clean,
                        url=f"https://dev.to/{clean}",
                        strategy_used="devto_api",
                    ),
                    strategy_used="devto_api",
                )
    except Exception:
        pass
    return ScrapeResult(
        ok=False,
        platform=Platform.DEVTO,
        query_or_url=clean,
        error_code=ErrorCode.NO_RESULTS,
        error_message=f"Không tìm thấy bài Dev.to của @{clean}.",
    )


async def search_devto(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search Dev.to articles by tag or keyword match without login."""
    slug_tag = re.sub(r"[^a-z0-9]", "", query.lower())
    items: list[IntelItem] = []
    try:
        if slug_tag and " " not in query.strip():
            r_tag = await ctx.http.get(
                "https://dev.to/api/articles",
                params={"tag": slug_tag, "per_page": limit},
                impersonate=None,
                retries=1,
            )
            if r_tag.status_code == 200:
                items = parse_devto_articles(r_tag.json(), limit=limit)
        if not items:
            r_top = await ctx.http.get(
                "https://dev.to/api/articles",
                params={"top": 7, "per_page": 30},
                impersonate=None,
                retries=1,
            )
            if r_top.status_code == 200:
                terms = [t for t in query.lower().split() if len(t) > 1]
                for art in parse_devto_articles(r_top.json(), limit=30):
                    hay = f"{art.title or ''} {art.text} {' '.join(art.tags)}".lower()
                    if any(t in hay for t in terms):
                        items.append(art)
                    if len(items) >= limit:
                        break
    except Exception:
        pass
    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.DEVTO,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không có bài Dev.to nào khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.DEVTO,
        query_or_url=query,
        items=items[:limit],
        strategy_used="devto_api",
    )


# ---------------------------------------------------------------------------
# Stack Overflow / Stack Exchange
# ---------------------------------------------------------------------------


def parse_stackexchange_items(payload: Any, *, limit: int = 10) -> list[IntelItem]:
    """Normalize Stack Exchange API v2.3 question objects."""
    rows = payload.get("items") if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return []
    items: list[IntelItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        q_url = str(row.get("link") or "").strip()
        if not q_url:
            continue
        owner = row.get("owner") if isinstance(row.get("owner"), dict) else {}
        body = strip_html(str(row.get("body") or ""))
        items.append(
            IntelItem(
                platform=Platform.STACKOVERFLOW,
                kind="post",
                id=str(row.get("question_id") or "") or None,
                url=q_url,
                title=str(row.get("title") or "").strip() or None,
                text=body
                or f"Answers: {row.get('answer_count', 0)} | Accepted: {bool(row.get('is_answered'))}",
                author=AuthorInfo(
                    name=str(owner.get("display_name") or "").strip() or None,
                    url=owner.get("link"),
                )
                if owner.get("display_name")
                else None,
                published_at=_iso_unix(row.get("creation_date")),
                metrics=MetricsInfo(
                    likes=row.get("score"),
                    replies=row.get("answer_count"),
                    views=row.get("view_count"),
                ),
                tags=[str(t) for t in (row.get("tags") or [])[:6]],
                strategy_used="stackexchange_v23",
            )
        )
    return items


def _se_site_for_host(host: str) -> str:
    h = host.lower().removeprefix("www.")
    if h == "stackoverflow.com":
        return "stackoverflow"
    if h.endswith(".stackexchange.com"):
        return h.removesuffix(".stackexchange.com")
    return h.split(".")[0]


async def fetch_stackoverflow_url(
    ctx: AdapterContext, url: str, *, limit: int = 10
) -> ScrapeResult:
    """Fetch a Stack Overflow/StackExchange question and top answers without login."""
    parsed = urlparse(url)
    site = _se_site_for_host(parsed.netloc)
    q_m = re.search(r"/questions/(\d+)", parsed.path)
    if not q_m:
        return await search_stackoverflow(
            ctx, parsed.path.strip("/").replace("-", " "), limit=limit
        )

    qid = q_m.group(1)
    try:
        r_q = await ctx.http.get(
            f"https://api.stackexchange.com/2.3/questions/{qid}",
            params={"site": site, "filter": "withbody"},
            impersonate=None,
            retries=1,
        )
        items = parse_stackexchange_items(r_q.json(), limit=1) if r_q.status_code == 200 else []
        r_a = await ctx.http.get(
            f"https://api.stackexchange.com/2.3/questions/{qid}/answers",
            params={
                "site": site,
                "sort": "votes",
                "order": "desc",
                "filter": "withbody",
                "pagesize": limit,
            },
            impersonate=None,
            retries=0,
        )
        if r_a.status_code == 200:
            for ans in (r_a.json().get("items") or [])[:limit]:
                if not isinstance(ans, dict):
                    continue
                owner = ans.get("owner") if isinstance(ans.get("owner"), dict) else {}
                items.append(
                    IntelItem(
                        platform=Platform.STACKOVERFLOW,
                        kind="comment",
                        id=str(ans.get("answer_id") or "") or None,
                        url=f"{url}#answer-{ans.get('answer_id', '')}",
                        title="Accepted Answer" if ans.get("is_accepted") else "Answer",
                        text=strip_html(str(ans.get("body") or ""))[:8000],
                        author=AuthorInfo(name=owner.get("display_name"))
                        if owner.get("display_name")
                        else None,
                        published_at=_iso_unix(ans.get("creation_date")),
                        metrics=MetricsInfo(likes=ans.get("score")),
                        strategy_used="stackexchange_v23",
                    )
                )
        if items:
            return ScrapeResult(
                ok=True,
                platform=Platform.STACKOVERFLOW,
                query_or_url=url,
                items=items,
                strategy_used="stackexchange_v23",
            )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.STACKOVERFLOW,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.STACKOVERFLOW,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tìm thấy câu hỏi Stack Overflow này.",
    )


async def search_stackoverflow(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search Stack Overflow questions by votes via Stack Exchange API v2.3."""
    try:
        resp = await ctx.http.get(
            "https://api.stackexchange.com/2.3/search/advanced",
            params={"q": query, "site": "stackoverflow", "pagesize": limit, "sort": "relevance"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_stackexchange_items(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.STACKOVERFLOW,
                    query_or_url=query,
                    items=items,
                    strategy_used="stackexchange_v23",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.STACKOVERFLOW,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.STACKOVERFLOW,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không có câu hỏi Stack Overflow nào khớp truy vấn.",
    )


# ---------------------------------------------------------------------------
# Lobste.rs
# ---------------------------------------------------------------------------


def parse_lobsters_stories(payload: Any, *, limit: int = 20) -> list[IntelItem]:
    """Normalize Lobste.rs `/hottest.json`, `/newest.json`, or `/s/{id}.json`."""
    rows = (
        [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    )
    items: list[IntelItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        target = str(row.get("url") or row.get("short_id_url") or "").strip()
        if not target:
            continue
        author_h = str(row.get("submitter_user") or "").strip() or None
        desc = strip_html(str(row.get("description") or ""))
        items.append(
            IntelItem(
                platform=Platform.LOBSTERS,
                kind="post",
                id=str(row.get("short_id") or "") or None,
                url=target,
                title=str(row.get("title") or "").strip() or None,
                text=desc or f"Lobsters thread: {row.get('short_id_url', target)}",
                author=AuthorInfo(
                    handle=author_h,
                    url=f"https://lobste.rs/u/{author_h}" if author_h else None,
                )
                if author_h
                else None,
                published_at=row.get("created_at"),
                metrics=MetricsInfo(
                    likes=row.get("score"),
                    comments=row.get("comment_count"),
                ),
                tags=[str(t) for t in (row.get("tags") or [])[:6]],
                strategy_used="lobsters_json",
            )
        )
    return items


async def fetch_lobsters_url(ctx: AdapterContext, url: str, *, limit: int = 20) -> ScrapeResult:
    """Fetch Lobste.rs hottest, newest, tagged feed, or single story JSON without login."""
    clean = url.split("?")[0].rstrip("/")
    json_url = clean if clean.endswith(".json") else f"{clean}.json"
    if urlparse(clean).path.strip("/") == "":
        json_url = "https://lobste.rs/hottest.json"
    try:
        resp = await ctx.http.get(json_url, impersonate=None, retries=1)
        if resp.status_code == 200:
            data = resp.json()
            items = parse_lobsters_stories(data, limit=limit)
            if isinstance(data, dict) and isinstance(data.get("comments"), list):
                for c in data["comments"][: max(1, limit - len(items))]:
                    if isinstance(c, dict) and c.get("comment"):
                        cu = str(c.get("commenting_user") or "") or None
                        items.append(
                            IntelItem(
                                platform=Platform.LOBSTERS,
                                kind="comment",
                                id=str(c.get("short_id") or "") or None,
                                url=str(c.get("url") or url),
                                text=strip_html(str(c.get("comment") or "")),
                                author=AuthorInfo(handle=cu) if cu else None,
                                published_at=c.get("created_at"),
                                metrics=MetricsInfo(likes=c.get("score")),
                                strategy_used="lobsters_json",
                            )
                        )
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.LOBSTERS,
                    query_or_url=url,
                    items=items[:limit],
                    strategy_used="lobsters_json",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.LOBSTERS,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.LOBSTERS,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tải được bài hoặc feed từ Lobste.rs.",
    )


async def search_lobsters(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search Lobste.rs hottest & newest stories matching query without login."""
    terms = [t for t in query.lower().split() if len(t) > 1]
    matched: list[IntelItem] = []
    seen: set[str] = set()
    for endpoint in ("https://lobste.rs/hottest.json", "https://lobste.rs/newest.json"):
        try:
            resp = await ctx.http.get(endpoint, impersonate=None, retries=0)
            if resp.status_code != 200:
                continue
            for it in parse_lobsters_stories(resp.json(), limit=40):
                hay = f"{it.title or ''} {it.text} {' '.join(it.tags)}".lower()
                if any(t in hay for t in terms) and (it.id or it.url) not in seen:
                    seen.add(it.id or it.url)
                    matched.append(it)
                if len(matched) >= limit:
                    break
        except Exception:
            continue
        if len(matched) >= limit:
            break
    if not matched:
        return ScrapeResult(
            ok=False,
            platform=Platform.LOBSTERS,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không có bài Lobste.rs nào khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.LOBSTERS,
        query_or_url=query,
        items=matched[:limit],
        strategy_used="lobsters_json",
    )


# ---------------------------------------------------------------------------
# Lemmy
# ---------------------------------------------------------------------------


def parse_lemmy_posts(payload: Any, *, limit: int = 15) -> list[IntelItem]:
    """Normalize Lemmy `/api/v3/search` or `/api/v3/post/list` JSON."""
    rows: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("posts"), list):
            rows = payload["posts"]
        elif isinstance(payload.get("post_view"), dict):
            rows = [payload["post_view"]]
    items: list[IntelItem] = []
    for entry in rows[:limit]:
        if not isinstance(entry, dict):
            continue
        post = entry.get("post") if isinstance(entry.get("post"), dict) else entry
        counts = entry.get("counts") if isinstance(entry.get("counts"), dict) else {}
        creator = entry.get("creator") if isinstance(entry.get("creator"), dict) else {}
        comm = entry.get("community") if isinstance(entry.get("community"), dict) else {}
        url = str(post.get("ap_id") or post.get("url") or "").strip()
        if not url:
            continue
        items.append(
            IntelItem(
                platform=Platform.LEMMY,
                kind="post",
                id=str(post.get("id") or "") or None,
                url=url,
                title=str(post.get("name") or "").strip() or None,
                text=str(post.get("body") or post.get("url") or "").strip()[:8000],
                author=AuthorInfo(
                    name=creator.get("display_name") or creator.get("name"),
                    handle=creator.get("name"),
                    url=creator.get("actor_id"),
                )
                if creator.get("name")
                else None,
                published_at=post.get("published"),
                metrics=MetricsInfo(
                    likes=counts.get("score"),
                    comments=counts.get("comments"),
                ),
                tags=[str(comm["name"])] if comm.get("name") else [],
                strategy_used="lemmy_v3_api",
            )
        )
    return items


async def fetch_lemmy_url(ctx: AdapterContext, url: str, *, limit: int = 15) -> ScrapeResult:
    """Fetch a Lemmy post or community feed on any federated instance without login."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    post_m = re.search(r"/post/(\d+)", parsed.path)
    comm_m = re.search(r"/c/([^/?#]+)", parsed.path)
    try:
        if post_m:
            resp = await ctx.http.get(
                f"{origin}/api/v3/post", params={"id": post_m.group(1)}, impersonate=None, retries=1
            )
        elif comm_m:
            resp = await ctx.http.get(
                f"{origin}/api/v3/post/list",
                params={"community_name": comm_m.group(1), "limit": limit, "sort": "Hot"},
                impersonate=None,
                retries=1,
            )
        else:
            resp = await ctx.http.get(
                f"{origin}/api/v3/post/list",
                params={"limit": limit, "sort": "Hot"},
                impersonate=None,
                retries=1,
            )
        if resp.status_code == 200:
            items = parse_lemmy_posts(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.LEMMY,
                    query_or_url=url,
                    items=items,
                    strategy_used="lemmy_v3_api",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.LEMMY,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.LEMMY,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không lấy được bài hoặc community từ instance Lemmy này.",
    )


async def search_lemmy(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public Lemmy posts across federated communities via lemmy.world API v3."""
    try:
        resp = await ctx.http.get(
            "https://lemmy.world/api/v3/search",
            params={"q": query, "type_": "Posts", "limit": limit, "sort": "TopAll"},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_lemmy_posts(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.LEMMY,
                    query_or_url=query,
                    items=items,
                    strategy_used="lemmy_v3_api",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.LEMMY,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.LEMMY,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không có bài Lemmy nào khớp truy vấn.",
    )


# ---------------------------------------------------------------------------
# Podcasts (Apple / iTunes open directory)
# ---------------------------------------------------------------------------


def parse_itunes_podcasts(payload: Any, *, limit: int = 8) -> list[IntelItem]:
    """Normalize iTunes Podcast Search API JSON into IntelItems preserving RSS `feed_url`."""
    rows = payload.get("results") if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return []
    items: list[IntelItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        show_url = str(row.get("collectionViewUrl") or row.get("feedUrl") or "").strip()
        if not show_url:
            continue
        feed_url = str(row.get("feedUrl") or "").strip() or None
        genre = str(row.get("primaryGenreName") or "")
        ep_count = row.get("trackCount")
        items.append(
            IntelItem(
                platform=Platform.PODCAST,
                kind="feed_entry",
                id=str(row.get("collectionId") or "") or None,
                url=show_url,
                title=str(row.get("collectionName") or "").strip() or None,
                text=" | ".join(
                    p
                    for p in (
                        f"Artist: {row.get('artistName')}" if row.get("artistName") else None,
                        f"Genre: {genre}" if genre else None,
                        f"Episodes: {ep_count}" if ep_count is not None else None,
                        f"RSS: {feed_url}" if feed_url else None,
                    )
                    if p
                ),
                author=AuthorInfo(name=row.get("artistName")) if row.get("artistName") else None,
                published_at=row.get("releaseDate"),
                tags=[str(g) for g in (row.get("genres") or [])[:4] if isinstance(g, str)],
                strategy_used="itunes_podcast_api",
                extra={"feed_url": feed_url} if feed_url else {},
            )
        )
    return items


async def search_podcasts(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search public podcasts (returning RSS feed URLs) via Apple iTunes open API."""
    try:
        resp = await ctx.http.get(
            "https://itunes.apple.com/search",
            params={"media": "podcast", "term": query, "limit": limit},
            impersonate=None,
            retries=1,
        )
        if resp.status_code == 200:
            items = parse_itunes_podcasts(resp.json(), limit=limit)
            if items:
                return ScrapeResult(
                    ok=True,
                    platform=Platform.PODCAST,
                    query_or_url=query,
                    items=items,
                    strategy_used="itunes_podcast_api",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.PODCAST,
            query_or_url=query,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.PODCAST,
        query_or_url=query,
        error_code=ErrorCode.NO_RESULTS,
        error_message="Không tìm thấy podcast nào khớp truy vấn.",
    )


# ---------------------------------------------------------------------------
# Package Registries (PyPI + npm)
# ---------------------------------------------------------------------------


def normalize_pypi_package(payload: dict[str, Any]) -> IntelItem | None:
    """Normalize `https://pypi.org/pypi/{pkg}/json` into an IntelItem."""
    info = payload.get("info")
    if not isinstance(info, dict) or not info.get("name"):
        return None
    name = str(info["name"])
    ver = str(info.get("version") or "")
    summary = str(info.get("summary") or "").strip()
    desc = str(info.get("description") or "").strip()
    body = (
        f"PyPI {name}=={ver} — {summary}\n\n{desc}".strip()
        if summary
        else desc or f"PyPI {name}=={ver}"
    )
    return IntelItem(
        platform=Platform.PACKAGE,
        kind="repo",
        id=f"pypi:{name}",
        url=str(info.get("package_url") or f"https://pypi.org/project/{name}/"),
        title=f"{name} ({ver})" if ver else name,
        text=body[:8000],
        author=AuthorInfo(name=str(info.get("author") or "").strip() or None)
        if info.get("author")
        else None,
        tags=[k.strip() for k in str(info.get("keywords") or "").split(",") if k.strip()][:6],
        strategy_used="pypi_json_api",
    )


def normalize_npm_package(payload: dict[str, Any]) -> IntelItem | None:
    """Normalize `https://registry.npmjs.org/{pkg}` metadata into an IntelItem."""
    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    raw_dist = payload.get("dist-tags")
    dist_tags: dict[str, Any] = raw_dist if isinstance(raw_dist, dict) else {}
    latest = str(dist_tags.get("latest") or "")
    raw_times = payload.get("time")
    times: dict[str, Any] = raw_times if isinstance(raw_times, dict) else {}
    desc = str(payload.get("description") or "").strip()
    readme = str(payload.get("readme") or "").strip()
    body = f"npm {name}@{latest} — {desc}\n\n{readme}".strip()
    return IntelItem(
        platform=Platform.PACKAGE,
        kind="repo",
        id=f"npm:{name}",
        url=f"https://www.npmjs.com/package/{name}",
        title=f"{name}@{latest}" if latest else name,
        text=body[:8000],
        published_at=times.get(latest) or times.get("modified"),
        tags=[str(k) for k in (payload.get("keywords") or [])[:6] if isinstance(k, str)],
        strategy_used="npm_registry_api",
    )


async def fetch_package_url(ctx: AdapterContext, url: str) -> ScrapeResult:
    """Fetch PyPI or npm package metadata without login."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.strip("/")
    try:
        if "pypi.org" in host:
            m = re.match(r"^project/([^/]+)", path)
            pkg = m.group(1) if m else path.split("/")[0]
            resp = await ctx.http.get(
                f"https://pypi.org/pypi/{pkg}/json", impersonate=None, retries=1
            )
            if resp.status_code == 200 and (it := normalize_pypi_package(resp.json())):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.PACKAGE,
                    query_or_url=url,
                    items=[it],
                    strategy_used="pypi_json_api",
                )
        elif "npmjs.com" in host or "registry.npmjs.org" in host:
            pkg = unquote(path.removeprefix("package/")).strip("/")
            resp = await ctx.http.get(
                f"https://registry.npmjs.org/{pkg}", impersonate=None, retries=1
            )
            if resp.status_code == 200 and (it := normalize_npm_package(resp.json())):
                return ScrapeResult(
                    ok=True,
                    platform=Platform.PACKAGE,
                    query_or_url=url,
                    items=[it],
                    strategy_used="npm_registry_api",
                )
    except Exception as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.PACKAGE,
            query_or_url=url,
            error_code=ErrorCode.NETWORK_ERROR,
            error_message=str(exc),
        )
    return ScrapeResult(
        ok=False,
        platform=Platform.PACKAGE,
        query_or_url=url,
        error_code=ErrorCode.NOT_FOUND,
        error_message="Không tìm thấy package trên PyPI/npm.",
    )


async def search_packages(ctx: AdapterContext, query: str, limit: int = 8) -> ScrapeResult:
    """Search npm packages and exact-match PyPI package without login."""
    items: list[IntelItem] = []
    slug = re.sub(r"[^a-zA-Z0-9._-]", "-", query.strip()).strip("-")
    if slug and " " not in query.strip():
        try:
            r_py = await ctx.http.get(
                f"https://pypi.org/pypi/{slug}/json", impersonate=None, retries=0
            )
            if r_py.status_code == 200 and (it := normalize_pypi_package(r_py.json())):
                items.append(it)
        except Exception:
            pass

    try:
        r_npm = await ctx.http.get(
            "https://registry.npmjs.org/-/v1/search",
            params={"text": query, "size": limit},
            impersonate=None,
            retries=1,
        )
        if r_npm.status_code == 200:
            for obj in r_npm.json().get("objects") or []:
                pkg = obj.get("package") if isinstance(obj, dict) else None
                if not isinstance(pkg, dict) or not pkg.get("name"):
                    continue
                links = pkg.get("links") if isinstance(pkg.get("links"), dict) else {}
                pub = pkg.get("publisher") if isinstance(pkg.get("publisher"), dict) else {}
                items.append(
                    IntelItem(
                        platform=Platform.PACKAGE,
                        kind="repo",
                        id=f"npm:{pkg['name']}",
                        url=str(links.get("npm") or f"https://www.npmjs.com/package/{pkg['name']}"),
                        title=f"{pkg['name']}@{pkg.get('version', '')}".rstrip("@"),
                        text=str(pkg.get("description") or "").strip(),
                        author=AuthorInfo(handle=pub.get("username"))
                        if pub.get("username")
                        else None,
                        published_at=pkg.get("date"),
                        tags=[str(k) for k in (pkg.get("keywords") or [])[:5]],
                        strategy_used="npm_search_api",
                    )
                )
                if len(items) >= limit:
                    break
    except Exception:
        pass

    if not items:
        return ScrapeResult(
            ok=False,
            platform=Platform.PACKAGE,
            query_or_url=query,
            error_code=ErrorCode.NO_RESULTS,
            error_message="Không tìm thấy package PyPI/npm khớp truy vấn.",
        )
    return ScrapeResult(
        ok=True,
        platform=Platform.PACKAGE,
        query_or_url=query,
        items=items[:limit],
        strategy_used="package_registry_api",
    )
