# omnisift

**Zero-login-first multi-platform social & web intelligence engine (`v0.6.1`, 25+ channels)** built as one unified repository for **Antigravity**, **Codex**, **Muse (local & online)**, **Claude Code**, **Cursor**, and standalone Python/CLI workflows.

Synthesizes the strongest patterns from `FxEmbed`, `twitter-cli`, `twscrape`, `x-tweet-fetcher`, `yt-dlp`, `OpenCLI`, `TikTok-Api`, `Scrapling`, `r.jina.ai`, `Wayback Machine`, `Crawl4AI`, `Firecrawl`, `Agent-Reach`, `facebook-scraper`, `RSSHub`, `SearXNG`, and `Maigret`:
- **Social & Creator Channels (25+ Platforms)**: X, TikTok, Threads (`threads.com` SSR JSON), Instagram (`embed/captioned` + `yt-dlp`), Substack (`/api/v1/archive` & `/api/v1/posts`), Medium (RSS + Jina + Wayback), LinkedIn (JSON-LD + guest jobs), Bilibili (`/popular` + `yt-dlp`), Bluesky, Telegram, Reddit, Facebook, YouTube, Mastodon.
- **Tech, AI, Dev & Knowledge Channels**: Hugging Face (`/api/daily_papers`, `/api/models`, datasets, spaces), Dev.to (`/api/articles` + full markdown), Stack Overflow / Stack Exchange v2.3, Lobste.rs, Lemmy v3, Podcasts (Apple/iTunes directory + RSS links), PyPI & npm registries, GitHub, Wikipedia, arXiv.
- **Resilient Web, `llms.txt` Mapping & 22-Platform OSINT**: `curl_cffi` + `trafilatura` -> `r.jina.ai` Markdown reader -> Internet Archive **Wayback Machine** 3rd-tier fallback; `map_site` parses `/llms.txt` & `/llms-full.txt` alongside `robots.txt` & `sitemap.xml`; `osint` checks 22 platforms concurrently.
- **6-tier Zero-Login X Single-Post Cascade**: `FxEmbed v2` -> `FxTwitter v1` -> `VxTwitter` -> `Twitter CDN Syndication` -> `Twitter oEmbed` -> optional `twitter-cli` (supports `/status/`, `/statuses/`, `/i/web/status/`, `/i/status/`).
- **Zero-Login X Timeline via FxEmbed v2**: `api.fxtwitter.com/2/profile/{handle}/statuses` with `cursor` pagination, exact `[:limit]` slicing, profile metadata extraction, and per-post FTS5 indexing.
- **TikTok Intelligence (`v0.4.4`)**: Zero-login metadata-only single video, shortlinks (`vm`/`vt`/`t.tiktok.com` and `www.tiktok.com/t/...`), and public profile fetching via `yt-dlp` (`repost_count` -> `shares`, `generic_caption` marked `partial`, zero media downloads); real Chrome Browser Bridge (`@jackwener/opencli@2.0.3` + Extension `1.0.27`) capture of page-generated `/api/search/general/full/` (`browser_network`) and `/api/comment/list/` comments (guest-capable, canonical video-owner comment URLs, never calling `opencli tiktok comment`) with honest `browser_dom` (`incomplete=true`) fallback; Google News `/rss/articles/` decoder -> `yt-dlp` enrichment for zero-browser/Muse Online environments; non-colliding FTS5 comment/video archive identity `(platform, kind, id)`.
- **Zero-Login X & Facebook Discovery + Google News Decoder**: `SearXNG` + `Google News RSS` (`batchexecute` URL decoder) + automatic `FxEmbed`/`CDN` tweet hydration + `DuckDuckGo` fallback.
- **Timezone-Aware Watchlists (`Asia/Ho_Chi_Minh`)**: Track curated X, TikTok, Bluesky, Telegram, Reddit, YouTube, GitHub, and RSS sources, filter by `--since today|morning|24h|7d` in UTC+7, deduplicate, and archive every post to FTS5.
- **Provider Circuit-Breaker & Honest Error Taxonomy**: SQLite-backed `provider_health` cooldowns honoring `Retry-After`, `provider_errors`, `degraded`, `incomplete`, `coverage`, distinguishing `NO_RESULTS` from `RATE_LIMITED` / `UPSTREAM_UNAVAILABLE` / `SESSION_EXPIRED` / `AUTH_WALL` / `UNSUPPORTED`, and catching HTTP 200 JSON error envelopes.
- **4 interfaces out of the box**: CLI (`omnisift`), 16-tool MCP Server (`omnisift-mcp` via `stdio` / `streamable-http` / `sse`), Python SDK (`OmniClient`), and `SKILL.md`.

