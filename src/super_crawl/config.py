"""Configuration management for super-crawl (~/.super-crawl/config.json + env vars)."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

DEFAULT_HOME = Path.home() / ".super-crawl"
LEGACY_HOME = Path.home() / ".omnisift"


def _env(suffix: str) -> str | None:
    """Read SUPER_CRAWL_<suffix> first, falling back to legacy OMNISIFT_<suffix>."""
    val = os.environ.get(f"SUPER_CRAWL_{suffix}")
    if val:
        return val
    return os.environ.get(f"OMNISIFT_{suffix}")


DEFAULT_NITTER_MIRRORS = [
    "https://xcancel.com",
    "https://nitter.net",
    "https://nitter.privacyredirect.com",
    "https://nitter.poast.org",
]


class OmniConfig(BaseModel):
    """Runtime configuration prioritizing zero-login strategies."""

    home_dir: Path = Field(default=DEFAULT_HOME)
    cache_ttl_seconds: int = Field(default=900)
    request_timeout_seconds: float = Field(default=20.0)
    proxy_url: str | None = Field(default=None)
    searxng_url: str | None = Field(default=None)
    rsshub_url: str | None = Field(default=None)
    nitter_mirrors: list[str] = Field(default_factory=lambda: list(DEFAULT_NITTER_MIRRORS))
    # X backend & optional authenticated/official credentials (isolated strictly to x_session.py)
    x_backend: str = Field(default="auto")  # auto | session | official | public | web | archive
    x_session_provider: str = Field(default="twitter_cli")  # twitter_cli | twscrape
    x_auth_token: str | None = Field(default=None)
    x_ct0: str | None = Field(default=None)
    x_bearer_token: str | None = Field(default=None)
    twitter_cli_bin: str = Field(default="twitter")
    facebook_cookie: str | None = Field(default=None)
    # TikTok optional backends & strict operation bounds
    tiktok_fetch_backend: str = Field(default="auto")
    tiktok_search_backend: str = Field(default="auto")
    yt_dlp_bin: str = Field(default="yt-dlp")
    opencli_bin: str = Field(default="opencli")
    tiktok_storage_state_path: str | None = Field(default=None)
    tiktok_ms_token: str | None = Field(default=None)
    tiktok_service_url: str | None = Field(default=None)
    tiktok_service_token: str | None = Field(default=None)
    tiktok_service_flavor: str = Field(default="generic")
    tiktok_enrich_top: int = Field(default=5)
    tiktok_max_pages: int = Field(default=2)
    tiktok_operation_timeout_seconds: float = Field(default=45.0)
    tiktok_browser_stateful: bool = True
    captcha_mode: str = Field(default="off", pattern="^(off|auto)$")
    captcha_primary: str = Field(default="local", pattern="^(local|sadcaptcha|2captcha)$")
    captcha_fallback: str = Field(default="none", pattern="^(none|local|sadcaptcha|2captcha)$")
    captcha_allow_paid: bool = False
    sadcaptcha_api_key: str | None = Field(default=None, repr=False, exclude=True)
    twocaptcha_api_key: str | None = Field(default=None, repr=False, exclude=True)
    captcha_cdp_url: str = "http://127.0.0.1:9227"
    captcha_max_attempts: int = Field(default=3, ge=1, le=5)
    captcha_timeout_seconds: float = Field(default=120, ge=1, le=300)
    captcha_attempt_cost_usd: float = Field(default=0.005, gt=0, le=1)
    captcha_job_budget_usd: float = Field(default=0.05, ge=0, le=10)
    captcha_daily_budget_usd: float = Field(default=1, ge=0, le=100)
    browser_checkpoint_ttl_seconds: int = Field(default=1800, ge=60, le=86400)

    @property
    def db_path(self) -> Path:
        """SQLite cache database location."""
        return self.home_dir / "cache.db"

    @property
    def config_file(self) -> Path:
        """Config file location."""
        return self.home_dir / "config.json"

    @property
    def watchlist_file(self) -> Path:
        """Watchlist store location."""
        return self.home_dir / "watchlists.json"


def load_config() -> OmniConfig:
    """Load config from ~/.super-crawl/config.json (or legacy ~/.omnisift) overlaid with SUPER_CRAWL_* / OMNISIFT_* env vars."""
    raw_home = _env("HOME")
    if raw_home:
        home = Path(raw_home).expanduser()
    elif not DEFAULT_HOME.exists() and LEGACY_HOME.exists():
        home = LEGACY_HOME
    else:
        home = DEFAULT_HOME
    home.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {"home_dir": home}

    cfg_path = home / "config.json"
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass

    env_map = {
        "PROXY": "proxy_url",
        "SEARXNG_URL": "searxng_url",
        "RSSHUB_URL": "rsshub_url",
        "X_BACKEND": "x_backend",
        "X_SESSION_PROVIDER": "x_session_provider",
        "X_AUTH_TOKEN": "x_auth_token",
        "X_CT0": "x_ct0",
        "X_BEARER_TOKEN": "x_bearer_token",
        "TWITTER_CLI_BIN": "twitter_cli_bin",
        "FB_COOKIE": "facebook_cookie",
        "TIKTOK_FETCH_BACKEND": "tiktok_fetch_backend",
        "TIKTOK_SEARCH_BACKEND": "tiktok_search_backend",
        "YT_DLP_BIN": "yt_dlp_bin",
        "OPENCLI_BIN": "opencli_bin",
        "TIKTOK_STORAGE_STATE_PATH": "tiktok_storage_state_path",
        "TIKTOK_MS_TOKEN": "tiktok_ms_token",
        "TIKTOK_SERVICE_URL": "tiktok_service_url",
        "TIKTOK_SERVICE_TOKEN": "tiktok_service_token",
        "TIKTOK_SERVICE_FLAVOR": "tiktok_service_flavor",
        "CAPTCHA_MODE": "captcha_mode",
        "CAPTCHA_PRIMARY": "captcha_primary",
        "CAPTCHA_FALLBACK": "captcha_fallback",
        "SADCAPTCHA_API_KEY": "sadcaptcha_api_key",
        "2CAPTCHA_API_KEY": "twocaptcha_api_key",
        "CAPTCHA_CDP_URL": "captcha_cdp_url",
    }
    for env_suffix, field_name in env_map.items():
        if val := _env(env_suffix):
            data[field_name] = val.strip()

    for int_suffix, field_name in (
        ("CACHE_TTL", "cache_ttl_seconds"),
        ("TIKTOK_ENRICH_TOP", "tiktok_enrich_top"),
        ("TIKTOK_MAX_PAGES", "tiktok_max_pages"),
        ("CAPTCHA_MAX_ATTEMPTS", "captcha_max_attempts"),
        ("BROWSER_CHECKPOINT_TTL_SECONDS", "browser_checkpoint_ttl_seconds"),
    ):
        if raw_int := _env(int_suffix):
            with contextlib.suppress(ValueError):
                data[field_name] = int(raw_int)

    if raw_float := _env("TIKTOK_OPERATION_TIMEOUT_SECONDS"):
        with contextlib.suppress(ValueError):
            data["tiktok_operation_timeout_seconds"] = float(raw_float)

    for suffix, field in (
        ("CAPTCHA_TIMEOUT_SECONDS", "captcha_timeout_seconds"),
        ("CAPTCHA_ATTEMPT_COST_USD", "captcha_attempt_cost_usd"),
        ("CAPTCHA_JOB_BUDGET_USD", "captcha_job_budget_usd"),
        ("CAPTCHA_DAILY_BUDGET_USD", "captcha_daily_budget_usd"),
    ):
        if value := _env(suffix):
            data[field] = float(value)
    if value := _env("TIKTOK_BROWSER_STATEFUL"):
        data["tiktok_browser_stateful"] = value.lower() not in ("0", "false", "off")
    if value := _env("CAPTCHA_ALLOW_PAID"):
        data["captcha_allow_paid"] = value.lower() in ("1", "true", "on")

    if mirrors := _env("NITTER_MIRRORS"):
        data["nitter_mirrors"] = [m.strip().rstrip("/") for m in mirrors.split(",") if m.strip()]

    return OmniConfig.model_validate(data)


SuperCrawlConfig = OmniConfig
