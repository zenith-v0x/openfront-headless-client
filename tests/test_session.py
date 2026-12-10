"""Session import + browser login tests. Refresh is stubbed; no real secrets.
A fake JWT is built locally (payload only; servers verify signatures)."""
import base64
import json
import threading
import time

import pytest

from openfront_client import auth
from openfront_client.session_import import (
    import_session_text,
    parse_session_text,
    resolve_and_store,
)


def make_jwt(exp_offset=3600, sub="11111111-1111-4111-8111-111111111111"):
    def b64(o):
        return base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'EdDSA', 'typ': 'JWT'})}.{b64({'sub': sub, 'aud': 'openfront.io', 'exp': int(time.time()) + exp_offset})}.{_sig()}"


def _sig():
    return base64.urlsafe_b64encode(b"fakesignaturebytes").decode().rstrip("=")


NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    "api.openfront.io\tTRUE\t/\tTRUE\t1893456000\trefresh_token\tabc123refreshvalue\n"
    "#HttpOnly_.openfront.io\tTRUE\t/\tFALSE\t1893456000\tsession\txyz789\n"
)
COOKIE_JSON = json.dumps([
    {"name": "refresh_token", "value": "abc123refreshvalue", "domain": ".api.openfront.io",
     "path": "/", "secure": True, "httpOnly": True, "expirationDate": 1893456000},
    {"name": "other", "value": "zzz", "domain": ".openfront.io", "path": "/"},
])
STORAGE_STATE = json.dumps({
    "cookies": [{"name": "refresh_token", "value": "abc123refreshvalue",
                 "domain": "api.openfront.io", "path": "/", "httpOnly": True}],
    "origins": [{"origin": "https://openfront.io",
                 "localStorage": [{"name": "player_persistent_id",
                                   "value": "22222222-2222-4222-8222-222222222222"}]}],
})
HEADER = "Cookie: refresh_token=abc123; theme=dark"


def test_parse_netscape():
    p = parse_session_text(NETSCAPE)
    assert p.format == "netscape"
    assert {c["name"] for c in p.cookies} == {"refresh_token", "session"}
    assert p.cookies[0]["domain"] == "api.openfront.io"


def test_parse_cookie_json():
    p = parse_session_text(COOKIE_JSON)
    assert p.format == "json" and len(p.cookies) == 2


def test_parse_storage_state_with_localstorage():
    p = parse_session_text(STORAGE_STATE)
    assert p.cookies[0]["name"] == "refresh_token"
    assert p.local_storage["player_persistent_id"] == "22222222-2222-4222-8222-222222222222"


def test_parse_cookie_header():
    p = parse_session_text(HEADER)
    assert p.format == "cookie-header"
    assert [c["name"] for c in p.cookies] == ["refresh_token", "theme"]


def test_parse_bare_jwt():
    tok = make_jwt()
    p = parse_session_text(f"here is my token: {tok} thanks")
    assert tok in p.jwt_candidates


