from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from super_crawl.captcha.providers import solve
from super_crawl.captcha.store import CheckpointStore
from super_crawl.config import OmniConfig


def test_budget_reservation_is_persistent_and_atomic(tmp_path: Path):
    a = CheckpointStore(OmniConfig(home_dir=tmp_path, captcha_daily_budget_usd=0.01))
    b = CheckpointStore(a.config)
    assert a.reserve("job1", 0.006)
    assert not b.reserve("job2", 0.006)
    assert b.reserve("job2", 0.004)
    assert not a.reserve("job1", 0.001)


def test_checkpoint_binding_expiry_and_permissions(tmp_path: Path):
    s = CheckpointStore(OmniConfig(home_dir=tmp_path))
    token, state = s.create("comments", "video", True)
    assert s.load(token, "comments", "video", True)["id"] == state["id"]
    with pytest.raises(ValueError):
        s.load(token, "comments", "other-video", True)
    with pytest.raises(ValueError):
        s.load(token, "comments", "video", False)
    state["expires"] = 0
    s.save(state)
    with pytest.raises(ValueError):
        s.load(token, "comments", "video", True)
    assert s.path.stat().st_mode & 0o077 == 0


async def test_sadcaptcha_schema_timeout_and_key_not_in_error():
    async def handler(request):
        assert request.url.params["licenseKey"] == "private-key"
        assert json.loads(request.content)["puzzleImageB64"] == "bg"
        return httpx.Response(200, json={"slideXProportion": 0.25})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await solve(
            "sadcaptcha", "private-key", {"type": "puzzle", "images": ["bg", "piece"]}, client
        )
    assert result == {"proportion": 0.25}

    async def rejected(request):
        return httpx.Response(403, text="private-key")

    async with httpx.AsyncClient(transport=httpx.MockTransport(rejected)) as client:
        with pytest.raises(ValueError, match="provider_http_403") as exc:
            await solve(
                "sadcaptcha", "private-key", {"type": "puzzle", "images": ["bg", "piece"]}, client
            )
    assert "private-key" not in str(exc.value)


async def test_invalid_provider_coordinates_are_rejected():
    async def handler(request):
        return httpx.Response(200, json={"slideXProportion": -1})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="invalid_solution"):
            await solve("sadcaptcha", "key", {"type": "puzzle", "images": ["bg", "piece"]}, client)


async def test_provider_timeout_does_not_resubmit_task():
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/createTask":
            return httpx.Response(200, json={"errorId": 0, "taskId": 123})
        await asyncio.sleep(0.1)
        return httpx.Response(200, json={"status": "processing", "errorId": 0})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.03):
                await solve("2captcha", "key", {"type": "puzzle", "screenshot": "image"}, client)
    assert calls.count("/createTask") == 1


def test_secret_config_is_excluded(tmp_path: Path, monkeypatch):
    from super_crawl.config import load_config

    monkeypatch.setenv("OMNISIFT_HOME", str(tmp_path))
    monkeypatch.setenv("OMNISIFT_SADCAPTCHA_API_KEY", "private-key")
    config = load_config()
    assert config.sadcaptcha_api_key == "private-key"
    assert "private-key" not in repr(config)
    assert "private-key" not in config.model_dump_json()


async def test_manager_verifies_browser_acceptance_before_counting(tmp_path, monkeypatch):
    from super_crawl.captcha import manager

    config = OmniConfig(
        home_dir=tmp_path,
        captcha_mode="auto",
        captcha_primary="sadcaptcha",
        captcha_allow_paid=True,
        sadcaptcha_api_key="private-key",
    )
    store = CheckpointStore(config)
    _, state = store.create("comments", "video", False)
    state["target_id"] = "exact-target"

    class FakeBrowser:
        def __init__(self, endpoint, target):
            assert target == "exact-target"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        detect = AsyncMock(side_effect=[{"captcha": True}, {"captcha": False, "login": False}])
        capture = AsyncMock(return_value={"type": "puzzle"})
        apply = AsyncMock()

    monkeypatch.setattr(manager, "BrowserExecutor", FakeBrowser)
    monkeypatch.setattr(manager, "solve", AsyncMock(return_value={"proportion": 0.4}))
    monkeypatch.setattr(manager.asyncio, "sleep", AsyncMock())
    assert await manager.recover(config, state, store) == "cleared"
    assert state["captcha_attempts"] == 1
    assert state["captcha_verified"] == 1