## Quick Install

```bash
uv tool install --editable git+https://github.com/DrStrangeVN/omnisift
# Or from a local clone:
uv tool install --editable /path/to/omnisift

# Optional TikTok comments extra (not installed by default):
# uv pip install "omnisift[tiktok-api]"

# Optional OpenCLI browser adapter (requires Chrome Browser Bridge + logged-in tab):
# npm install --prefix ~/.local @jackwener/opencli@2.0.3

omnisift doctor
```

## CLI Quick Reference

```bash
# Single X post & TikTok video/shortlink (zero login via yt-dlp)
omnisift fetch "https://x.com/nhutqui2309/status/2122510785717162216" --format markdown
omnisift fetch "https://www.tiktok.com/@tiktok/video/7710348513128828191" --format json
omnisift fetch "https://www.tiktok.com/t/ZSr123456/" --format json

# Zero-login X & TikTok profiles
omnisift profile x simonw --limit 10 --max-pages 2 --format markdown
omnisift profile tiktok davidteathercodes --limit 10 --format json

# TikTok comments (requires OMNISIFT_TIKTOK_SERVICE_URL or optional TikTokApi + storage_state/ms_token)
omnisift comments "https://www.tiktok.com/@tiktok/video/7710348513128828191" --limit 20 --cursor 20 --format json

# Multi-source search (25+ channels; explicit --backend overrides config > auto; --max-pages / --cursor when supported)
omnisift search "AI tools" --sources tiktok --limit 5 --max-pages 2 --format json
omnisift search "google ultra thủ thuật" --sources x --limit 5 --format markdown
omnisift search "AI agents" --sources news,hn,github,huggingface,devto,stackoverflow,lobsters,packages --since 7d --format markdown
omnisift search "AI newsletters" --sources substack,medium,threads,lemmy,podcasts --limit 5 --format json
omnisift research "Model Context Protocol" --fetch-top 3 --format markdown --out briefing.md

# Site map (/llms.txt + /llms-full.txt + sitemap.xml), BFS crawl, structured extract, 22-platform OSINT, FTS5 archive
omnisift map "https://example.com" --limit 50
omnisift crawl "https://example.com" --max-pages 10 --depth 2
omnisift extract "https://example.com" --css "headings=h1,h2" --format json
omnisift osint "torvalds" --format markdown
omnisift archive-search "Model Context" --format markdown
omnisift health
```

## Backend Precedence & TikTok Capabilities

- **Backend Precedence**: explicit call override (`--backend` / `backend` when passed) **>** configured setting (`OMNISIFT_TIKTOK_FETCH_BACKEND` / `OMNISIFT_TIKTOK_SEARCH_BACKEND` / `OMNISIFT_X_BACKEND`) **>** `"auto"`.
- **Single video & `/t/` shortlinks (`fetch`)**: Works zero-login via `yt-dlp --dump-single-json --skip-download --no-playlist` (`repost_count` -> `metrics.shares`; Douyin & lookalike domains rejected). Passing `--backend service` uses `OMNISIFT_TIKTOK_SERVICE_URL` directly without calling `yt-dlp`.
- **Public creator profile (`profile tiktok`)**: Zero-login via `yt-dlp --flat-playlist` (or optional `opencli`). Neither `yt-dlp` nor `opencli@2.0.3` supports profile `--cursor`; passing `--cursor` on TikTok profile returns `UNSUPPORTED`.
- **Keyword search (`search --sources tiktok`)**: First tries stock `opencli` (`@jackwener/opencli@2.0.3`, `offset=0` only); because stock `opencli tiktok search` can fail upstream with JSON `PARSE_ERROR` (`Unexpected end of JSON input`), OmniSift keeps that error in `provider_errors` (with `degraded=true` when fallback triggered) and recovers keyword search via Chrome Browser Bridge `browser_network` (`/api/search/general/full/`, real `next_cursor`) or `browser_dom` (`incomplete=true`). 100-char truncated captions are enriched via `yt-dlp`. Without Chrome Bridge, falls back to Google News wrapper decoding -> `yt-dlp` video enrichment; unresolved hits stay marked `kind="reference"`, `incomplete=true`, `published_at=null`.
- **Photo slideshows (`/photo/`) & comments (`comments`)**: `yt-dlp` photo support applies only when explicit `images` are extracted (`opencli@2.0.3` has no `tiktok video`/`photo` command); otherwise `/photo/` returns `UNSUPPORTED`. Comments read `/api/comment/list/` via Chrome Browser Bridge (guest or logged-in, read-only, never calling `opencli tiktok comment`) and fallback/explicit `OMNISIFT_TIKTOK_SERVICE_URL` (`generic` or `evil0ctal_v5`) or optional `TikTokApi` + `OMNISIFT_TIKTOK_STORAGE_STATE_PATH` / `OMNISIFT_TIKTOK_MS_TOKEN`.

