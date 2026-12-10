"""Turnstile token provider backed by cfsolve (https://github.com/chris124567/cfsolve).

Verified against the cfsolve repo (MIT): it is a Rust library + CLI binary
`challenge`, NOT an HTTP service and NOT a Python package. Interface (README):

    challenge --page <url> <outdir> --solve --fingerprint <profile.json> \
              [--sitekey <key> --blank-page] [--proxy <url>]

On success the token is printed to stdout; progress goes to stderr; outdir
holds request/response debug files and must be empty or not exist. Building
needs the pinned Rust toolchain (rust-toolchain.toml: 1.98.0) + CMake + a
C/C++ compiler + libclang + Git (BoringSSL patch in vendor/).

This module is isolated and optional: the core client works without it
(provider=manual/none, dev mode). Tokens are never logged.

WARNING: using automated Turnstile solving against production likely violates
Cloudflare's and the game operator's terms and can get accounts/IPs banned.
Use only where you have permission; the legit alternative is a user-supplied
token from your own browser session (--turnstile-provider manual).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

from .discovery import BROWSER_UA, http_json_sync

log = logging.getLogger("openfront_client.turnstile")


class CfsolveError(RuntimeError):
    pass


def find_binary(explicit=None, cfsolve_dir=None) -> str:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("CFSOLVE_BIN")
    if env:
        candidates.append(Path(env))
    d = cfsolve_dir or os.environ.get("CFSOLVE_DIR")
    if d:
        candidates.append(Path(d) / "target" / "release" / "challenge")
        candidates.append(Path(d) / "target" / "release" / "challenge.exe")
    default_dir = Path(__file__).resolve().parents[2] / "tmp" / "cfsolve"
    candidates.append(default_dir / "target" / "release" / "challenge")
    candidates.append(default_dir / "target" / "release" / "challenge.exe")
    which = shutil.which("challenge")
    if which:
        candidates.append(Path(which))
    for c in candidates:
        if c.exists():
            return str(c)
    raise CfsolveError(
        "cfsolve binary not found. Build it: clone https://github.com/chris124567/cfsolve, "
        "then `cargo build --release --bin challenge` (needs Rust per rust-toolchain.toml, "
        "CMake, C/C++ compiler, libclang, Git), or set CFSOLVE_BIN / --cfsolve-bin.")


def fetch_sitekey(origin: str, timeout=20.0) -> str:
    """Sitekey from the deployment's index.html BOOTSTRAP_CONFIG (the same
    value ClientEnv.turnstileSiteKey() reads in the browser). E.g. origin
    https://blue.falk3.openfront.io -> turnstileSiteKey: "0x4..."."""
    url = origin.rstrip("/") + "/"
    status, text = http_json_sync("GET", url, headers={
        "User-Agent": BROWSER_UA, "Accept": "text/html"}, timeout=timeout)
    if status >= 400 or not isinstance(text, str):
        raise CfsolveError(f"sitekey fetch GET {url} -> {status}")
    m = re.search(r"""turnstileSiteKey["']?\s*:\s*["']([^"']+)["']""", text)
    if not m:
        raise CfsolveError(f"turnstileSiteKey not found in BOOTSTRAP_CONFIG at {url}")
    return m.group(1)


class CfsolveProvider:
    def __init__(self, *, page_url="https://openfront.io", sitekey=None,
                 sitekey_origin=None, binary=None, cfsolve_dir=None, profile=None,
                 proxy=None, timeout=120.0):
        self.page_url = page_url
        self.sitekey_origin = sitekey_origin  # where BOOTSTRAP_CONFIG is fetched
        self.sitekey = sitekey  # resolved lazily (fetch from picked host)
        self.binary = binary
        self.cfsolve_dir = cfsolve_dir or os.environ.get("CFSOLVE_DIR")
        self.profile = profile
        self.proxy = proxy or os.environ.get("CFSOLVE_PROXY") or None
        self.timeout = timeout
        self._resolved_sitekey = sitekey

    def _profile_path(self) -> Path:
        if self.profile:
            return Path(self.profile)
        d = Path(self.cfsolve_dir) if self.cfsolve_dir else \
            Path(__file__).resolve().parents[2] / "tmp" / "cfsolve"
        p = d / "profiles" / "safari-26-ios.json"
        if not p.exists():
            raise CfsolveError(f"cfsolve profile not found: {p} (set --cfsolve-profile / CFSOLVE_DIR)")
        return p

    async def _sitekey(self) -> str:
        if self._resolved_sitekey:
            return self._resolved_sitekey
        origin = self.sitekey_origin or self.page_url
        # fetch from the picked game server (it serves BOOTSTRAP_CONFIG)
        self._resolved_sitekey = await asyncio.to_thread(fetch_sitekey, origin)
        log.info("turnstile sitekey from %s: %s...", origin, self._resolved_sitekey[:8])
        return self._resolved_sitekey

    async def get_token(self) -> str:
        binary = find_binary(self.binary, self.cfsolve_dir)
        profile = self._profile_path()
        sitekey = await self._sitekey()
        outdir = tempfile.mkdtemp(prefix="cfsolve-out-")
        prefix = [binary]
        if binary.endswith(".py"):  # test fakes / script installs
            import sys
            prefix = [sys.executable, binary]
        cmd = [*prefix, "--page", self.page_url, outdir,
               "--solve", "--fingerprint", str(profile),
               "--sitekey", sitekey, "--blank-page"]
        if self.proxy:
            cmd += ["--proxy", self.proxy]
        log.info("cfsolve: solving turnstile (page=%s sitekey=%s...)", self.page_url, sitekey[:8])
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
            except asyncio.TimeoutError:
                proc.kill()
                raise CfsolveError(f"cfsolve timed out after {self.timeout}s")
        except FileNotFoundError as e:
            raise CfsolveError(f"cfsolve binary not executable: {binary}: {e}") from e
        text = stdout.decode("utf-8", "replace").strip()
        if proc.returncode != 0:
            tail = stderr.decode("utf-8", "replace").strip().splitlines()[-5:]
            raise CfsolveError(
                f"cfsolve failed rc={proc.returncode}: {' | '.join(tail)[:400]} "
                f"(debug files in {outdir})")
        tokens = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not tokens:
            raise CfsolveError("cfsolve exited 0 but printed no token")
        token = tokens[-1]
        # token value itself is never logged
        log.info("cfsolve: token obtained (%d chars)", len(token))
        return token

    def as_refresh_callable(self):
        async def _refresh():
            return await self.get_token()
        return _refresh
