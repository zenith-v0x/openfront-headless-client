"""Python <-> Node engine sidecar bridge (newline JSON over stdio).

Spawns sidecar/main.ts under tsx with a generated tsconfig mapping
@openfront/* to the reference clone (OPENFRONT_REPO_DIR / --repo).
Restarts the sidecar on crash and replays init; queries have timeouts.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import PINNED_COMMIT

log = logging.getLogger("openfront_client.engine")


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_repo_dir(explicit=None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("OPENFRONT_REPO_DIR")
    if env:
        return Path(env)
    return project_root().parent / "OpenFrontIO"


def check_repo_commit(repo: Path) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=15)
        return out.stdout.strip() or None
    except Exception:
        return None



_RESOURCES_NEEDED = ["QuickChat.json", "tribeNameThemes.json"]


def prepare_resources(repo: Path) -> Path:
    """Materialize the resources/*.json files the engine imports.

    Full clones have them under resources/; sparse+=(src+packages) clones do
    not. Copy from the repo when present, else extract via `git cat-file`
    (reads the object store only; never touches the clone's working tree),
    else fall back to the copies committed under tools/vecgen/resources/.
    """
    root = project_root()
    dest = root / "sidecar" / "resources"
    dest.mkdir(parents=True, exist_ok=True)
    for name in _RESOURCES_NEEDED:
        target = dest / name
        src = repo / "resources" / name
        if src.exists():
            shutil.copyfile(src, target)
            continue
        if target.exists():
            continue
        try:
            data = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "-p", f"HEAD:resources/{name}"],
                capture_output=True, timeout=60, check=True).stdout
            target.write_bytes(data)
            continue
        except Exception:
            pass
        fallback = root / "tools" / "vecgen" / "resources" / name
        if fallback.exists():
            shutil.copyfile(fallback, target)
    return dest


class EngineBridge:
    def __init__(self, repo_dir=None, cdn_base=None, cache_dir=None, node_cmd=None):
        self.repo = default_repo_dir(repo_dir)
        self.cdn_base = cdn_base
        self.cache_dir = Path(cache_dir or (Path.home() / ".cache" / "openfront-client"))
        self.node_cmd = node_cmd
        self.proc: asyncio.subprocess.Process | None = None
        self._reader_task = None
        self._pending: dict[str, asyncio.Future] = {}
        self._seq = 0
        self._stderr_task = None
        self.ready = False
        self.initialized = False
        self._init_args = None
        self._lock = asyncio.Lock()

    def _ensure_bundle(self) -> Path:
        root = project_root()
        dist = root / "sidecar" / "dist" / "main.mjs"
        marker = root / "sidecar" / "dist" / ".repo-commit"
        commit = check_repo_commit(self.repo) or "unknown"
        stale = not dist.exists() or not marker.exists() or marker.read_text().strip() != commit
        if not stale:
            try:
                stale = dist.stat().st_mtime < (root / "sidecar" / "main.ts").stat().st_mtime
            except FileNotFoundError:
                stale = True
        if stale:
            build = root / "sidecar" / "build.mjs"
            node = self.node_cmd or shutil.which("node")
            env = dict(os.environ, OPENFRONT_REPO_DIR=str(self.repo))
            log.info("building engine sidecar bundle from %s ...", self.repo)
            r = subprocess.run([node, str(build)], env=env, capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise RuntimeError(
                    f"sidecar bundle build failed (is esbuild installed? run scripts/setup_sidecar.ps1):\n"
                    f"{r.stderr[-1500:]}")
            dist.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(commit)
        return dist

    # -- lifecycle --
    async def start(self):
        commit = check_repo_commit(self.repo)
        if commit and commit != PINNED_COMMIT:
            log.warning("engine repo commit %s != pinned %s; sidecar engine behavior may drift",
                        commit, PINNED_COMMIT)
        if not (self.repo / "packages" / "engine" / "src" / "GameRunner.ts").exists():
            raise RuntimeError(f"OpenFrontIO repo not found at {self.repo} (set --repo / OPENFRONT_REPO_DIR)")
        # Bundle with esbuild at ES2020 (see sidecar/build.mjs header: native
        # class-field emit order crashes NationNukeBehavior under tsx).
        prepare_resources(self.repo)
        bundle = self._ensure_bundle()
        node = self.node_cmd or shutil.which("node")
        if not node:
            raise RuntimeError("node not found on PATH (engine sidecar needs Node >= 20)")
        cmd = [node, str(bundle)]
        env = dict(os.environ)
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=str(project_root() / "sidecar"), env=env,
            limit=2**25)  # tick summaries (all players) exceed the 64KB default line limit
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        log.info("engine sidecar pid=%s repo=%s cmd=%s", self.proc.pid, self.repo, " ".join(cmd[:2]))

    async def _drain_stderr(self):
        assert self.proc and self.proc.stderr
        async for raw in self.proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                log.warning("sidecar: %s", line[:500])

    async def _read_loop(self):
        assert self.proc and self.proc.stdout
        try:
            async for raw in self.proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    log.warning("sidecar non-json stdout: %s", line[:200])
                    continue
                mid = msg.get("id")
                if msg.get("type") == "ready":
                    self.ready = True
                    continue
                if mid and mid in self._pending:
                    fut = self._pending.pop(mid)
                    if not fut.done():
                        fut.set_result(msg)
                else:
                    # unsolicited error lines
                    if msg.get("type") == "error":
                        log.error("sidecar error: %s", str(msg.get("error"))[:500])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("sidecar reader ended: %s", e)

    async def _call(self, payload, timeout=60.0):
        if not self.proc or self.proc.returncode is not None:
            raise RuntimeError("sidecar not running")
        self._seq += 1
        mid = f"m{self._seq}"
        payload = {**payload, "id": mid}
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        assert self.proc.stdin
        self.proc.stdin.write((json.dumps(payload) + "\n").encode())
        await self.proc.stdin.drain()
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(mid, None)
            raise

    async def init(self, game_start_info, client_id, timeout=180.0):
        self._init_args = (game_start_info, client_id)
        res = await self._call({
            "cmd": "init", "gameStartInfo": game_start_info, "clientID": client_id,
            "repoDir": str(self.repo), "cacheDir": str(self.cache_dir),
            "cdnBase": self.cdn_base,
        }, timeout=timeout)
        if res.get("type") == "init_error":
            raise RuntimeError(f"engine init failed: {res.get('error')}")
        self.initialized = True
        return res

    async def turn(self, turn, timeout=30.0):
        return await self._call({"cmd": "turn", "turn": turn}, timeout=timeout)

    async def query(self, kind, timeout=20.0, **kw):
        res = await self._call({"cmd": "query", "kind": kind, **kw}, timeout=timeout)
        if res.get("error"):
            raise RuntimeError(f"query {kind} failed: {res['error']}")
        return res.get("result")

    async def restart(self):
        log.warning("restarting engine sidecar")
        await self.stop()
        await self.start()
        # wait briefly for ready
        for _ in range(50):
            if self.ready:
                break
            await asyncio.sleep(0.1)
        if self._init_args:
            gsi, cid = self._init_args
            return await self.init(gsi, cid)
        return None

    async def stop(self):
        if self.proc and self.proc.returncode is None:
            try:
                assert self.proc.stdin
                self.proc.stdin.write(b'{"cmd":"shutdown"}\n')
                await self.proc.stdin.drain()
                self.proc.stdin.close()
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.ready = False
        self.initialized = False
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()