## Muse Local & Muse Online Setup

* **Muse Local (with Chrome Bridge)**:
  * `omnisift mcp-config --client muse` (includes `muse_local_mcp_stdio` using `/Users/steven/.local/bin/omnisift-mcp`).
* **Muse Online (zero-install cloud sandbox)**:
  * `uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift search "macOS tips" --sources tiktok --backend web --limit 5 --format markdown`
  * MCP stdio (set `OMNISIFT_TIKTOK_SEARCH_BACKEND=web` for zero-browser cloud fast path): `uvx --from git+https://github.com/DrStrangeVN/omnisift omnisift-mcp`
  * Streamable HTTP (stateless): `uv run omnisift-mcp --transport streamable-http --host 0.0.0.0 --port 8000 --stateless`
* **Antigravity / Claude Code / Cursor (`mcp_config.json`)** & **Codex (`~/.codex/config.toml`)**: run `omnisift mcp-config --client all`.

## Environment Variables (All Optional)

- `OMNISIFT_SEARXNG_URL` — Self-hosted SearXNG base URL
- `OMNISIFT_RSSHUB_URL` — Self-hosted RSSHub base URL
- `OMNISIFT_NITTER_MIRRORS` — Comma-separated Nitter/XCancel mirrors
- `OMNISIFT_PROXY` — HTTP/SOCKS5 proxy URL (cloud `NO_PROXY` is bypassed cleanly; set `OMNISIFT_RESPECT_NO_PROXY=1` to disable)
- `OMNISIFT_X_BACKEND` — `auto` (default), `session`, `official`, `public`, `web`, or `archive`
- `OMNISIFT_X_SESSION_PROVIDER` — `twitter_cli` (default) or `twscrape`
- `OMNISIFT_X_AUTH_TOKEN` / `OMNISIFT_X_CT0` — Optional read-only X session cookies (passed strictly to `x_session.py` only)
- `OMNISIFT_X_BEARER_TOKEN` — Optional Official X API v2 Bearer token
- `OMNISIFT_TWITTER_CLI_BIN` — Path/name of `twitter-cli` executable (default `twitter`)
- `OMNISIFT_TIKTOK_FETCH_BACKEND` — `auto` (default), `ytdlp`, `service`, `browser`/`opencli`, or `archive`
- `OMNISIFT_TIKTOK_SEARCH_BACKEND` — `auto` (default), `opencli`/`browser`, `service`, `web`, or `archive`
- `OMNISIFT_YT_DLP_BIN` — Path/name of `yt-dlp` executable (default `yt-dlp`)
- `OMNISIFT_OPENCLI_BIN` — Path/name of `opencli` executable (default `opencli`)
- `OMNISIFT_TIKTOK_STORAGE_STATE_PATH` — Playwright storage-state JSON passed into `TikTokApi.create_sessions(context_options=...)`
- `OMNISIFT_TIKTOK_MS_TOKEN` — Optional TikTok `ms_token` for optional `TikTokApi` comments reader
- `OMNISIFT_TIKTOK_SERVICE_URL` / `OMNISIFT_TIKTOK_SERVICE_TOKEN` — Optional external TikTok service endpoint and bearer token
- `OMNISIFT_TIKTOK_SERVICE_FLAVOR` — `generic` (default) or `evil0ctal_v5`
- `OMNISIFT_TIKTOK_ENRICH_TOP` — Max canonical TikTok web-search URLs enriched via `yt-dlp` (default `5`)
- `OMNISIFT_TIKTOK_MAX_PAGES` — Max TikTok pagination pages per search (default `2`)
- `OMNISIFT_TIKTOK_OPERATION_TIMEOUT_SECONDS` — Per-operation TikTok subprocess/API timeout (default `45.0`)
- `OMNISIFT_FB_COOKIE` — Optional fallback cookie for Facebook
- `GITHUB_TOKEN` — Optional GitHub token for higher REST rate limits


## Stateful TikTok browser and CAPTCHA recovery (0.5.0rc4)

