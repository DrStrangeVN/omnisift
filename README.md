# omnisift

**Zero-login-first multi-platform social & web intelligence engine** built as one unified repository for **Antigravity**, **Codex**, **Muse (local & online)**, **Claude Code**, **Cursor**, and standalone Python/CLI workflows.

Synthesizes the strongest ideas from `x-tweet-fetcher`, `Scrapling`, `r.jina.ai`, `Crawl4AI`, `Firecrawl`, `Agent-Reach`, `facebook-scraper`, `RSSHub`, `SearXNG`, and `Maigret`:
- **Cascade fallback without login**: FxTwitter -> VxTwitter -> X Syndication -> Nitter/XCancel RSS -> Jina Reader (`r.jina.ai`) -> DuckDuckGo/SearXNG.
- **Chrome TLS impersonation + Jina Reader fallback**: `curl_cffi` + `trafilatura` Markdown extraction with automatic `r.jina.ai` fallback on Cloudflare/SPA pages.
- **Site Mapper, BFS Crawler & Structured Extractor**: `omnisift map` (`robots.txt` + `sitemap.xml`), `omnisift crawl` (async same-domain BFS), and `omnisift extract` (meta, JSON-LD, links, tables, custom CSS selectors).
- **Deep Research Orchestrator**: `omnisift research` fans out across news, HackerNews, GitHub, Wikipedia, arXiv, and social feeds, then concurrently full-fetches top results into one briefing.
- **SQLite TTL Cache + FTS5 Archive**: `~/.omnisift/cache.db` indexes every scraped item for offline full-text search (`omnisift archive-search`).
- **4 interfaces out of the box**: CLI (`omnisift`), 12-tool MCP Server (`omnisift-mcp` via `stdio` / `streamable-http` / `sse`), Python SDK (`OmniClient`), and `SKILL.md`.

## Supported Sources (Zero-Login First)

| Source / Capability | What works without login | Fallback / Notes |
|---|---|---|
| **X (Twitter)** | Single posts (`FxTwitter` / `VxTwitter`), profiles (`Syndication` / `Nitter` / `Jina`), search (`Nitter` / `DuckDuckGo`) | Optional `OMNISIFT_X_AUTH_TOKEN` / `OMNISIFT_NITTER_MIRRORS` / `OMNISIFT_RSSHUB_URL` |
| **Facebook** | Public page metadata & `mbasic` parser + indexed search (`site:facebook.com`) | Explicit `AUTH_WALL` detection; optional `OMNISIFT_FB_COOKIE` / `OMNISIFT_RSSHUB_URL` |
| **Reddit** | Subreddits, threads + comments, user feeds, global search via public `.json` | DuckDuckGo `site:reddit.com` fallback |
| **Bluesky** | Profiles, feeds, post threads via official `public.api.bsky.app` XRPC | DuckDuckGo `site:bsky.app` fallback for search |
| **Telegram** | Public channels (`t.me/s/{channel}`) with views, timestamps, media | Private channels return `AUTH_WALL` |
| **YouTube** | Metadata (`oEmbed`), transcripts (`youtube-transcript-api`), channel RSS feeds | Auto-falls back across available subtitle languages |
| **GitHub / Wikipedia / arXiv / Mastodon** | Repo + README, issues/PRs + comments, user profiles, open knowledge search | Optional `GITHUB_TOKEN` for higher GitHub API limits |
| **News & Tech Search** | Google News RSS, HackerNews Algolia API, GitHub API, SearXNG, DuckDuckGo | Works 100% without API keys |
| **Web / Crawl / Extract** | `curl_cffi` + `trafilatura` + `r.jina.ai` fallback, `sitemap.xml` mapper, BFS crawler, JSON-LD/CSS/table extractor | Export as `json`, `markdown`, `jsonl`, or `csv` |
| **OSINT** | Concurrent username check across 14+ public platforms | Filters out WAF/challenge false positives |

## Quick Install

```bash
# Install globally on your machine via uv
uv tool install --editable git+https://github.com/DrStrangeVN/omnisift
# Or from a local clone:
uv tool install --editable /path/to/omnisift

omnisift doctor
```

## Use Across Multiple AI Agents

### Muse Online / Any Cloud Sandbox (Zero-Install via `uvx`)
```bash
# CLI directly from GitHub
uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift search "AI agents" --sources all --format markdown

# MCP stdio directly from GitHub
uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift-mcp
```

### Antigravity / Claude Code / Cursor (`mcp_config.json`)
```json
{
  "mcpServers": {
    "omnisift": {
      "command": "omnisift-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

### Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.omnisift]
command = "omnisift-mcp"
args = ["--transport", "stdio"]
```

### Remote Cloud / Docker (`Streamable HTTP` MCP)
```bash
docker build -t omnisift-mcp .
docker run -p 8000:8000 omnisift-mcp
# Endpoint: http://localhost:8000/mcp
```

## CLI Quick Reference

```bash
omnisift fetch "https://x.com/jack/status/20" --format markdown
omnisift batch "https://github.com/astral-sh/uv" "https://en.wikipedia.org/wiki/Model_Context_Protocol" --format jsonl
omnisift search "AI agents" --sources news,hn,github,wikipedia,arxiv --limit 5 --format markdown
omnisift research "Model Context Protocol" --fetch-top 3 --format markdown --out briefing.md
omnisift map "https://example.com" --limit 50
omnisift crawl "https://example.com" --max-pages 10 --depth 2
omnisift extract "https://example.com" --css "headings=h1,h2" --format json
omnisift osint "torvalds" --format markdown
omnisift archive-search "Model Context" --format markdown
omnisift mcp-config --client all
```

## Environment Variables (All Optional)

- `OMNISIFT_SEARXNG_URL` — Self-hosted SearXNG base URL
- `OMNISIFT_RSSHUB_URL` — Self-hosted RSSHub base URL
- `OMNISIFT_NITTER_MIRRORS` — Comma-separated Nitter/XCancel mirrors
- `OMNISIFT_PROXY` — HTTP/SOCKS5 proxy URL
- `OMNISIFT_CACHE_TTL` — Cache TTL in seconds (default `900`)
- `GITHUB_TOKEN` — Optional GitHub token for higher REST rate limits
- `OMNISIFT_FB_COOKIE` / `OMNISIFT_X_AUTH_TOKEN` — Optional fallback cookies only if needed
