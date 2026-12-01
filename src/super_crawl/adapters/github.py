"""Zero-login GitHub repository, issue/PR, and user profile adapter."""

from __future__ import annotations

import os
import re

from super_crawl.adapters.base import AdapterContext
from super_crawl.models import (
    AuthorInfo,
    ErrorCode,
    IntelItem,
    MetricsInfo,
    Platform,
    ProfileInfo,
    ScrapeResult,
)

GH_ISSUE_RE = re.compile(
    r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/"
    r"(?P<kind>issues|pull)/(?P<num>\d+)"
)
GH_REPO_RE = re.compile(
    r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)(?:[/?#]|$)"
)
GH_USER_RE = re.compile(r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)(?:[/?#]|$)")


def _gh_headers(raw: bool = False) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
        "User-Agent": "super-crawl/0.7",
    }
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token.strip()}"
    return headers


def parse_github_repo_payload(
    repo: dict,
    readme_text: str | None = None,
) -> IntelItem:
    """Convert GitHub repo JSON (+ optional README) into normalized IntelItem."""
    full_name = str(repo.get("full_name") or "")
    desc = str(repo.get("description") or "")
    topics = list(repo.get("topics") or [])
    body_parts = [desc] if desc else []
    meta_line = (
        f"Language: {repo.get('language') or 'N/A'} | "
        f"Stars: {repo.get('stargazers_count', 0)} | "
        f"Forks: {repo.get('forks_count', 0)} | "
        f"Open Issues: {repo.get('open_issues_count', 0)}"
    )
    body_parts.append(meta_line)
    if readme_text:
        body_parts.append(f"## README\n{readme_text[:8000]}")

    owner = repo.get("owner") or {}
    return IntelItem(
        platform=Platform.GITHUB,
        kind="repo",
        id=str(repo.get("id") or "") or None,
        url=str(repo.get("html_url") or f"https://github.com/{full_name}"),
        title=full_name,
        text="\n\n".join(body_parts),
        author=AuthorInfo(
            handle=owner.get("login"),
            url=owner.get("html_url"),
            avatar_url=owner.get("avatar_url"),
        ),
        published_at=repo.get("pushed_at") or repo.get("updated_at"),
        metrics=MetricsInfo(
            likes=repo.get("stargazers_count"),
            reposts=repo.get("forks_count"),
            replies=repo.get("open_issues_count"),
        ),
        tags=[str(t) for t in topics[:10]],
        strategy_used="github_rest_api",
    )


def parse_github_issue_payload(issue: dict, comments: list[dict] | None = None) -> IntelItem:
    """Convert GitHub issue/PR JSON (+ comments) into normalized IntelItem."""
    user = issue.get("user") or {}
    parts = [str(issue.get("body") or "")]
    for c in (comments or [])[:8]:
        c_user = (c.get("user") or {}).get("login") or "user"
        c_body = str(c.get("body") or "").strip()
        if c_body:
            parts.append(f"[@{c_user}]: {c_body[:1000]}")

    return IntelItem(
        platform=Platform.GITHUB,
        kind="issue",
        id=str(issue.get("number") or "") or None,
        url=str(issue.get("html_url") or ""),
        title=issue.get("title"),
        text="\n\n".join(p for p in parts if p)[:12000],
        author=AuthorInfo(handle=user.get("login"), url=user.get("html_url")),
        published_at=issue.get("created_at"),
        metrics=MetricsInfo(replies=issue.get("comments")),
        tags=[str(lb.get("name")) for lb in (issue.get("labels") or []) if lb.get("name")],
        strategy_used="github_rest_api",
    )


async def fetch_github_url(ctx: AdapterContext, url: str, limit: int = 10) -> ScrapeResult:
    """Fetch GitHub repo (+ README), issue/PR, or user profile without login."""
    if m := GH_ISSUE_RE.search(url):
        owner, repo, num = m.group("owner"), m.group("repo"), m.group("num")
        try:
            resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/issues/{num}",
                headers=_gh_headers(),
                impersonate=None,
            )
            if resp.status_code != 200:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.GITHUB,
                    query_or_url=url,
                    error_code=ErrorCode.NOT_FOUND
                    if resp.status_code == 404
                    else ErrorCode.RATE_LIMITED,
                    error_message=f"GitHub API trả mã {resp.status_code}.",
                )
            comments: list[dict] = []
            c_resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/issues/{num}/comments",
                params={"per_page": min(limit, 20)},
                headers=_gh_headers(),
                impersonate=None,
                retries=0,
            )
            if c_resp.status_code == 200 and isinstance(c_resp.json(), list):
                comments = c_resp.json()
            return ScrapeResult(
                ok=True,
                platform=Platform.GITHUB,
                query_or_url=url,
                items=[parse_github_issue_payload(resp.json(), comments)],
                strategy_used="github_rest_api",
            )
        except Exception as exc:
            return ScrapeResult(
                ok=False,
                platform=Platform.GITHUB,
                query_or_url=url,
                error_code=ErrorCode.NETWORK_ERROR,
                error_message=str(exc),
            )

    if m := GH_REPO_RE.search(url):
        owner, repo = m.group("owner"), m.group("repo").removesuffix(".git")
        try:
            resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}",
                headers=_gh_headers(),
                impersonate=None,
            )
            if resp.status_code != 200:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.GITHUB,
                    query_or_url=url,
                    error_code=ErrorCode.NOT_FOUND
                    if resp.status_code == 404
                    else ErrorCode.RATE_LIMITED,
                    error_message=f"GitHub API trả mã {resp.status_code}.",
                )
            readme_text: str | None = None
            r_resp = await ctx.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/readme",
                headers=_gh_headers(raw=True),
                impersonate=None,
                retries=0,
            )
            if r_resp.status_code == 200:
                readme_text = r_resp.text
            return ScrapeResult(
                ok=True,
                platform=Platform.GITHUB,
                query_or_url=url,
                items=[parse_github_repo_payload(resp.json(), readme_text)],
                strategy_used="github_rest_api",
            )
        except Exception as exc:
            return ScrapeResult(
                ok=False,
                platform=Platform.GITHUB,
                query_or_url=url,
                error_code=ErrorCode.NETWORK_ERROR,
                error_message=str(exc),
            )

    if m := GH_USER_RE.search(url):
        owner = m.group("owner")
        try:
            u_resp = await ctx.http.get(
                f"https://api.github.com/users/{owner}",
                headers=_gh_headers(),
                impersonate=None,
            )
            if u_resp.status_code != 200:
                return ScrapeResult(
                    ok=False,
                    platform=Platform.GITHUB,
                    query_or_url=url,
                    error_code=ErrorCode.NOT_FOUND,
                    error_message=f"Không tìm thấy GitHub user {owner}.",
                )
            u = u_resp.json()
            profile = ProfileInfo(
                platform=Platform.GITHUB,
                handle=str(u.get("login") or owner),
                display_name=u.get("name"),
                url=str(u.get("html_url") or url),
                bio=u.get("bio"),
                followers=u.get("followers"),
                following=u.get("following"),
                posts_count=u.get("public_repos"),
                avatar_url=u.get("avatar_url"),
                strategy_used="github_rest_api",
            )
            repos_resp = await ctx.http.get(
                f"https://api.github.com/users/{owner}/repos",
                params={"sort": "updated", "per_page": min(limit, 20)},
                headers=_gh_headers(),
                impersonate=None,
                retries=0,
            )
            items = (
                [parse_github_repo_payload(r) for r in repos_resp.json()[:limit]]
                if repos_resp.status_code == 200 and isinstance(repos_resp.json(), list)
                else []
            )
            return ScrapeResult(
                ok=True,
                platform=Platform.GITHUB,
                query_or_url=url,
                profile=profile,
                items=items,
                strategy_used="github_rest_api",
            )
        except Exception as exc:
            return ScrapeResult(
                ok=False,
                platform=Platform.GITHUB,
                query_or_url=url,
                error_code=ErrorCode.NETWORK_ERROR,
                error_message=str(exc),
            )

    return ScrapeResult(
        ok=False,
        platform=Platform.GITHUB,
        query_or_url=url,
        error_code=ErrorCode.UNSUPPORTED,
        error_message="URL GitHub không hợp lệ.",
    )
