---
name: omnisift
description: Zero-login-first multi-platform social & web intelligence engine (X, TikTok, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, arXiv, Mastodon, Watchlist, Crawler, OSINT, FTS5 Archive). Use when an agent needs to read social posts, videos, comments, timelines, profiles, feeds, web articles, crawl sites, research topics, or check usernames without logging in.
---

# omnisift — Social & Web Intel Skill (`v0.4.4`)

Use `omnisift` whenever you need public posts, short videos, comments, timelines, repos, papers, profiles, feeds, search hits, site crawls, structured extraction, or username recon without requiring account login.

## Preferred Invocation

1. **If `omnisift` MCP tools are connected (16 tools)**, prefer them directly:
   - `omnisift_fetch`, `omnisift_fetch_batch`, `omnisift_comments`
   - `omnisift_search`, `omnisift_research`
   - `omnisift_profile`, `omnisift_osint`
   - `omnisift_watchlist_manage`, `omnisift_watchlist_run`
   - `omnisift_map`, `omnisift_crawl`, `omnisift_extract`
   - `omnisift_feed`, `omnisift_archive_search`, `omnisift_health`, `omnisift_status`
2. **Via CLI (local or zero-install `uvx` on Muse Online / cloud sandboxes)**:

```bash
# Auto-detect URL (6-tier X post, TikTok /video /photo /t/ vm/vt shortlink, Google News decode, GitHub, Wikipedia, Web)
omnisift fetch "<url>" --format markdown

# X & TikTok timeline / profile without login
omnisift profile x <handle> --limit 15 --max-pages 2 --format markdown
omnisift profile tiktok <handle> --limit 15 --format json

# TikTok comments (reads /api/comment/list/ via Chrome Bridge guest/session, OMNISIFT_TIKTOK_SERVICE_URL, or optional TikTokApi)
omnisift comments "<tiktok_video_url>" --limit 20 --cursor 20 --format json

# Cross-platform no-login search (omit --backend to respect config; explicit --backend overrides config)
omnisift search "<query>" --sources web,news,hn,x,tiktok,reddit,bluesky --since today --tz Asia/Ho_Chi_Minh --max-pages 2 --format json

# Watchlists (zero-login account tracking filtered to UTC+7 windows)
omnisift watchlist add ai x simonw
omnisift watchlist add ai tiktok davidteathercodes
omnisift watchlist run ai --since 24h --tz Asia/Ho_Chi_Minh --format markdown

# Deep topic research, site map, BFS crawl, structured CSS/JSON-LD extract
omnisift research "<topic>" --sources news,hn,github,wikipedia,arxiv --fetch-top 3 --format markdown
omnisift map "https://example.com" --limit 50 --format markdown
omnisift crawl "https://example.com" --max-pages 10 --depth 2 --format markdown
omnisift extract "https://example.com" --css "headings=h1,h2" --format json

# OSINT, Offline FTS5 Archive (preserves comments vs videos) & Circuit-breaker health
omnisift osint <username> --format markdown
omnisift archive-search "<query>" --limit 20 --format markdown
omnisift health

# Zero-install execution anywhere with uvx (Muse online / remote sandbox):
uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift search "<query>" --sources all --format json
```

## TikTok & Error Handling Rules for Agents

- **Backend precedence**: explicit override (`backend` / `--backend`) > configured setting (`tiktok_fetch_backend` / `tiktok_search_backend`) > `"auto"`.
- **TikTok capability split**:
  - Single video, `/t/` / `vm` / `vt` shortlinks, and public profiles work zero-login via `yt-dlp` (`repost_count` -> `shares`).
  - Native browser search tries `opencli@2.0.3` first (stock `opencli tiktok search` can fail upstream with JSON `PARSE_ERROR`) and, when Chrome Browser Bridge is connected, automatically preserves the upstream error in `provider_errors` (`degraded=true`) and recovers search via real `/api/search/general/full/` responses (`browser_network`, real `next_cursor`) or visible DOM links (`browser_dom`, `incomplete=true`). On Muse Online/cloud without Bridge, use `--backend web` (`OMNISIFT_TIKTOK_SEARCH_BACKEND=web`) for fast Google News + `yt-dlp` enrichment.
  - Comments read `/api/comment/list/` via Chrome Browser Bridge (works on public videos even in guest sessions, never calling `opencli tiktok comment`), or via `OMNISIFT_TIKTOK_SERVICE_URL` / optional `TikTokApi`.
- `NO_RESULTS`: Providers executed cleanly and found zero matches (distinct from rate-limit/outage/error envelopes).
- `UNSUPPORTED`: Capability or backend (e.g., comments unconfigured, `/photo/` without album extractor, profile `--cursor` on TikTok) is unavailable.
- `AUTH_WALL` / `SESSION_EXPIRED`: Facebook, private X/TikTok account, or OpenCLI session blocked guest access, or optional session cookie expired. Do **not** retry blindly; pivot to `omnisift search` or `omnisift watchlist run`.
- `RATE_LIMITED` / `UPSTREAM_UNAVAILABLE`: Circuit-breaker temporarily cools down the failing provider; check `omnisift health` or query offline archive via `omnisift archive-search "<query>"`.
