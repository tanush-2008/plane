# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from __future__ import annotations

import asyncio
from typing import Any

import requests

from config import DISCORD_INTERNAL_TOKEN, PLANE_API_URL

REQUEST_TIMEOUT_SECONDS = 15


def _sync_plane_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    if not PLANE_API_URL:
        return 503, {"error": "PLANE_API_URL is not configured."}
    if not DISCORD_INTERNAL_TOKEN:
        return 503, {"error": "DISCORD_INTERNAL_TOKEN is not configured."}

    url = f"{PLANE_API_URL}{path}"
    headers = {
        "Content-Type": "application/json",
        "X-Internal-Token": DISCORD_INTERNAL_TOKEN,
    }
    try:
        response = requests.request(
            method=method.upper(),
            url=url,
            json=payload,
            params=params,
            headers=headers,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {"error": response.text[:300]}
        return response.status_code, data if isinstance(data, dict) else {"data": data}
    except requests.RequestException as exc:
        return 502, {"error": f"Failed to reach Plane API: {exc}"}


async def plane_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    return await asyncio.to_thread(_sync_plane_request, method, path, payload, params)
