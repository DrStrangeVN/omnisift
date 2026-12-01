"""Image-only providers; browser acceptance is verified separately by the manager."""

from __future__ import annotations

import asyncio
import math

import httpx


def number(value, low: float, high: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise ValueError("invalid_solution")
    return float(value)


async def _post(client: httpx.AsyncClient, url: str, body: dict, params=None) -> dict:
    try:
        response = await client.post(url, json=body, params=params, timeout=20)
    except httpx.HTTPError:
        raise ValueError("provider_network_error") from None
    if response.status_code != 200:
        raise ValueError(f"provider_http_{response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise ValueError("provider_invalid_json") from None
    if not isinstance(data, dict):
        raise ValueError("provider_invalid_schema")
    return data


async def solve(provider: str, key: str, challenge: dict, client: httpx.AsyncClient) -> dict:
    kind = challenge["type"]
    if provider == "local":
        from super_crawl.captcha.local import solve_puzzle

        return await asyncio.to_thread(solve_puzzle, challenge)
    if provider == "sadcaptcha":
        images = challenge["images"]
        if kind == "puzzle":
            body = {"puzzleImageB64": images[0], "pieceImageB64": images[1]}
        elif kind == "rotate":
            body = {"outerImageB64": images[0], "innerImageB64": images[1]}
        else:
            raise ValueError("unsupported_challenge")
        data = await _post(
            client, f"https://www.sadcaptcha.com/api/v1/{kind}", body, {"licenseKey": key}
        )
        if kind == "rotate":
            return {"angle": number(data.get("angle"), 0, 360)}
        return {"proportion": number(data.get("slideXProportion"), 0, 1)}
    if provider != "2captcha" or kind != "puzzle":
        raise ValueError("unsupported_challenge")
    task = {
        "type": "CoordinatesTask",
        "body": challenge["screenshot"],
        "comment": "Click the centre of the gap where the puzzle piece fits. One click only.",
        "minClicks": 1,
        "maxClicks": 1,
    }
    created = await _post(
        client, "https://api.2captcha.com/createTask", {"clientKey": key, "task": task}
    )
    if created.get("errorId") or not created.get("taskId"):
        raise ValueError("provider_task_rejected")
    while True:
        result = await _post(
            client,
            "https://api.2captcha.com/getTaskResult",
            {"clientKey": key, "taskId": created["taskId"]},
        )
        if result.get("errorId"):
            raise ValueError("provider_task_failed")
        if result.get("status") == "ready":
            coordinates = (result.get("solution") or {}).get("coordinates")
            if (
                not isinstance(coordinates, list)
                or len(coordinates) != 1
                or not isinstance(coordinates[0], dict)
            ):
                raise ValueError("invalid_solution")
            return {"gap_x": number(coordinates[0].get("x"), 0, challenge["screenshot_width"])}
        if result.get("status") != "processing":
            raise ValueError("provider_invalid_status")
        await asyncio.sleep(5)