def test_import_refreshes_and_stores_masked(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    fresh = make_jwt()
    calls = []

    def fake_refresh(cookies, api_base, timeout=15.0):
        calls.append((cookies, api_base))
        return fresh, 900, [{"name": "refresh_token", "value": "rotated456", "domain": "api.openfront.io", "path": "/"}]

    summary = import_session_text(NETSCAPE, api_base="https://api.openfront.io",
                                  state_path=state, refresh_fn=fake_refresh)
    blob = json.dumps(summary)
    assert fresh not in blob and "abc123refreshvalue" not in blob and "rotated456" not in blob
    assert summary["jwt_status"] == "fresh"
    assert summary["jwt_source"] == "refresh"
    stored = json.loads(state.read_text())
    assert stored["jwt"] == fresh
    assert auth.stored_jwt(state) == fresh
    assert {c["value"] for c in stored["cookies"]} >= {"rotated456"}


def test_import_bare_fresh_jwt_no_refresh_needed(tmp_path):
    state = tmp_path / "state.json"
    tok = make_jwt()
    def boom(*a, **k):
        raise AssertionError("refresh must not be called for fresh JWT")
    summary = import_session_text(tok, api_base="https://api.openfront.io",
                                  state_path=state, refresh_fn=boom)
    assert summary["jwt_source"] == "imported"
    assert auth.stored_jwt(state) == tok


def test_import_expired_jwt_falls_back_to_refresh(tmp_path):
    state = tmp_path / "state.json"
    expired = make_jwt(exp_offset=-3600)
    fresh = make_jwt(exp_offset=3600)
    summary = import_session_text(
        f"{expired}\n" + NETSCAPE, api_base="https://api.openfront.io", state_path=state,
        refresh_fn=lambda c, a, timeout=15.0: (fresh, 900, []))
    assert summary["jwt_source"] == "refresh"


def test_resolve_token_uses_stored_jwt_then_refresh(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    fresh = make_jwt()
    auth.store_session(jwt=fresh, cookies=[{"name": "r", "value": "v", "domain": "api.openfront.io"}],
                       state_path=state)
    assert auth.resolve_token(state_path=state) == fresh
    # expired stored jwt -> refresh via stored cookies
    auth.store_session(jwt=make_jwt(exp_offset=-10), state_path=state)
    monkeypatch.setattr(auth, "refresh_jwt_from_cookies",
                        lambda cookies, api_base, timeout=15.0: (fresh, 900, []))
    assert auth.resolve_token(state_path=state) == fresh


def test_resolve_token_dev_prefers_uuid(tmp_path):
    state = tmp_path / "state.json"
    auth.store_session(jwt=make_jwt(), state_path=state)
    tok = auth.resolve_token(dev=True, state_path=state)
    assert auth.is_uuid(tok)


def test_clipboard_windows_stdlib(monkeypatch):
    import openfront_client.session_import as si

    class R:
        returncode = 0
        stdout = "refresh_token=abc".encode()
        stderr = b""
    monkeypatch.setattr(si.subprocess, "run", lambda *a, **k: R())
    assert si.read_clipboard_windows() == "refresh_token=abc"


# ---- browser login with a fake patchright ----
class FakePage:
    def __init__(self, jwt):
        self._jwt = jwt
        self.urls = []

    def goto(self, url, timeout=None):
        self.urls.append(url)

    def evaluate(self, js, arg=None):
        if "auth/refresh" in js:
            return self._jwt
        if "localStorage" in js:
            return {"player_persistent_id": "33333333-3333-4333-8333-333333333333"}
        return None


class FakeCtx:
    def __init__(self, page):
        self._page = page

    def new_page(self):
        return self._page

    def cookies(self):
        return [{"name": "refresh_token", "value": "browsercookieval",
                 "domain": ".api.openfront.io", "path": "/"}]

    def close(self):
        pass


class FakeChromium:
    def __init__(self, page):
        self._page = page
        self.launches = []

    def launch_persistent_context(self, user_data_dir=None, headless=False, channel=None, no_viewport=None, **kw):
        self.launches.append({"channel": channel, "headless": headless})
        return FakeCtx(self._page)


class FakePlaywright:
    def __init__(self, page):
        self.chromium = FakeChromium(page)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_browser_login_fake_playwright(tmp_path):
    from openfront_client.browser_login import run_login_sync
    jwt = make_jwt()
    page = FakePage(jwt)
    pw = FakePlaywright(page)

    def factory():
        return pw

    state = tmp_path / "state.json"
    # detection returns jwt on first poll
    summary = run_login_sync(site="openfront.io", api_base="https://api.openfront.io",
                             state_path=state, browser_mode="chrome", timeout_s=30,
                             headless=False, playwright_factory=factory,
                             done_event=threading.Event(), poll_s=0.01)
    assert summary["browser_used"] == "chrome"
    assert summary["login_detected"] is True
    assert pw.chromium.launches[0]["channel"] == "chrome"
    assert pw.chromium.launches[0]["headless"] is False
    blob = json.dumps(summary)
    assert jwt not in blob
    assert auth.stored_jwt(state) == jwt
    stored = json.loads(state.read_text())
    assert stored["persistentID"] == "33333333-3333-4333-8333-333333333333"
    assert summary["cookies_found"] == 1


def test_browser_login_missing_patchright_error(tmp_path, monkeypatch):
    import openfront_client.browser_login as bl

    def bad_factory():
        raise bl.BrowserLoginError("patchright is not installed")

    with pytest.raises(bl.BrowserLoginError) as ei:
        bl.run_login_sync(playwright_factory=lambda: (_ for _ in ()).throw(ei.value)
                          if False else bad_factory(), timeout_s=1)
    assert "patchright" in str(ei.value)
