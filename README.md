# super-crawl

**Zero-login-first multi-platform social & web intelligence engine (`v0.7.0`, 26 platforms / 27 search sources / 22-platform OSINT)** built cleanly alongside `super-video` and `super-rea` for **Antigravity**, **Codex**, **Muse (local & online)**, **Claude Code**, **Cursor**, and standalone Python/CLI workflows.

Synthesizes proven zero-login extraction patterns from `FxEmbed`, `twitter-cli`, `twscrape`, `yt-dlp`, `OpenCLI`, `TikTokApi`, `r.jina.ai`, Internet Archive `Wayback Machine`, `trafilatura`, `feedparser`, `ddgs`, and public creator/tech APIs:
- **Social & Creator Channels**: X, TikTok, Threads (`threads.com` SSR JSON), Instagram (`/embed/captioned/` + `yt-dlp`), Substack (`/api/v1/archive` & `/api/v1/posts`), Medium (RSS + Jina + Wayback), LinkedIn (JSON-LD + guest jobs), Bilibili (`/popular` + `yt-dlp`), Bluesky, Telegram, Reddit, Facebook, YouTube, Mastodon.
- **Tech, AI, Dev & Knowledge Channels**: Hugging Face (`/api/daily_papers`, `/api/models`, datasets, spaces), Dev.to (`/api/articles` + full markdown), Stack Overflow / Stack Exchange v2.3, Lobste.rs, Lemmy v3, Podcasts (iTunes/Apple directory + RSS links), PyPI & npm registries, GitHub, Wikipedia, arXiv.
- **Resilient Web, `llms.txt` Mapping & 22-Platform OSINT**: `curl_cffi` + `trafilatura` -> `r.jina.ai` Markdown reader -> **Wayback Machine** 3rd-tier fallback; `map_site` parses `/llms.txt` & `/llms-full.txt` alongside `robots.txt` & `sitemap.xml`; `osint` checks 22 platforms concurrently.
- **4 interfaces out of the box**: CLI (`super-crawl`), 16-tool MCP Server (`super-crawl-mcp` via `stdio` / `streamable-http` / `sse`), Python SDK (`from super_crawl import SuperCrawlClient` / `OmniClient`), and `/super-crawl` Skill.

## Quick Install (macOS / Shared Agents)

```bash
git clone https://github.com/DrStrangeVN/super-crawl.git
cd super-crawl
./scripts/install.sh
```

`install.sh` symlinks `skills/super-crawl` into `~/.agents/skills/super-crawl`, `~/.gemini/config/skills/super-crawl`, `~/.claude/skills/super-crawl`, and `~/.codex/skills/super-crawl` (unlinking stale `omnisift` skill symlinks), installs the editable `super-crawl[captcha-local,tiktok-api]` binaries (`super-crawl`, `super-crawl-mcp`, plus legacy aliases `omnisift`, `omnisift-mcp`), and installs helper commands in `~/.local/bin/`:
- `super-crawl-doctor`
- `super-crawl-update`

## CLI Quick Reference

```bash
# Single posts & shortlinks (zero login)
super-crawl fetch "https://x.com/nhutqui2309/status/2122510785717162216" --format markdown
super-crawl fetch "https://www.tiktok.com/@tiktok/video/7710348513128828191" --format json
super-crawl fetch "https://www.threads.com/@zuck/post/CuW6-7Ky_fR" --format markdown

# Zero-login profiles
super-crawl profile x simonw --limit 10 --max-pages 2 --format markdown
super-crawl profile tiktok davidteathercodes --limit 10 --format json

# TikTok comments + threaded replies (opaque os1_ cursor)
super-crawl comments "https://www.tiktok.com/@cuong404.mmo/video/7658276451254324500" --limit 100 --include-replies --max-pages 10 --format json

# Multi-source search (27 sources)
super-crawl search "AI tools" --sources tiktok --limit 5 --max-pages 2 --format json
super-crawl search "AI agents" --sources news,hn,github,huggingface,devto,stackoverflow,lobsters,packages --since 7d --format markdown
super-crawl research "Model Context Protocol" --fetch-top 3 --format markdown --out briefing.md

# Site map (/llms.txt + sitemap.xml), BFS crawl, extract, 22-platform OSINT, FTS5 archive, health
super-crawl map "https://modelcontextprotocol.io" --limit 50
super-crawl crawl "https://example.com" --max-pages 10 --depth 2
super-crawl extract "https://example.com" --css "headings=h1,h2" --format json
super-crawl osint "torvalds" --format markdown
super-crawl archive-search "Model Context" --format markdown
super-crawl health
super-crawl-doctor
```

## Muse Local, Codex & Antigravity Config

Run `super-crawl mcp-config --client all` to print copy-paste configs. Local MCP stdio uses:
- Server name: `super-crawl`
- Command: `/Users/steven/.local/bin/super-crawl-mcp --transport stdio`
- MCP tools (16): `super_crawl_fetch`, `super_crawl_fetch_batch`, `super_crawl_comments`, `super_crawl_profile`, `super_crawl_search`, `super_crawl_research`, `super_crawl_watchlist_manage`, `super_crawl_watchlist_run`, `super_crawl_map`, `super_crawl_crawl`, `super_crawl_extract`, `super_crawl_feed`, `super_crawl_osint`, `super_crawl_archive_search`, `super_crawl_health`, `super_crawl_status`.

Zero-install cloud execution (Muse Online):
```bash
uvx --from git+https://github.com/DrStrangeVN/super-crawl super-crawl search "macOS tips" --sources tiktok --backend web --limit 5 --format markdown
```

## Environment Variables (`SUPER_CRAWL_*`; legacy `OMNISIFT_*` supported)

- `SUPER_CRAWL_HOME` — State directory (default `~/.super-crawl`, falls back to `~/.omnisift` if present)
- `SUPER_CRAWL_SEARXNG_URL` / `SUPER_CRAWL_RSSHUB_URL` / `SUPER_CRAWL_NITTER_MIRRORS`
- `SUPER_CRAWL_PROXY` / `SUPER_CRAWL_RESPECT_NO_PROXY`
- `SUPER_CRAWL_X_BACKEND` (`auto`, `session`, `official`, `public`, `web`, `archive`), `SUPER_CRAWL_X_BEARER_TOKEN`, `SUPER_CRAWL_X_AUTH_TOKEN`, `SUPER_CRAWL_X_CT0`
- `SUPER_CRAWL_TIKTOK_FETCH_BACKEND`, `SUPER_CRAWL_TIKTOK_SEARCH_BACKEND`, `SUPER_CRAWL_TIKTOK_BROWSER_STATEFUL`, `SUPER_CRAWL_TIKTOK_SERVICE_URL`, `SUPER_CRAWL_TIKTOK_SERVICE_TOKEN`, `SUPER_CRAWL_TIKTOK_SERVICE_FLAVOR`
- `SUPER_CRAWL_CAPTCHA_MODE` (`off`/`auto`), `SUPER_CRAWL_CAPTCHA_PRIMARY` (`local`/`sadcaptcha`/`2captcha`), `SUPER_CRAWL_CAPTCHA_FALLBACK`, `SUPER_CRAWL_CAPTCHA_ALLOW_PAID`, `SUPER_CRAWL_CAPTCHA_CDP_URL`
- `GITHUB_TOKEN` — Optional GitHub token for higher REST rate limits
