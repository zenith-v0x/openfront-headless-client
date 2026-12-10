"""Import a browser session (cookies / JWT) into the local auth store.

Formats handled (what people actually paste/export):
- Netscape/Mozilla cookies.txt (tab-separated; `#HttpOnly_` prefixed lines OK)
- JSON cookie arrays (Cookie-Editor / EditThisCookie exports)
- Playwright/Puppeteer storageState JSON ({cookies:[...], origins:[{localStorage}]})
- Raw `Cookie:` header (`name=value; name2=value2`)
- Bare JWT anywhere in the text (regex + payload sanity)

Resolution mirrors the browser: prefer a fresh JWT found directly; else
exchange the cookies at `POST {api}/auth/refresh` (the exact call Auth.ts
makes) and store the JWT plus any rotated cookies. localStorage
`player_persistent_id` (verified key from Auth.ts) is stored as the
persistent identity. Summaries are masked — raw secrets never printed.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field

from .auth import (
    jwt_exp,
    jwt_payload,
    looks_like_jwt,
    mask_secret,
    merge_cookies,
    refresh_jwt_from_cookies,
    store_session,
)

JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
PERSISTENT_ID_KEY = "player_persistent_id"  # Auth.ts:28


@dataclass
class ParsedSession:
    format: str = "unknown"
    cookies: list = field(default_factory=list)          # [{name,value,domain,path}]
    local_storage: dict = field(default_factory=dict)
    jwt_candidates: list = field(default_factory=list)


def _find_jwts(text: str) -> list[str]:
    out = []
    for m in JWT_RE.findall(text or ""):
        if m not in out:
            out.append(m)
    return out


def _cookie_obj(o: dict) -> dict | None:
    if not isinstance(o, dict) or o.get("name") is None or o.get("value") is None:
        return None
    return {
        "name": str(o["name"]), "value": str(o["value"]),
        "domain": str(o.get("domain") or ""), "path": str(o.get("path") or "/"),
    }


def parse_session_text(text: str) -> ParsedSession:
    parsed = ParsedSession()
    raw = text or ""
    stripped = raw.strip()
    parsed.jwt_candidates = _find_jwts(raw)

    # 1) JSON: storageState, cookie array, or plain object
    if stripped[:1] in ("[", "{"):
        try:
            data = json.loads(stripped)
        except Exception:
            data = None
        if data is not None:
            parsed.format = "json"
            items = data if isinstance(data, list) else None
            if isinstance(data, dict):
                for c in data.get("cookies") or []:
                    co = _cookie_obj(c)
                    if co:
                        parsed.cookies.append(co)
                for origin in data.get("origins") or []:
                    for kv in origin.get("localStorage") or []:
                        if isinstance(kv, dict) and kv.get("name") is not None:
                            parsed.local_storage[str(kv["name"])] = str(kv.get("value") or "")
            for it in items or []:
                if isinstance(it, dict) and it.get("name") == PERSISTENT_ID_KEY and "domain" not in it:
                    parsed.local_storage[PERSISTENT_ID_KEY] = str(it.get("value") or "")
                    continue
                co = _cookie_obj(it)
                if co:
                    parsed.cookies.append(co)
            if parsed.cookies or parsed.local_storage:
                return parsed
            # fall through: JSON-shaped but unrecognized; JWT scan still applies

    # 2) Netscape cookies.txt: domain \t flag \t path \t secure \t expiry \t name \t value
    netscape = []
    for line in raw.splitlines():
        line = line.rstrip("\r\n")
        http_only = line.startswith("#HttpOnly_")
        body = line[len("#HttpOnly_"):] if http_only else line
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        parts = body.split("\t")
        if len(parts) >= 7:
            netscape.append({
                "name": parts[5], "value": "\t".join(parts[6:]),
                "domain": parts[0], "path": parts[2] or "/",
            })
    if netscape:
        parsed.format = "netscape"
        parsed.cookies = netscape
        return parsed

    # 3) Raw Cookie header / name=value pairs
    header_text = stripped
    if header_text.lower().startswith("cookie:"):
        header_text = header_text.split(":", 1)[1].strip()
    pairs = []
    if header_text and "=" in header_text and "\n" not in header_text:
        for chunk in header_text.split(";"):
            chunk = chunk.strip()
            if "=" in chunk:
                name, value = chunk.split("=", 1)
                pairs.append({"name": name.strip(), "value": value.strip(),
                              "domain": "", "path": "/"})
    if pairs:
        parsed.format = "cookie-header"
        parsed.cookies = pairs
        return parsed

    if parsed.jwt_candidates:
        parsed.format = "bare-jwt"
    return parsed


def read_clipboard_windows() -> str:
    """Read the Windows clipboard with stdlib only (subprocess -> powershell
    Get-Clipboard). No pywin32/PIL dependency. Raises RuntimeError elsewhere."""
    if not sys.platform.startswith("win"):
        raise RuntimeError(
            "clipboard import is Windows-only here; use --file PATH on this platform")
    cmd = ["powershell", "-NoProfile", "-Command",
           "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"]
    r = subprocess.run(cmd, capture_output=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"Get-Clipboard failed (rc={r.returncode}): "
                           f"{r.stderr.decode('utf-8', 'replace')[:200]}")
    return r.stdout.decode("utf-8", "replace")


def resolve_and_store(parsed: ParsedSession, *, api_base: str,
                      state_path=None, refresh_fn=refresh_jwt_from_cookies,
                      now: float | None = None) -> dict:
    """Turn a parsed session into stored credentials. Returns a masked summary."""
    now = time.time() if now is None else now
    messages: list[str] = []
    jwt = None
    jwt_source = None
    cookies = list(parsed.cookies)

    # cookie values that are themselves JWTs
    for c in cookies:
        if looks_like_jwt(c.get("value", "")) and c["value"] not in parsed.jwt_candidates:
            parsed.jwt_candidates.append(c["value"])

    fresh = None
    expired = None
    for cand in parsed.jwt_candidates:
        payload = jwt_payload(cand)
        if payload is None:
            continue
        exp = jwt_exp(cand)
        if exp is None or exp > now + 30:
            fresh = cand
            break
        expired = expired or cand
    if fresh:
        jwt, jwt_source = fresh, "imported"
        messages.append("fresh JWT found in input (payload decodes; signature is verified by the server)")
    elif expired:
        messages.append("JWT found but expired; will try cookie refresh")
        jwt_source = "expired-import"

    rotated: list = []
    if cookies and jwt is None:
        new_jwt, _expires_in, new_cookies = refresh_fn(cookies, api_base)
        if new_jwt:
            jwt, jwt_source = new_jwt, "refresh"
            rotated = new_cookies or []
            messages.append("JWT obtained via POST /auth/refresh with imported cookies")
        else:
            messages.append("cookie refresh did not return a JWT (cookies may be expired, "
                            "for another site, or the session is logged out)")

    persistent_id = parsed.local_storage.get(PERSISTENT_ID_KEY)
    stored_cookies = merge_cookies(cookies, rotated) if rotated else cookies
    path = store_session(jwt=jwt, cookies=stored_cookies if cookies else None,
                         persistent_id=persistent_id, state_path=state_path)

    exp = jwt_exp(jwt) if jwt else None
    summary = {
        "format": parsed.format,
        "cookies_found": len(cookies),
        "cookie_domains": sorted({c.get("domain") or "<no domain>" for c in cookies}),
        "jwt_status": ("fresh" if jwt and (exp is None or exp > now + 30)
                       else ("obtained" if jwt else "none")),
        "jwt_source": jwt_source,
        "jwt_masked": mask_secret(jwt) if jwt else None,
        "jwt_expires_at": exp,
        "persistent_id_masked": mask_secret(persistent_id, 8, 4) if persistent_id else None,
        "stored_path": str(path),
        "messages": messages,
    }
    return summary


def import_session_text(text: str, *, api_base: str, state_path=None,
                        refresh_fn=refresh_jwt_from_cookies) -> dict:
    parsed = parse_session_text(text)
    summary = resolve_and_store(parsed, api_base=api_base, state_path=state_path,
                                refresh_fn=refresh_fn)
    return summary
