---
name: super-crawl
description: Zero-login-first multi-platform social & web intelligence engine (X, TikTok, Threads, Instagram, Facebook, Reddit, Bluesky, Telegram, YouTube, Substack, Medium, LinkedIn, Bilibili, Hugging Face, Dev.to, Stack Overflow, Lobsters, Lemmy, Podcasts, PyPI/npm, GitHub, Wikipedia, arXiv, Mastodon, Watchlist, Crawler, OSINT, FTS5 Archive). Use when an agent needs to read social posts, videos, comments, timelines, profiles, feeds, web articles, crawl sites, research topics, or check usernames without logging in.
---

# super-crawl — Social & Web Intel Skill (`v0.7.0`)

Use `/super-crawl` whenever you need public posts, short videos, comments, timelines, repos, papers, profiles, feeds, search hits, site crawls (`/llms.txt` + sitemaps + Wayback fallback), structured extraction, or username recon (22 platforms) without requiring account login.

## Preferred Invocation

1. **If `super-crawl` MCP tools are connected (16 tools)**, prefer them directly:
   - `super_crawl_fetch`, `super_crawl_fetch_batch`, `super_crawl_comments`
   - `super_crawl_search`, `super_crawl_research`
   - `super_crawl_profile`, `super_crawl_osint`
   - `super_crawl_watchlist_manage`, `super_crawl_watchlist_run`
   - `super_crawl_map`, `super_crawl_crawl`, `super_crawl_extract`
   - `super_crawl_feed`, `super_crawl_archive_search`, `super_crawl_health`, `super_crawl_status`
2. **Via CLI (local or zero-install `uvx` on Muse Online / cloud sandboxes)**:

```bash
# Auto-detect URL (26 platforms: X, TikTok, Threads, Instagram, Substack, Medium, LinkedIn, Bilibili, HuggingFace, Dev.to, SO, Lobsters, Lemmy, PyPI/npm, GitHub, Wikipedia, Web + Wayback)
super-crawl fetch "<url>" --format markdown

# Public timelines & profiles without login
super-crawl profile x <handle> --limit 15 --max-pages 2 --format markdown
super-crawl profile tiktok <handle> --limit 15 --format json
super-crawl profile threads <handle> --limit 10 --format json

# TikTok comments (reads /api/comment/list/ via Chrome Bridge guest/session, SUPER_CRAWL_TIKTOK_SERVICE_URL, or optional TikTokApi)
super-crawl comments "<tiktok_video_url>" --limit 100 --include-replies --max-pages 10 --format json
# Resume the exact opaque next_cursor; do not invent numeric positions.
super-crawl comments "<tiktok_video_url>" --cursor "<returned_next_cursor>" --include-replies --format json

# Cross-platform no-login search (27 sources; omit --backend to respect config; explicit --backend overrides config)
super-crawl search "<query>" --sources web,news,hn,x,tiktok,reddit,bluesky,threads,substack,huggingface,devto,stackoverflow,lobsters,packages --since today --tz Asia/Ho_Chi_Minh --max-pages 2 --format json

# Watchlists (zero-login account tracking filtered to UTC+7 windows)
super-crawl watchlist add ai x simonw
super-crawl watchlist add ai tiktok davidteathercodes
super-crawl watchlist run ai --since 24h --tz Asia/Ho_Chi_Minh --format markdown

# Deep topic research, site map (/llms.txt + sitemap.xml), BFS crawl, structured CSS/JSON-LD extract
super-crawl research "<topic>" --sources news,hn,github,wikipedia,arxiv --fetch-top 3 --format markdown
super-crawl map "https://example.com" --limit 50 --format markdown
super-crawl crawl "https://example.com" --max-pages 10 --depth 2 --format markdown
super-crawl extract "https://example.com" --css "headings=h1,h2" --format json

# 22-platform OSINT, Offline FTS5 Archive & Circuit-breaker health
super-crawl osint <username> --format markdown
super-crawl archive-search "<query>" --limit 20 --format markdown
super-crawl health
super-crawl-doctor

# Zero-install execution anywhere with uvx (Muse online / remote sandbox):
uvx --from git+https://github.com/DrStrangeVN/super-crawl super-crawl search "<query>" --sources all --format json
```

## TikTok & Error Handling Rules for Agents

- **Backend precedence**: explicit override (`backend` / `--backend`) > configured setting (`tiktok_fetch_backend` / `tiktok_search_backend`) > `"auto"`.
- **Environment variables**: use `SUPER_CRAWL_*` (legacy `OMNISIFT_*` remains supported as fallback).
- **TikTok capability split**:
  - Single video, `/t/` / `vm` / `vt` shortlinks, and public profiles work zero-login via `yt-dlp` (`repost_count` -> `shares`).
  - Native browser search tries `opencli@2.0.3` first (stock `opencli tiktok search` can fail upstream with JSON `PARSE_ERROR`) and, when Chrome Browser Bridge is connected, automatically preserves the upstream error in `provider_errors` (`degraded=true`) and recovers search via real `/api/search/general/full/` responses (`browser_network`, real `next_cursor`) or visible DOM links (`browser_dom`, `incomplete=true`). On Muse Online/cloud without Bridge, use `--backend web` (`SUPER_CRAWL_TIKTOK_SEARCH_BACKEND=web`) for fast Google News + `yt-dlp` enrichment.
  - Comments read `/api/comment/list/` via Chrome Browser Bridge (works on public videos even in guest sessions, never calling `opencli tiktok comment`), or via `SUPER_CRAWL_TIKTOK_SERVICE_URL` / optional `TikTokApi`.
- `NO_RESULTS`: Providers executed cleanly and found zero matches (distinct from rate-limit/outage/error envelopes).
- `UNSUPPORTED`: Capability or backend (e.g., comments unconfigured, `/photo/` without album extractor, profile `--cursor` on TikTok) is unavailable.
- `AUTH_WALL` / `SESSION_EXPIRED`: Facebook, private X/TikTok/Instagram account, or LinkedIn wall blocked guest access. Do **not** retry blindly; pivot to `super-crawl search` or `super-crawl watchlist run`.
- `RATE_LIMITED` / `UPSTREAM_UNAVAILABLE`: Circuit-breaker temporarily cools down the failing provider; check `super-crawl health` or query offline archive via `super-crawl archive-search "<query>"`.

## Stateful Chrome Bridge & CAPTCHA recovery

Install the `captcha` extra (`super-crawl[captcha]`) for the CDP response collector and solver executor. Keep OpenCLI Bridge connected to Chrome with loopback CDP on `http://127.0.0.1:9227` (`SUPER_CRAWL_CAPTCHA_CDP_URL`). Search and comments use opaque `os1_` continuation tokens bound to target and reply scope, rejecting numeric cursors. Set `SUPER_CRAWL_TIKTOK_BROWSER_STATEFUL=false` only to force legacy fallback.

`include_replies=true` / `--include-replies` collects roots + replies, matching emoji-bearing roots safely and skipping missing threads without starving others; inspect `progress` (`roots_collected`, `replies_collected`, `replies_advertised`, `reply_count_discrepancies`, `threads_pending`, `thread_errors`, `stop_reason`).

CAPTCHA recovery starts disabled (`mode=off`). Free local puzzle matching: `super-crawl[captcha-local]` + `super-crawl captcha-setup --provider local` (disables paid fallback). Never expose provider keys, cookies, signed URLs, or storage state in reports.
