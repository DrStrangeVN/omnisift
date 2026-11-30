"""Configuration management for omnisift (~/.omnisift/config.json + env vars)."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

DEFAULT_HOME = Path.home() / ".omnisift"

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
    """Load config from ~/.omnisift/config.json overlaid with OMNISIFT_* environment vars."""
    home = Path(os.environ.get("OMNISIFT_HOME", str(DEFAULT_HOME))).expanduser()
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
        "OMNISIFT_PROXY": "proxy_url",
        "OMNISIFT_SEARXNG_URL": "searxng_url",
        "OMNISIFT_RSSHUB_URL": "rsshub_url",
        "OMNISIFT_X_BACKEND": "x_backend",
        "OMNISIFT_X_SESSION_PROVIDER": "x_session_provider",
        "OMNISIFT_X_AUTH_TOKEN": "x_auth_token",
        "OMNISIFT_X_CT0": "x_ct0",
        "OMNISIFT_X_BEARER_TOKEN": "x_bearer_token",
        "OMNISIFT_TWITTER_CLI_BIN": "twitter_cli_bin",
        "OMNISIFT_FB_COOKIE": "facebook_cookie",
    }
    for env_key, field_name in env_map.items():
        val = os.environ.get(env_key)
        if val:
            data[field_name] = val.strip()

    if ttl := os.environ.get("OMNISIFT_CACHE_TTL"):
        with contextlib.suppress(ValueError):
            data["cache_ttl_seconds"] = int(ttl)

    if mirrors := os.environ.get("OMNISIFT_NITTER_MIRRORS"):
        data["nitter_mirrors"] = [m.strip().rstrip("/") for m in mirrors.split(",") if m.strip()]

    return OmniConfig.model_validate(data)
