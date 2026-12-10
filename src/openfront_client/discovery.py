"""Cluster discovery + routing. Mirrors src/client/ClientEnv.ts,
src/client/ServerList.ts (runtime) and packages/shared/src/ServerList.ts
(pure pick/match logic).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

import asyncio
import json as _json
import os
import urllib.error
import urllib.request

from .util import simple_hash, version_matches

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
DEFAULT_API_BASE = "https://api.openfront.io"
DEFAULT_CLUSTER_URL = "https://api.openfront.io/cluster.json?site=openfront.io"


@dataclass
class ServerEntry:
    host: str
    num_workers: int
    version: str
    state: str  # open|draining|fenced


@dataclass
class Cluster:
    latest: str | None
    servers: dict  # letter -> ServerEntry
    raw: dict = field(repr=False, default_factory=dict)


def parse_cluster(data: dict) -> Cluster:
    servers = {}
    for letter, e in (data.get("servers") or {}).items():
        servers[letter] = ServerEntry(
            host=e["host"], num_workers=int(e["numWorkers"]),
            version=e["version"], state=e["state"],
        )
    return Cluster(latest=data.get("latest"), servers=servers, raw=data)


def http_json_sync(method, url, headers=None, body=None, timeout=20.0):
    """JSON HTTP with selectable backend.

    Default stdlib urllib (verified 2026-12-10: httpx TLS/header fingerprint
    is Cloudflare-challenged on api.openfront.io, urllib + browser UA passes).
    Opt-in curl_cffi (OPENFRONT_HTTP_BACKEND=curl_cffi, pyproject extra
    `curl`) impersonates Chrome TLS/HTTP2 if urllib ever gets blocked.
    Returns (status, parsed_json_or_text).
    """
    headers = headers or {}
    backend = os.environ.get("OPENFRONT_HTTP_BACKEND", "urllib")
    if backend == "curl_cffi":
        try:
            from curl_cffi import requests as _creq
        except ImportError as e:
            raise RuntimeError(
                "OPENFRONT_HTTP_BACKEND=curl_cffi but curl_cffi is not installed; "
                "install with: pip install -e '.[curl]'") from e
        r = _creq.request(method, url, headers=headers, data=body,
                          timeout=timeout, impersonate="chrome")
        text = r.text
        try:
            return r.status_code, _json.loads(text)
        except Exception:
            return r.status_code, text
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
            try:
                return r.status, _json.loads(text)
            except Exception:
                return r.status, text
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _fetch_json_sync(url, timeout):
    status, data = http_json_sync("GET", url, headers={
        "User-Agent": BROWSER_UA, "Accept": "application/json"}, timeout=timeout)
    if status >= 400 or not isinstance(data, dict):
        raise RuntimeError(f"GET {url} -> {status}: {str(data)[:200]}")
    return data


async def fetch_cluster(url=DEFAULT_CLUSTER_URL, timeout=15.0) -> Cluster:
    data = await asyncio.to_thread(_fetch_json_sync, url, timeout)
    return parse_cluster(data)


def pick_server(cluster: Cluster, own_commit: str, rng: random.Random | None = None) -> str | None:
    """open (matching build) > draining (matching build) > None. Never fenced."""
    rng = rng or random
    open_, draining = [], []
    for letter, e in cluster.servers.items():
        if not version_matches(own_commit, e.version):
            continue
        if e.state == "open":
            open_.append(letter)
        elif e.state == "draining":
            draining.append(letter)
    cands = open_ or draining
    if not cands:
        return None
    return cands[rng.randrange(len(cands))]


@dataclass
class ResolvedGame:
    kind: str  # own|cross|unknown-letter
    host: str | None = None
    num_workers: int | None = None


def resolve_game_host(game_id: str, servers: dict, own_letter: str | None) -> ResolvedGame:
    if len(game_id) < 10:
        return ResolvedGame("own")
    if not servers:
        return ResolvedGame("own")
    letter = game_id[0]
    entry = servers.get(letter)
    if entry is None:
        return ResolvedGame("unknown-letter")
    if letter == own_letter:
        return ResolvedGame("own")
    return ResolvedGame("cross", host=entry.host, num_workers=entry.num_workers)


@dataclass
class Endpoint:
    """Resolved ws/http bases + worker count for one deployment."""
    ws_base: str   # e.g. wss://blue.falk3.openfront.io  or ws://localhost:9000
    http_base: str
    num_workers: int
    letter: str | None = None
    version: str | None = None

    def worker_path(self, game_id: str) -> str:
        return f"w{simple_hash(game_id) % self.num_workers}"

    def ws_url(self, game_id: str) -> str:
        return f"{self.ws_base}/{self.worker_path(game_id)}"

    def http_url(self, game_id: str, path: str) -> str:
        return f"{self.http_base}/{self.worker_path(game_id)}{path}"


def endpoint_for_game(game_id, cluster: Cluster | None, own_letter: str | None,
                      dev_base: str | None = None, dev_workers: int = 2) -> Endpoint:
    """Own/cross resolution like ClientEnv.gameWsBase/gameWorkerPath."""
    if dev_base:
        ws = dev_base.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        if ws.startswith("http"):
            ws = "ws://" + ws
        return Endpoint(ws_base=ws.rstrip("/"), http_base=dev_base.rstrip("/"),
                        num_workers=dev_workers)
    if cluster is None:
        raise ValueError("no cluster known and no --dev base: cannot route game")
    res = resolve_game_host(game_id, cluster.servers, own_letter)
    if res.kind == "cross":
        e = cluster.servers[game_id[0]]
        return Endpoint(f"wss://{res.host}", f"https://{res.host}",
                        res.num_workers, letter=game_id[0], version=e.version)
    # own: the picked server (new games/lobbies) — caller sets own_letter=picked
    if own_letter and own_letter in cluster.servers:
        e = cluster.servers[own_letter]
        return Endpoint(f"wss://{e.host}", f"https://{e.host}", e.num_workers,
                        letter=own_letter, version=e.version)
    raise ValueError(
        f"game {game_id!r} routes to own server but no picked server is known; "
        "fetch cluster.json first (pass --server letter or let discovery pick)"
    )


def endpoint_for_letter(cluster: Cluster, letter: str) -> Endpoint:
    e = cluster.servers[letter]
    return Endpoint(f"wss://{e.host}", f"https://{e.host}", e.num_workers,
                    letter=letter, version=e.version)


def picked_endpoint(cluster: Cluster, own_commit: str, rng=None) -> Endpoint:
    letter = pick_server(cluster, own_commit, rng)
    if letter is None:
        raise ValueError(
            f"no open/draining server matches build {own_commit!r} "
            f"(latest={cluster.latest!r}); refusing to guess across schema commits"
        )
    e = cluster.servers[letter]
    return Endpoint(f"wss://{e.host}", f"https://{e.host}", e.num_workers,
                    letter=letter, version=e.version)