async def test_no_provider_call_without_key_or_budget(tmp_path, monkeypatch):
    from super_crawl.captcha import manager

    config = OmniConfig(
        home_dir=tmp_path,
        captcha_mode="auto",
        captcha_primary="sadcaptcha",
        captcha_allow_paid=True,
    )
    store = CheckpointStore(config)
    _, state = store.create("comments", "video", False)
    solver = AsyncMock()
    monkeypatch.setattr(manager, "solve", solver)
    assert await manager.recover(config, state, store) == "captcha_key_missing"
    solver.assert_not_awaited()


def test_setup_saves_key_without_echo_or_permissions_leak(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from super_crawl.cli import app

    monkeypatch.setenv("OMNISIFT_HOME", str(tmp_path))
    result = CliRunner().invoke(
        app, ["captcha-setup", "--provider", "sadcaptcha"], input="secret-for-test\n"
    )
    assert result.exit_code == 0
    assert "secret-for-test" not in result.stdout
    path = tmp_path / "config.json"
    assert path.stat().st_mode & 0o077 == 0
    assert json.loads(path.read_text())["captcha_mode"] == "auto"


async def test_completed_response_capture_retains_body():
    from super_crawl.captcha.capture import NetworkCapture

    capture = NetworkCapture(None)
    capture.cdp = AsyncMock()
    capture.cdp.send.return_value = {"body": '{"comments":[],"has_more":0}', "base64Encoded": False}
    capture.received(
        {
            "requestId": "r1",
            "response": {
                "url": "https://www.tiktok.com/api/comment/list/?cursor=20",
                "status": 200,
            },
        }
    )
    assert not capture.entries
    capture.finished({"requestId": "r1"})
    await asyncio.gather(*capture.tasks)
    assert capture.entries[0]["body"]["has_more"] == 0


def test_free_setup_requires_no_key_and_disables_paid(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from super_crawl.cli import app

    monkeypatch.setenv("OMNISIFT_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps({"sadcaptcha_api_key": "existing-key", "captcha_allow_paid": True})
    )
    result = CliRunner().invoke(app, ["captcha-setup", "--provider", "local"])
    assert result.exit_code == 0
    saved = json.loads((tmp_path / "config.json").read_text())
    assert saved["captcha_primary"] == "local"
    assert saved["captcha_fallback"] == "none"
    assert not saved["captcha_allow_paid"]
    assert saved["sadcaptcha_api_key"] == "existing-key"
    assert "API key:" not in result.stdout


async def test_free_mode_never_falls_back_to_paid_even_with_existing_key(tmp_path, monkeypatch):
    from super_crawl.captcha import manager

    config = OmniConfig(
        home_dir=tmp_path,
        captcha_mode="auto",
        captcha_primary="local",
        captcha_fallback="sadcaptcha",
        sadcaptcha_api_key="existing-key",
    )
    store = CheckpointStore(config)
    _, state = store.create("comments", "video", False)
    state["target_id"] = "target"

    class Browser:
        def __init__(self, *_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        detect = AsyncMock(return_value={"captcha": True})
        capture = AsyncMock(return_value={"type": "puzzle"})

    monkeypatch.setattr(manager, "BrowserExecutor", Browser)
    solver = AsyncMock(side_effect=ValueError("local_low_confidence"))
    monkeypatch.setattr(manager, "solve", solver)
    assert await manager.recover(config, state, store) == "local_low_confidence"
    assert [call.args[0] for call in solver.await_args_list] == ["local"]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM charges").fetchone()[0] == 0


def test_local_recognizer_actual_image_match_without_network():
    import base64
    import io

    pytest.importorskip("ddddocr")
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    from super_crawl.captcha.local import solve_puzzle

    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, size=(120, 300, 3), dtype=np.uint8)
    bg = Image.fromarray(pixels)
    piece = bg.crop((170, 40, 214, 72))

    def encoded(im):
        buffer = io.BytesIO()
        im.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode()

    result = solve_puzzle({"type": "puzzle", "images": [encoded(bg), encoded(piece)]})
    assert abs(result["local_gap_proportion"] - 192 / 300) < 0.01
    assert result["confidence"] > 0.99
