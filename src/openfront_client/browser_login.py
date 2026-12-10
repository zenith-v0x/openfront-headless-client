"""Interactive browser login via patchright (optional dependency).

Verified against patchright-python (Apache-2.0, drop-in Playwright):
`from patchright.sync_api import sync_playwright`, chromium launch via
`p.chromium.launch_persistent_context(user_data_dir=..., channel="chrome",
headless=False, no_viewport=True)` for real installed Chrome, bundled
Chromium via the same call without `channel`, installed with
`patchright install chromium`. Chromium-based only.

Flow: open the real site headed, wait for the user to log in (polls
`POST {api}/auth/refresh` with credentials — the exact call Auth.ts makes —
and also stops when the user presses Enter in this terminal), then capture
cookies + localStorage (`player_persistent_id`) and hand them to the same
session store as `import-cookies`. Secrets are never printed (masked).

`headless=True` exists ONLY as a testing smoke path (a headed window is the
real flow; OAuth logins generally cannot complete headless).
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .session_import import ParsedSession, resolve_and_store

log = logging.getLogger("openfront_client.login")


class BrowserLoginError(RuntimeError):
    pass


def _default_factory():
    try:
        from patchright.sync_api import sync_playwright
    except ImportError as e:
        raise BrowserLoginError(
            "patchright is not installed. Install the optional browser extra: "
            "pip install -e '.[browser]'  (then, for bundled Chromium: patchright install chromium)") from e
    return sync_playwright


def _install_chromium() -> bool:
    exe = shutil.which("patchright")
    cmd = [exe, "install", "chromium"] if exe else [sys.executable, "-m", "patchright", "install", "chromium"]
    log.info("installing bundled Chromium via: %s", " ".join(cmd))
    try:
        r = subprocess.run(cmd, timeout=900, capture_output=True, text=True)
        return r.returncode == 0
    except Exception as e:
        log.warning("patchright install chromium failed: %s", e)
        return False


_REFRESH_JS = """async (api) => {
  try {
    const r = await fetch(api + '/auth/refresh', {method: 'POST', credentials: 'include'});
    if (!r.ok) return null;
    const j = await r.json();
    return (j && j.jwt) || null;
  } catch (e) { return null; }
}"""


def run_login_sync(*, site="openfront.io", api_base="https://api.openfront.io",
                   state_path=None, browser_mode="auto", timeout_s=300.0,
                   headless=False, playwright_factory=None,
                   done_event: threading.Event | None = None,
                   poll_s: float = 2.0) -> dict:
    factory = playwright_factory or _default_factory()
    if done_event is None:
        done_event = threading.Event()
        if sys.stdin is not None and sys.stdin.isatty():
            threading.Thread(target=_wait_for_enter, args=(done_event,), daemon=True).start()
    page_url = f"https://{site}/" if site != "localhost" else "http://localhost:9000/"
    deadline = time.time() + timeout_s
    detected_jwt = None
    timed_out = True
    browser_used = None
    cookies: list = []
    local_storage: dict = {}

    with factory() as p:
        ctx, browser_used = _launch(p, browser_mode, headless)
        try:
            page = ctx.new_page()
            try:
                page.goto(page_url, timeout=60000)
            except Exception as e:
                log.warning("navigation to %s reported: %s (continuing; page may still load)",
                            page_url, str(e)[:200])
            print("Browser opened. Log in there with YOUR account, then press Enter here. "
                  "Note: the site also issues a guest session automatically, so detection may "
                  "complete before you log in — log in FIRST if you want your account JWT.", flush=True)
            while time.time() < deadline:
                try:
                    jwt = page.evaluate(_REFRESH_JS, api_base)
                except Exception:
                    jwt = None
                if jwt:
                    detected_jwt = str(jwt)
                    timed_out = False
                    # NB: /auth/refresh also mints a GUEST jwt when nobody is
                    # signed in (verified against prod). For an ACCOUNT session
                    # the user should log in first; Enter-ended and
                    # detection-ended captures are both reported as-is.
                    log.info("usable JWT detected via /auth/refresh (guest or account)")
                    break
                if done_event.is_set():
                    timed_out = False
                    break
                time.sleep(poll_s)
            try:
                cookies = ctx.cookies() or []
            except Exception:
                cookies = []
            try:
                local_storage = page.evaluate(
                    "() => { const o = {}; for (let i = 0; i < localStorage.length; i++) "
                    "{ const k = localStorage.key(i); o[k] = localStorage.getItem(k); } return o; }") or {}
            except Exception:
                local_storage = {}
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    parsed = ParsedSession(
        format=f"browser:{browser_used}",
        cookies=[{"name": c.get("name"), "value": c.get("value"),
                  "domain": c.get("domain") or "", "path": c.get("path") or "/"}
                 for c in cookies if c.get("name") is not None],
        local_storage={str(k): str(v) for k, v in dict(local_storage).items()},
        jwt_candidates=[detected_jwt] if detected_jwt else [],
    )
    summary = resolve_and_store(parsed, api_base=api_base, state_path=state_path)
    summary["browser_used"] = browser_used
    summary["login_detected"] = detected_jwt is not None
    summary["timed_out"] = timed_out
    summary["headless"] = headless
    return summary


def _wait_for_enter(event: threading.Event):
    try:
        sys.stdin.readline()
    except Exception:
        pass
    event.set()


def _launch(p, browser_mode: str, headless: bool):
    attempts = []
    if browser_mode in ("auto", "chrome"):
        attempts.append(("chrome", {"channel": "chrome"}))
    if browser_mode in ("auto", "chromium"):
        attempts.append(("chromium", {}))
    if browser_mode == "chrome":
        attempts = [a for a in attempts if a[0] == "chrome"]
    last_err: Exception | None = None
    installed_once = False
    for name, extra in attempts:
        for _try in range(2):
            user_data_dir = tempfile.mkdtemp(prefix="openfront-login-")
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir, headless=headless,
                    no_viewport=True, **extra)
                log.info("launched browser via %s (headless=%s)", name, headless)
                return ctx, name
            except Exception as e:
                last_err = e
                msg = str(e)
                if (name == "chromium" and not installed_once
                        and ("Executable doesn't exist" in msg or "Please run" in msg
                             or "patchright install" in msg)):
                    installed_once = True
                    if _install_chromium():
                        continue
                break
    raise BrowserLoginError(
        f"could not launch a browser (mode={browser_mode}): {str(last_err)[:300]}. "
        "On a machine with Google Chrome installed, --browser chrome/auto should work; "
        "otherwise run: patchright install chromium")


async def run_login(**kw) -> dict:
    return await asyncio.to_thread(run_login_sync, **kw)
