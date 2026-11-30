"""Tests for Typer CLI (pure JSON stdout + commands) and 16-tool MCPServer registration."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from omnisift.cli import app
from omnisift.mcp_server import mcp
from omnisift.models import IntelItem, Platform

runner = CliRunner()


def test_cli_doctor_outputs_clean_json_without_warnings() -> None:
    res = runner.invoke(app, ["doctor"])
    assert res.exit_code == 0
    # Must parse strictly from stdout with zero warning preamble
    data = json.loads(res.stdout)
    assert data["omnisift_version"] == "0.5.0rc3"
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
        assert "omnisift" in cfg_res.stdout


def test_cli_archive_search(tmp_path: Path, monkeypatch: object) -> None:
    from omnisift.cache import CacheStore

    monkeypatch.setenv("OMNISIFT_HOME", str(tmp_path))  # type: ignore[attr-defined]
    store = CacheStore(tmp_path / "cache.db")
    store.index_items(
        [
            IntelItem(
                platform=Platform.GITHUB,
                url="https://github.com/DrStrangeVN/omnisift",
                title="omnisift",
                text="Zero-login social and web intelligence engine",
            )
        ]
    )
    res = runner.invoke(app, ["archive-search", "intelligence", "--format", "json"])
    assert res.exit_code == 0
    parsed = json.loads(res.stdout)
    assert parsed["ok"] is True
    assert parsed["items"][0]["title"] == "omnisift"


async def test_mcp_server_registers_all_16_tools() -> None:
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    expected = {
        "omnisift_fetch",
        "omnisift_fetch_batch",
        "omnisift_comments",
        "omnisift_profile",
        "omnisift_search",
        "omnisift_research",
        "omnisift_watchlist_manage",
        "omnisift_watchlist_run",
        "omnisift_map",
        "omnisift_crawl",
        "omnisift_extract",
        "omnisift_feed",
        "omnisift_osint",
        "omnisift_archive_search",
        "omnisift_health",
        "omnisift_status",
    }
    assert expected.issubset(names)
