"""Game HTTP API (Worker.ts): create_game / exists / game info / listing.

Routes (worker-mounted): POST /wN/api/create_game (Bearer JWT, rate-limited
2min prod / 5s dev), GET /wN/api/game/:id/exists, GET /wN/api/game/:id,
POST /wN/api/game/:id/listing.
"""
from __future__ import annotations

import asyncio
import json as _json

from .discovery import BROWSER_UA, Endpoint, http_json_sync


class ApiError(RuntimeError):
    pass


def _request_sync(method, url, token, json_body, timeout):
    # stdlib urllib default (httpx is Cloudflare-challenged in prod, verified);
    # OPENFRONT_HTTP_BACKEND=curl_cffi opts into curl_cffi impersonation.
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if json_body is not None:
        data = _json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, parsed = http_json_sync(method, url, headers=headers, body=data, timeout=timeout)
    if status >= 400:
        raise ApiError(f"{method} {url} -> {status}: {str(parsed)[:300]}")
    return parsed if isinstance(parsed, dict) else {"value": parsed}


async def _request(method, url, token=None, json_body=None, timeout=20.0):
    return await asyncio.to_thread(_request_sync, method, url, token, json_body, timeout)


async def create_game(endpoint: Endpoint, token: str, config: dict | None = None) -> dict:
    """{} = private default. Returns {...gameInfo, workerIndex, workerPath}."""
    # workerPath for a fresh id is chosen by the server; the route itself is
    # not worker-specific in dev (any worker mints its id), and vite/nginx
    # spread the call. Use w0 path as the transport hint.
    url = f"{endpoint.http_base}/w0/api/create_game"
    return await _request("POST", url, token=token, json_body=config or {})


async def game_exists(endpoint: Endpoint, game_id: str) -> bool:
    """Try the routed worker first, then w0 (ids hash to their worker)."""
    for ep_url in (endpoint.http_url(game_id, f"/api/game/{game_id}/exists"),
                   f"{endpoint.http_base}/w0/api/game/{game_id}/exists"):
        try:
            data = await _request("GET", ep_url)
            return bool(data.get("exists"))
        except Exception:
            continue
    return False


async def get_game_info(endpoint: Endpoint, game_id: str) -> dict:
    try:
        return await _request("GET", endpoint.http_url(game_id, f"/api/game/{game_id}"))
    except Exception:
        return await _request("GET", f"{endpoint.http_base}/w0/api/game/{game_id}")


async def set_listing(endpoint: Endpoint, game_id: str, token: str, listed: bool, **kw) -> dict:
    body = {"listed": listed, **kw}
    return await _request(
        "POST", endpoint.http_url(game_id, f"/api/game/{game_id}/listing"),
        token=token, json_body=body)
