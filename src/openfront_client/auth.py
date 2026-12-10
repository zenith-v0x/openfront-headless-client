"""Token handling and the local session store.

Mirrors Auth.ts getPlayToken precedence (account JWT if signed in, else
persistentID). Verified against the clone (src/client/Auth.ts, docs/Auth.md):
- JWT: short-lived (15 min), **in-memory only** in the browser; obtained from
  `POST {apiBase}/auth/refresh` with `credentials: include`, i.e. backed by a
  long-lived (30-day) **HttpOnly refresh cookie** set by the API, rotated on
  each exchange. The cookie name is server-side (closed-source API), but the
  `Set-Cookie` on a live refresh names it `refreshToken` (verified against
  prod 2026-12-10). Refresh also mints a **guest** JWT+cookie with no prior
  login (the browser's guest flow) — verified live; an account login simply
  makes the same cookie account-bound instead.
- localStorage key `player_persistent_id` holds the guest persistent ID.

So "login" for this client = capture the refresh cookies (+ optionally a
fresh JWT) from the user's own browser session and refresh on demand:
`POST /auth/refresh` with the stored cookies returns `{jwt, expiresIn}` and
a rotated refresh cookie, which we store back. Nothing is forged: every JWT
comes from the API or from the user's own browser. This module never logs
token/cookie values (mask only).

State file (default ~/.cache/openfront-client/state.json, override
--state / OPENFRONT_CLIENT_STATE) keys: persistentID, jwt, jwt_exp,
cookies: [{name, value, domain, path}].
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class AuthError(RuntimeError):
    pass


def default_state_path() -> Path:
    base = os.environ.get("OPENFRONT_CLIENT_STATE") or str(
        Path.home() / ".cache" / "openfront-client" / "state.json"
    )
    return Path(base)


def read_state(state_path: Path | None = None) -> dict:
    p = Path(state_path) if state_path else default_state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_state(state: dict, state_path: Path | None = None) -> Path:
    p = Path(state_path) if state_path else default_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def store_session(*, jwt=None, cookies=None, persistent_id=None,
                  state_path: Path | None = None) -> Path:
    """Merge a captured session into the state file. Values are stored raw
    (needed for auth) but never returned/logged by callers except masked."""
    state = read_state(state_path)
    if persistent_id and is_uuid(str(persistent_id)):
        state["persistentID"] = str(persistent_id)
        state["player_persistent_id"] = str(persistent_id)
    if cookies is not None:
        state["cookies"] = [
            {"name": c.get("name"), "value": c.get("value"),
             "domain": c.get("domain") or "", "path": c.get("path") or "/"}
            for c in cookies if c.get("name") is not None and c.get("value") is not None
        ]
    if jwt:
        exp = jwt_exp(jwt)
        state["jwt"] = jwt
        if exp:
            state["jwt_exp"] = exp
        else:
            state.pop("jwt_exp", None)
    return write_state(state, state_path)


def load_persistent_id(state_path: Path | None = None) -> str:
    state = read_state(state_path)
    for key in ("persistentID", "player_persistent_id"):
        pid = state.get(key)
        if pid and is_uuid(str(pid)):
            return str(pid)
    pid = str(uuid.uuid4())
    state["persistentID"] = pid
    state["player_persistent_id"] = pid
    write_state(state, state_path)
    return pid


def is_uuid(v: str) -> bool:
    try:
        uuid.UUID(v)
        return True
    except Exception:
        return False


def looks_like_jwt(v: str) -> bool:
    parts = str(v).split(".")
    return len(parts) == 3 and all(parts)


def jwt_payload(token: str) -> dict | None:
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg))
    except Exception:
        return None


def jwt_exp(token: str) -> int | None:
    payload = jwt_payload(token) or {}
    exp = payload.get("exp")
    return int(exp) if isinstance(exp, (int, float)) else None


def stored_jwt(state_path: Path | None = None, buffer_s: int = 30) -> str | None:
    state = read_state(state_path)
    tok = state.get("jwt")
    if not tok or not looks_like_jwt(str(tok)):
        return None
    exp = state.get("jwt_exp") or jwt_exp(str(tok))
    if exp and time.time() >= int(exp) - buffer_s:
        return None
    return str(tok)


def stored_cookies(state_path: Path | None = None) -> list:
    return read_state(state_path).get("cookies") or []


def mask_secret(v, keep_head=6, keep_tail=4) -> str:
    s = str(v or "")
    if len(s) <= keep_head + keep_tail:
        return f"<{len(s)} chars>"
    return f"{s[:keep_head]}…{s[-keep_tail:]} ({len(s)} chars)"


def _parse_set_cookie(header: str) -> dict | None:
    parts = [p.strip() for p in header.split(";")]
    if not parts or "=" not in parts[0]:
        return None
    name, value = parts[0].split("=", 1)
    out = {"name": name.strip(), "value": value.strip(), "domain": "", "path": "/"}
    for attr in parts[1:]:
        if attr.lower().startswith("domain="):
            out["domain"] = attr.split("=", 1)[1].strip()
        elif attr.lower().startswith("path="):
            out["path"] = attr.split("=", 1)[1].strip() or "/"
    return out


def cookie_header(cookies: list) -> str:
    return "; ".join(f'{c["name"]}={c["value"]}' for c in cookies
                     if c.get("name") is not None and c.get("value") is not None)


def refresh_jwt_from_cookies(cookies: list, api_base: str, timeout: float = 15.0):
    """POST {api}/auth/refresh with the given cookies (what the browser does
    with credentials:include). Returns (jwt|None, expiresIn|None, new_cookies).
    Rotation: any Set-Cookie in the response is returned for re-storage."""
    from .discovery import BROWSER_UA

    url = api_base.rstrip("/") + "/auth/refresh"
    req = urllib.request.Request(url, data=b"", method="POST", headers={
        "User-Agent": BROWSER_UA, "Accept": "application/json",
        "Cookie": cookie_header(cookies), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            headers = r.headers.get_all("Set-Cookie") or []
            data = json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        return None, None, []
    except Exception:
        return None, None, []
    new_cookies = [c for c in (_parse_set_cookie(h) for h in headers) if c]
    jwt = data.get("jwt") if isinstance(data, dict) else None
    expires_in = data.get("expiresIn") if isinstance(data, dict) else None
    return (str(jwt) if jwt else None), expires_in, new_cookies


def merge_cookies(old: list, new: list) -> list:
    by_key = {(c.get("domain", ""), c.get("name")): dict(c) for c in old}
    for c in new:
        by_key[(c.get("domain", ""), c.get("name"))] = dict(c)
    return list(by_key.values())


def resolve_token(explicit=None, env_var="OPENFRONT_JWT", dev=False, state_path=None,
                  api_base="https://api.openfront.io") -> str:
    """Precedence (mirrors getPlayToken): explicit/env JWT → stored fresh JWT →
    refresh stored cookies → (dev only) persisted persistent ID → error.

    In dev mode the persistent UUID is preferred over any stored JWT (a prod
    JWT would fail issuer checks on a localhost dev server)."""
    tok = explicit or os.environ.get(env_var)
    if tok:
        return tok
    if dev:
        return load_persistent_id(state_path)
    fresh = stored_jwt(state_path)
    if fresh:
        return fresh
    cookies = stored_cookies(state_path)
    if cookies:
        jwt, _exp_in, new_cookies = refresh_jwt_from_cookies(cookies, api_base)
        if jwt:
            merged = merge_cookies(cookies, new_cookies) if new_cookies else cookies
            store_session(jwt=jwt, cookies=merged, state_path=state_path)
            return jwt
    raise AuthError(
        "No play token. Production servers reject bare persistent-ID UUIDs; "
        "they require a signed-in account JWT (issuer https://api.openfront.io, "
        "audience openfront.io). Log in with `python -m openfront_client login`, "
        "import a session with `import-cookies`, pass --token / set OPENFRONT_JWT, "
        "or use --dev against a local GAME_ENV=dev server where a persisted UUID works."
    )


def resolve_turnstile_token(explicit=None, env_var="OPENFRONT_TURNSTILE_TOKEN"):
    return explicit or os.environ.get(env_var) or None
