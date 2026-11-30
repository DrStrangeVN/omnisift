---
name: omnisift
description: Zero-login-first multi-platform social & web intelligence engine (X, TikTok, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, arXiv, Mastodon, Watchlist, Crawler, OSINT, FTS5 Archive). Use when an agent needs to read social posts, videos, comments, timelines, profiles, feeds, web articles, crawl sites, research topics, or check usernames without logging in.
---

# omnisift — Social & Web Intel Skill (`v0.6.1`)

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
omnisift comments "<tiktok_video_url>" --limit 100 --include-replies --max-pages 10 --format json
# Resume the exact opaque next_cursor; do not invent numeric positions.
omnisift comments "<tiktok_video_url>" --cursor "<returned_next_cursor>" --include-replies --format json

# Cross-platform no-login search (25+ sources; omit --backend to respect config; explicit --backend overrides config)
omnisift search "<query>" --sources web,news,hn,x,tiktok,reddit,bluesky,threads,substack,huggingface,devto,stackoverflow,lobsters,packages --since today --tz Asia/Ho_Chi_Minh --max-pages 2 --format json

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

## Stateful Chrome Bridge recovery (0.5.0rc4)

Install the optional `captcha` extra for the CDP response collector and solver executor. The existing Chrome Bridge browser must expose a loopback CDP endpoint (default `http://127.0.0.1:9227`). Search and comments keep the same tab and buffer across calls using opaque `os1_` continuation tokens; tokens are bound to target and reply scope, expire, and reject numeric cursors. Set `OMNISIFT_TIKTOK_BROWSER_STATEFUL=false` only to explicitly use the legacy adapter.

`include_replies=true` / `--include-replies` opts into root + reply collection. `max_pages` bounds each call; drain `next_cursor` until null. Inspect `progress`, `incomplete` and `stop_reason`; a partial page is not a complete conversation. DOM-only data is not used to fabricate continuation.

CAPTCHA solving starts disabled. Run `omnisift captcha-setup --provider sadcaptcha` once to save a key without echo; the command enables automatic recovery. SadCaptcha currently supports puzzle/rotate in the new executor; 2Captcha fallback supports puzzle via coordinates. Shape/icon challenges remain unsupported in this implementation. Configured providers can charge for attempts. Attempts, deadlines and conservative cost reservations are bounded. Provider answers are not proof of TikTok acceptance.

A CAPTCHA failure returns `CAPTCHA_REQUIRED` plus a resumable checkpoint; it does not mean zero comments. `omnisift captcha-jobs` lists paused jobs; `omnisift captcha-jobs --watch` runs bounded deferred retries in the foreground and saves recovered results under the private browser-state directory. This worker must remain running; installation does not start an OS background service. Login/2FA/private access stays a distinct error. Never expose provider keys, cookies, signed URLs or browser storage in reports.

Free default recommendation: install `captcha-local` extra and run `omnisift captcha-setup --provider local`. This enables bounded local puzzle recognition without an API key and explicitly disables paid provider fallback. Current local support is puzzle-only, experimental for TikTok until live challenge acceptance is measured; do not claim all CAPTCHA types are handled.