This preview adds opaque continuation, a persistent item buffer, reply collection and bounded CAPTCHA recovery. Install the `captcha` extra for Playwright/CDP support. Keep OpenCLI Bridge connected to the same Chrome profile, with its loopback CDP endpoint available at `http://127.0.0.1:9227` (override with `OMNISIFT_CAPTCHA_CDP_URL`). The collector and solver attach to that browser.

```bash
uv tool install --force --editable '.[captcha]'
omnisift comments 'https://www.tiktok.com/@cuong404.mmo/video/7658276451254324500' --include-replies --max-pages 10 --limit 100 --no-cache
```

Continue using exactly `next_cursor` returned by the preceding call, with the same URL/query and reply scope. `limit` counts all returned records, including replies when requested. `max_pages` bounds upstream work per call. Tokens keep unreturned items buffered; they are not raw numeric TikTok offsets. A repeated token with the same limit replays its stored result. Tokens expire after 30 minutes; the same dedicated browser tab must remain available. `progress` distinguishes root completion, pending reply threads, buffered items and failure reason. Set `OMNISIFT_TIKTOK_BROWSER_STATEFUL=false` only to explicitly select the legacy adapter, with its previous limitations.

CAPTCHA recovery is off until configured. Save a provider key once without echoing it:

```bash
omnisift captcha-setup --provider sadcaptcha
# Optional fallback key:
omnisift captcha-setup --provider 2captcha
omnisift captcha-jobs
omnisift captcha-jobs --watch
```

`captcha-setup` atomically merges a key into the existing private config file and enables `captcha_mode=auto`. It does not create an account, purchase credit or call a provider. Setting up a second provider makes it primary; configure `captcha_primary` and `captcha_fallback` in JSON as desired. Environment alternatives: `OMNISIFT_SADCAPTCHA_API_KEY`, `OMNISIFT_2CAPTCHA_API_KEY`, plus `OMNISIFT_CAPTCHA_MODE=auto`.

The implemented SadCaptcha adapter handles puzzle and rotation; the 2Captcha fallback handles puzzle via CoordinatesTask. Other subtypes return an unsupported recovery reason. Both require credit and may charge per attempt. Provider answers are applied and verified in the same tab. Login/2FA/private access is distinct from CAPTCHA. Failed recovery returns `CAPTCHA_REQUIRED`, `incomplete=true` and a checkpoint.

The worker runs in the foreground, polls every 30 seconds, retries due paused jobs at most twice, and saves results as private JSONL under `~/.omnisift/browser-state/`. Installation does not install a LaunchAgent. Keep the worker and Chrome running for unattended recovery. A lost browser tab cannot be resumed as though the same session survived.

Default limits: three paid submissions per checkpoint, 120 seconds per recovery, conservative reservation $0.005 per submission, $0.05 per job and $1 per UTC day shared across processes. Override with `OMNISIFT_CAPTCHA_MAX_ATTEMPTS`, `OMNISIFT_CAPTCHA_TIMEOUT_SECONDS`, `OMNISIFT_CAPTCHA_ATTEMPT_COST_USD`, `OMNISIFT_CAPTCHA_JOB_BUDGET_USD`, and `OMNISIFT_CAPTCHA_DAILY_BUDGET_USD`. Reservations are not invoices: configure an upper bound for the actual provider task price. Failed/uncertain requests keep their reservations. Keys, cookies and challenge images are excluded from status/results.

Fixture tests and live TikTok proof are recorded separately. Test provider integration with a configured key before treating CAPTCHA recovery as operational. Solving a challenge does not make unavailable comments accessible.


### Free local mode (0.5.0rc4)

```bash
uv tool install --force --editable '.[captcha-local]'
omnisift captcha-setup --provider local
omnisift captcha-jobs --watch
```

Local mode uses the MIT-licensed ddddocr 1.6.x slider matcher on this machine. It requires no API key and sends no challenge images to a solving service. Setup selects `captcha_primary=local`, `captcha_fallback=none`, and `captcha_allow_paid=false`. Existing paid keys are retained privately but cannot be used unless paid providers are explicitly enabled. `OMNISIFT_CAPTCHA_ALLOW_PAID=true` or setting up a paid provider is an explicit opt-in.

The local recognizer currently covers puzzle sliders only. It rejects weak matches (confidence below 0.7), unsupported output schemas and out-of-bounds coordinates. It does not solve rotation/3D/icon challenges locally. Matching an image fixture is not proof that TikTok accepts the drag; real challenge acceptance remains a separate smoke test. Low-confidence/unsupported challenges preserve the checkpoint for bounded retry rather than switching to a paid service. There is no per-solve charge in local mode; computation uses the machine's CPU.
