"""Tests for Typer CLI (pure JSON stdout + commands) and 16-tool MCPServer registration."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from super_crawl.cli import app
from super_crawl.mcp_server import mcp
from super_crawl.models import IntelItem, Platform

runner = CliRunner()


def test_cli_doctor_outputs_clean_json_without_warnings() -> None:
    res = runner.invoke(app, ["doctor"])
    assert res.exit_code == 0
    # Must parse strictly from stdout with zero warning preamble
    data = json.loads(res.stdout)
    assert data["super_crawl_version"] == "0.7.0"
    assert data["version"] == "0.7.0"
    assert "archive_items" in data["cache_stats"]
    assert "x_backend" in data
    assert "tiktok" in data
    assert "yt_dlp_installed" in data["tiktok"]
    assert "tiktok_api_installed" in data["tiktok"]
    assert "tiktok_service_flavor" in data["tiktok"]


def test_cli_mcp_config_all_clients() -> None:
    for client_name in ("codex", "antigravity", "muse", "all"):
        cfg_res = runner.invoke(app, ["mcp-config", "--client", client_name])
        assert cfg_res.exit_code == 0
        assert "super-crawl" in cfg_res.stdout


def test_cli_archive_search(tmp_path: Path, monkeypatch: object) -> None:
    from super_crawl.cache import CacheStore

    monkeypatch.setenv("SUPER_CRAWL_HOME", str(tmp_path))  # type: ignore[attr-defined]
    store = CacheStore(tmp_path / "cache.db")
    store.index_items(
        [
            IntelItem(
                platform=Platform.GITHUB,
                url="https://github.com/DrStrangeVN/super-crawl",
                title="super-crawl",
                text="Zero-login social and web intelligence engine",
            )
        ]
    )
    res = runner.invoke(app, ["archive-search", "intelligence", "--format", "json"])
    assert res.exit_code == 0
    parsed = json.loads(res.stdout)
    assert parsed["ok"] is True
    assert parsed["items"][0]["title"] == "super-crawl"


async def test_mcp_server_registers_all_16_tools() -> None:
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    expected = {
        "super_crawl_fetch",
        "super_crawl_fetch_batch",
        "super_crawl_comments",
        "super_crawl_profile",
        "super_crawl_search",
        "super_crawl_research",
        "super_crawl_watchlist_manage",
        "super_crawl_watchlist_run",
        "super_crawl_map",
        "super_crawl_crawl",
        "super_crawl_extract",
        "super_crawl_feed",
        "super_crawl_osint",
        "super_crawl_archive_search",
        "super_crawl_health",
        "super_crawl_status",
    }
    assert expected.issubset(names)
