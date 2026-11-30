---
name: omnisift
description: Zero-login-first multi-platform social & web intelligence engine (X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, arXiv, Mastodon, Crawler, OSINT, FTS5 Archive). Use when an agent needs to read social posts, profiles, feeds, web articles, crawl sites, research topics, or check usernames without logging in.
---

# omnisift — Social & Web Intel Skill

Use `omnisift` whenever you need public posts, repos, papers, profiles, feeds, search hits, site crawls, structured extraction, or username recon without requiring account login.

## Preferred Invocation

1. **If `omnisift` MCP tools are connected**, prefer them directly:
   - `omnisift_fetch`, `omnisift_fetch_batch`
   - `omnisift_search`, `omnisift_research`
   - `omnisift_profile`, `omnisift_osint`
   - `omnisift_map`, `omnisift_crawl`, `omnisift_extract`
   - `omnisift_feed`, `omnisift_archive_search`, `omnisift_status`
2. **Via CLI (local or zero-install `uvx` on Muse Online / cloud sandboxes)**:

```bash
# Auto-detect URL (X, Facebook, Reddit, Bluesky, Telegram, YouTube, GitHub, Wikipedia, RSS, Web)
omnisift fetch "<url>" --format markdown

# Concurrent multi-URL fetch + CSV/JSONL export
omnisift batch "<url1>" "<url2>" --format jsonl --out out.jsonl

# Cross-platform no-login search
omnisift search "<query>" --sources web,news,hn,github,x,reddit,bluesky --format json

# Deep topic research (search + auto-fetch top hits)
omnisift research "<topic>" --sources news,hn,github,wikipedia,arxiv --fetch-top 3 --format markdown

# Site URL map, BFS crawl, and structured CSS/JSON-LD extraction
omnisift map "https://example.com" --limit 50 --format markdown
omnisift crawl "https://example.com" --max-pages 10 --depth 2 --format markdown
omnisift extract "https://example.com" --css "headings=h1,h2" --format json

# Profile + OSINT + Offline FTS5 Archive
omnisift profile x <handle> --limit 10 --format markdown
omnisift osint <username> --format markdown
omnisift archive-search "<query>" --limit 20 --format markdown

# Zero-install execution anywhere with uvx (Muse online / remote sandbox):
uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift search "<query>" --sources all --format json
```

## Error Handling Rules for Agents

- `AUTH_WALL`: Facebook or a private account blocked guest access. Do **not** retry blindly; pivot to `omnisift search "<query>" --sources facebook` (or `--sources all`) to pull indexed public posts.
- `RATE_LIMITED`: Wait or query offline SQLite archive via `omnisift archive-search "<query>"`.
- `BLOCKED`: Direct TLS fetch hit Cloudflare/WAF. `omnisift fetch` automatically falls back to `r.jina.ai`; pass `--jina` or configure `OMNISIFT_PROXY` / `OMNISIFT_SEARXNG_URL` if needed.
