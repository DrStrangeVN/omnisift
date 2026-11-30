---
name: omnisift
description: Zero-login-first multi-platform social & web intelligence engine (X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, arXiv, Mastodon, Watchlist, Crawler, OSINT, FTS5 Archive). Use when an agent needs to read social posts, timelines, profiles, feeds, web articles, crawl sites, research topics, or check usernames without logging in.
---

# omnisift — Social & Web Intel Skill

Use `omnisift` whenever you need public posts, timelines, repos, papers, profiles, feeds, search hits, site crawls, structured extraction, or username recon without requiring account login.

## Preferred Invocation

1. **If `omnisift` MCP tools are connected (15 tools)**, prefer them directly:
   - `omnisift_fetch`, `omnisift_fetch_batch`
   - `omnisift_search`, `omnisift_research`
   - `omnisift_profile`, `omnisift_osint`
   - `omnisift_watchlist_manage`, `omnisift_watchlist_run`
   - `omnisift_map`, `omnisift_crawl`, `omnisift_extract`
   - `omnisift_feed`, `omnisift_archive_search`, `omnisift_health`, `omnisift_status`
2. **Via CLI (local or zero-install `uvx` on Muse Online / cloud sandboxes)**:

```bash
# Auto-detect URL (6-tier X single post, FxEmbed v2 X timeline, Google News decode, GitHub, Wikipedia, Web)
omnisift fetch "<url>" --format markdown

# X timeline / profile without login (cursor pagination)
omnisift profile x <handle> --limit 15 --max-pages 2 --format markdown

# Cross-platform no-login search with UTC+7 time filter
omnisift search "<query>" --sources web,news,hn,x,reddit,bluesky --since today --tz Asia/Ho_Chi_Minh --format json

# Watchlists (zero-login account tracking filtered to UTC+7 windows)
omnisift watchlist add ai x simonw
omnisift watchlist run ai --since 24h --tz Asia/Ho_Chi_Minh --format markdown

# Deep topic research, site map, BFS crawl, structured CSS/JSON-LD extract
omnisift research "<topic>" --sources news,hn,github,wikipedia,arxiv --fetch-top 3 --format markdown
omnisift map "https://example.com" --limit 50 --format markdown
omnisift crawl "https://example.com" --max-pages 10 --depth 2 --format markdown
omnisift extract "https://example.com" --css "headings=h1,h2" --format json

# OSINT, Offline FTS5 Archive & Circuit-breaker health
omnisift osint <username> --format markdown
omnisift archive-search "<query>" --limit 20 --format markdown
omnisift health

# Zero-install execution anywhere with uvx (Muse online / remote sandbox):
uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift search "<query>" --sources all --format json
```

## Error Handling Rules for Agents

- `NO_RESULTS`: Providers executed cleanly and found zero matches (distinct from rate-limit/outage).
- `AUTH_WALL` / `SESSION_EXPIRED`: Facebook or private X account blocked guest access, or optional session cookie expired. Do **not** retry blindly; pivot to `omnisift search "<query>" --sources facebook` or `omnisift watchlist run`.
- `RATE_LIMITED` / `UPSTREAM_UNAVAILABLE`: Circuit-breaker temporarily cools down the failing provider; check `omnisift health` or query offline archive via `omnisift archive-search "<query>"`.
