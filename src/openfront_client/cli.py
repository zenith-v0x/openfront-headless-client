"""CLI: python -m openfront_client {lobbies|join|create} ..."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import sys

from . import PINNED_COMMIT
from .api import create_game as api_create_game, set_listing
from .auth import AuthError, resolve_token, resolve_turnstile_token
from .discovery import (
    DEFAULT_API_BASE,
    Endpoint,
    endpoint_for_game,
    endpoint_for_letter,
    fetch_cluster,
    pick_server,
)
from .engine_bridge import EngineBridge
from .runner import HeadlessPlayer
from .strategy import make_strategy
from .transport import GameClient, fetch_lobby_snapshot
from .util import commits_match

log = logging.getLogger("openfront_client")


def common_parser():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--username", default="HeadlessBot")
    p.add_argument("--clan-tag", default=None)
    p.add_argument("--token", default=None, help="account JWT (never logged)")
    p.add_argument("--token-env", default="OPENFRONT_JWT")
    p.add_argument("--turnstile-token", default=None, help="user-obtained Turnstile token (manual provider)")
    p.add_argument("--turnstile-token-env", default="OPENFRONT_TURNSTILE_TOKEN")
    p.add_argument("--turnstile-provider", choices=["cfsolve", "manual", "none"], default="cfsolve",
                   help="prod Turnstile source (default cfsolve; dev ignores)")
    p.add_argument("--turnstile-sitekey", default=None, help="override sitekey (default: fetch from picked server bootstrap)")
    p.add_argument("--cfsolve-dir", default=None)
    p.add_argument("--cfsolve-bin", default=None)
    p.add_argument("--cfsolve-profile", default=None)
    p.add_argument("--cfsolve-page-url", default=None, help="page URL for blank-page solve (default https://<site>)")
    p.add_argument("--cfsolve-proxy", default=None)
    p.add_argument("--cfsolve-timeout", type=float, default=150.0)
    p.add_argument("--dev", action="store_true", help="local dev server (default base http://localhost:9000 via vite proxy; UUID token)")
    p.add_argument("--dev-base", default=None, help="dev base URL override e.g. http://localhost:3001")
    p.add_argument("--dev-workers", type=int, default=2)
    p.add_argument("--api-base", default=DEFAULT_API_BASE)
    p.add_argument("--cluster-url", default=None)
    p.add_argument("--site", default="openfront.io")
    p.add_argument("--server", default=None, help="cluster letter override (a|b|e...)")
    p.add_argument("--host", default=None, help="single-deployment host override host[:port]")
    p.add_argument("--workers", type=int, default=None, help="numWorkers for --host mode")
    p.add_argument("--git-commit", default=None, help=f"join gitCommit (default pinned {PINNED_COMMIT[:12]}...)")
    p.add_argument("--allow-version-mismatch", action="store_true")
    p.add_argument("--repo", default=None, help="OpenFrontIO clone dir for the engine sidecar")
    p.add_argument("--cdn-base", default=None)
    p.add_argument("--state", default=None, help="dev persistent-ID state file")
    p.add_argument("--verbose", action="store_true")
    return p


def build_parser():
    common = common_parser()
    ap = argparse.ArgumentParser(prog="openfront-client",
                                 description="Headless OpenFrontIO client (commit-pinned wire schemas)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("lobbies", parents=[common], help="list public games (read-only)")
    p.add_argument("--watch", type=float, default=0, help="seconds to keep streaming updates")
    p.add_argument("--wait", type=float, default=10.0, help="seconds to wait for first full snapshot")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("join", parents=[common], help="join a game and play with a bot")
    p.add_argument("--game-id", required=True)
    p.add_argument("--spectate", action="store_true")
    p.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    p.add_argument("--until-end", action="store_true", help="keep playing until death/winner (default behavior)")
    p.add_argument("--keep-alive", action="store_true", help="do not stop on own death")
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--strategy", choices=["aggressive", "passive", "blind", "manual", "onnx-ai", "tempo"], default="aggressive")
    p.add_argument("--model-path", default=None, help="onnx-ai: dir with policy.onnx + ae_encoder_d8/d16.onnx")
    p.add_argument("--model-id", default=None, help="onnx-ai: HF policy repo id (default djmango/openfront-rl; downloads + exports if needed)")
    p.add_argument("--ae-model-id", default=None, help="onnx-ai: HF autoencoder repo id (default djmango/openfront-tile-autoencoder)")
    p.add_argument("--onnx-greedy", action="store_true", help="onnx-ai: argmax instead of stochastic sampling")
    p.add_argument("--engine-sidecar", choices=["auto", "off"], default="auto")
    p.add_argument("--blind-spawn-tile", type=int, default=None)
    p.add_argument("--record", default=None, help="JSONL record of server msgs + own intents")

    p = sub.add_parser("create", parents=[common], help="create a private game (POST create_game) then join as creator")
    p.add_argument("--config-json", default=None, help="path to JSON file or inline JSON object (CreateGameInput)")
    p.add_argument("--preset", default="private", choices=["private"])
    p.add_argument("--max-players", type=int, default=None, help="auto-start (toggle timer) at this lobby size")
    p.add_argument("--start-immediately", action="store_true")
    p.add_argument("--listed", action="store_true", help="register public listing (needs subscription in prod)")
    p.add_argument("--duration", type=float, default=None)
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--strategy", choices=["aggressive", "passive", "blind", "manual", "onnx-ai", "tempo"], default="aggressive")
    p.add_argument("--model-path", default=None, help="onnx-ai: dir with policy.onnx + ae_encoder_d8/d16.onnx")
    p.add_argument("--model-id", default=None, help="onnx-ai: HF policy repo id (default djmango/openfront-rl; downloads + exports if needed)")
    p.add_argument("--ae-model-id", default=None, help="onnx-ai: HF autoencoder repo id (default djmango/openfront-tile-autoencoder)")
    p.add_argument("--onnx-greedy", action="store_true", help="onnx-ai: argmax instead of stochastic sampling")
    p.add_argument("--engine-sidecar", choices=["auto", "off"], default="auto")
    p.add_argument("--record", default=None)

    p = sub.add_parser("import-cookies", parents=[common],
                       help="import a browser session (cookies.txt / JSON / Cookie header / JWT) into the auth store")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", default=None, help="path to exported cookies/JWT text")
    src.add_argument("--clipboard", action="store_true", help="read from the Windows clipboard")
    src.add_argument("--stdin", action="store_true", help="read from stdin")

    p = sub.add_parser("login", parents=[common],
                       help="open a real browser, log in manually, capture the session (needs .[browser])")
    p.add_argument("--browser", choices=["auto", "chrome", "chromium"], default="auto")
    p.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for login")
    p.add_argument("--headless", action="store_true",
                   help="TESTING ONLY: headless smoke path (real login is headed)")
    return ap


async def resolve_environment(args, game_id=None):
    """Returns (cluster|None, picked_letter|None, git_commit, mismatch, dev_endpoint|None)."""
    git_commit = args.git_commit or PINNED_COMMIT
    dev_base = args.dev_base or ("http://localhost:9000" if args.dev else None)
    if dev_base:
        ep = Endpoint(
            ws_base=dev_base.replace("http://", "ws://", 1).replace("https://", "wss://", 1),
            http_base=dev_base.rstrip("/"), num_workers=args.dev_workers)
        return None, None, git_commit, False, ep
    if args.host:
        host = args.host
        ep = Endpoint(ws_base=f"wss://{host}", http_base=f"https://{host}",
                      num_workers=args.workers or 22)
        return None, None, git_commit, False, ep
    cluster_url = args.cluster_url or f"{args.api_base.rstrip('/')}/cluster.json?site={args.site}"
    cluster = await fetch_cluster(cluster_url)
    letter = args.server or pick_server(cluster, PINNED_COMMIT)
    mismatch = False
    if letter is None:
        # no server on our pinned build: fall back to first open for discovery info
        opens = [l for l, e in cluster.servers.items() if e.state == "open"]
        letter = opens[0] if opens else None
        mismatch = True
    else:
        entry = cluster.servers.get(letter)
        if entry and not commits_match(entry.version, git_commit):
            mismatch = True
    if args.git_commit and not commits_match(args.git_commit, PINNED_COMMIT):
        log.warning("WARNING: --git-commit %s differs from this client's pinned schema commit %s; "
                    "the server may accept the join but frames will mis-decode (no version byte).",
                    args.git_commit[:12], PINNED_COMMIT[:12])
        mismatch = True
    return cluster, letter, git_commit, mismatch, None


def make_resolver(cluster, picked_letter, dev_ep):
    def resolve(game_id):
        if dev_ep is not None:
            return dev_ep
        return endpoint_for_game(game_id, cluster, picked_letter)
    return resolve


def print_lobbies(msg, as_json):
    if as_json:
        print(json.dumps(msg))
        return
    games = msg.get("games") or {}
    rows = []
    for gtype, lst in games.items():
        for g in lst or []:
            cfg = g.get("gameConfig") or {}
            rows.append((gtype, g.get("gameID"), g.get("numClients"),
                         cfg.get("gameMap"), cfg.get("gameMode"), cfg.get("bots"), g.get("startsAt")))
    print(f"serverTime={msg.get('serverTime')} gitCommit={msg.get('gitCommit')} active={msg.get('active')} games={len(rows)}")
    print(f"{'type':<8} {'gameID':<14} {'players':<8} {'map':<22} {'mode':<14} {'bots':<6} startsAt")
    for r in sorted(rows, key=lambda x: -(x[2] or 0)):
        print(f"{r[0]:<8} {r[1]:<14} {str(r[2]):<8} {str(r[3]):<22} {str(r[4]):<14} {str(r[5]):<6} {r[6]}")


async def cmd_lobbies(args) -> int:
    cluster, letter, git_commit, mismatch, dev_ep = await resolve_environment(args)
    if dev_ep is not None:
        ep = dev_ep
    else:
        if not letter:
            print(f"no usable server in cluster (latest={cluster.latest})", file=sys.stderr)
            return 3
        ep = endpoint_for_letter(cluster, letter)
        if mismatch:
            log.warning("picked server version %s != pinned schemas %s (read-only lobby list; "
                        "decode may fail loudly on drift)", ep.version, PINNED_COMMIT[:12])
    print(f"lobby endpoint: {ep.ws_base} (letter={ep.letter} version={ep.version}) "
          f"latest={cluster.latest if cluster else None} pinned={PINNED_COMMIT[:12]}", file=sys.stderr)
    snap = await fetch_lobby_snapshot(ep, wait_s=args.wait)
    if snap is None:
        print("no lobby snapshot received (timeout / decode drift?)", file=sys.stderr)
        return 4
    print_lobbies(snap, args.json)
    if args.watch > 0:
        from .transport import LobbyClient
        lc = LobbyClient(endpoint=ep, on_message=lambda m: print_lobbies(m, args.json) if m.get("type") == "full" else None)
        try:
            await asyncio.wait_for(lc.run(), timeout=args.watch)
        except asyncio.TimeoutError:
            pass
        await lc.stop()
    return 0


async def manual_reader(strategy):
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception as e:
            log.warning("manual stdin: bad JSON: %s", e)
            continue
        intent = obj.get("intent") if isinstance(obj, dict) and "intent" in obj else obj
        if isinstance(intent, dict) and "type" in intent:
            strategy.feed(intent)


async def play(args, game_id, cluster, letter, git_commit, dev_ep, token,
               start_when_full=None, start_immediately=False) -> int:
    turnstile_token = resolve_turnstile_token(args.turnstile_token, args.turnstile_token_env)
    turnstile_refresh = None
    is_dev = dev_ep is not None
    if not is_dev and args.turnstile_provider == "cfsolve":
        from .turnstile_cfsolve import CfsolveError, CfsolveProvider
        picked_host = None
        if cluster is not None and letter in (cluster.servers or {}):
            picked_host = cluster.servers[letter].host
        provider = CfsolveProvider(
            page_url=args.cfsolve_page_url or f"https://{args.site}",
            sitekey=args.turnstile_sitekey,
            sitekey_origin=f"https://{picked_host}" if picked_host else None,
            binary=args.cfsolve_bin, cfsolve_dir=args.cfsolve_dir,
            profile=args.cfsolve_profile, proxy=args.cfsolve_proxy,
            timeout=args.cfsolve_timeout)
        turnstile_refresh = provider.as_refresh_callable()
        if turnstile_token is None:
            try:
                turnstile_token = await provider.get_token()
                log.info("turnstile: cfsolve token for first join")
            except CfsolveError as e:
                log.warning("cfsolve first-join token failed (%s); joining without one, "
                            "one retry will be attempted on Turnstile rejection", e)
    elif turnstile_token is not None:
        pass  # manual user-supplied token, no refresh
    resolver = make_resolver(cluster, letter, dev_ep)
    rng = random.Random(args.seed)
    strategy_kwargs = {}
    if args.strategy == "onnx-ai":
        strategy_kwargs = {
            "model_dir": getattr(args, "model_path", None),
            "model_id": getattr(args, "model_id", None),
            "ae_model_id": getattr(args, "ae_model_id", None),
            "greedy": bool(getattr(args, "onnx_greedy", False)),
        }
    strategy = make_strategy(args.strategy, seed=args.seed,
                             spawn_tile=getattr(args, "blind_spawn_tile", None),
                             **strategy_kwargs)
    state_box = {"started_timer": False}

    def on_message(msg):
        if msg.get("type") == "lobby_info" and (start_when_full or start_immediately):
            n = len((msg.get("lobby") or {}).get("clients") or [])
            if not state_box["started_timer"] and (start_immediately or (start_when_full and n >= start_when_full)):
                state_box["started_timer"] = True
                log.info("lobby has %d clients; sending toggle_game_start_timer", n)
                # transport not yet assigned in closure scope trick below
                t = on_message.transport_ref
                if t is not None:
                    t.send_intent({"type": "toggle_game_start_timer"})

    transport = GameClient(
        game_id=game_id, username=args.username, clan_tag=args.clan_tag,
        token=token, endpoint_resolver=resolver, git_commit=git_commit,
        turnstile_token=turnstile_token, turnstile_refresh=turnstile_refresh,
        spectator=True if getattr(args, "spectate", False) else None,
        on_message=on_message, record_path=getattr(args, "record", None),
        rng=rng, allow_version_mismatch=args.allow_version_mismatch,
        platform="web", device="desktop")
    on_message.transport_ref = transport

    bridge = None
    if args.engine_sidecar == "auto" and args.strategy != "blind":
        cdn = args.cdn_base or (dev_ep.http_base if dev_ep else None)
        bridge = EngineBridge(repo_dir=args.repo, cdn_base=cdn)
    player = HeadlessPlayer(
        transport, bridge, strategy,
        stop_on_death=not getattr(args, "keep_alive", False))
    tasks = []
    if args.strategy == "manual":
        tasks.append(asyncio.create_task(manual_reader(strategy)))
    try:
        await player.run(duration_s=getattr(args, "duration", None))
    finally:
        for t in tasks:
            t.cancel()
    if transport.connection_refused and transport.close_reason:
        if transport.close_reason == "version_mismatch":
            print(f"version mismatch: server commit={transport.server_git_commit} ours={git_commit}", file=sys.stderr)
            return 3
        print(f"connection refused/closed: code={transport.close_code} reason={transport.close_reason}", file=sys.stderr)
        if transport.close_reason in ("close_reason.turnstile_failed", "close_reason.turnstile_pass_required"):
            print("PROD GATE: Turnstile required/rejected. Options: --turnstile-provider cfsolve "
                  "(default, isolated module; see README risks), --turnstile-token from your own "
                  "browser session (manual), or --dev against a local server.", file=sys.stderr)
        if transport.close_reason == "close_reason.invalid_token":
            print("PROD GATE: invalid_token — production requires a signed-in account JWT "
                  "(--token / OPENFRONT_JWT); bare UUID persistent IDs are dev-only. "
                  "Turnstile (cfsolve/manual) does not replace the account JWT.", file=sys.stderr)
        return 4
    return 0


def print_session_summary(summary: dict):
    print(f"format: {summary.get('format')}")
    print(f"cookies: {summary.get('cookies_found')} (domains: {', '.join(summary.get('cookie_domains') or []) or '-'})")
    print(f"jwt: status={summary.get('jwt_status')} source={summary.get('jwt_source')} "
          f"value={summary.get('jwt_masked') or '-'} expires_at={summary.get('jwt_expires_at')}")
    print(f"persistent_id: {summary.get('persistent_id_masked') or '-'}")
    print(f"stored in: {summary.get('stored_path')}")
    for m in summary.get("messages") or []:
        print(f"note: {m}")
    if "browser_used" in summary:
        print(f"browser: {summary.get('browser_used')} detected={summary.get('login_detected')} "
              f"timed_out={summary.get('timed_out')} headless={summary.get('headless')}")


async def cmd_import_cookies(args) -> int:
    from .session_import import import_session_text, parse_session_text, read_clipboard_windows
    from .session_import import resolve_and_store  # noqa: F401  (re-exported convenience)
    if args.clipboard:
        try:
            text = read_clipboard_windows()
        except RuntimeError as e:
            print(str(e), file=sys.stderr)
            return 2
    elif args.stdin:
        text = sys.stdin.read()
    else:
        try:
            text = open(args.file, encoding="utf-8", errors="replace").read()
        except OSError as e:
            print(f"cannot read {args.file}: {e}", file=sys.stderr)
            return 2
    parsed = parse_session_text(text)
    if parsed.format == "unknown" and not parsed.cookies and not parsed.jwt_candidates:
        print("failure: no cookies, JWT, or known session format found in input "
              "(expected cookies.txt, cookie JSON/storageState, a Cookie: header, or a JWT)", file=sys.stderr)
        return 2
    summary = import_session_text(text, api_base=args.api_base, state_path=args.state)
    print_session_summary(summary)
    if summary.get("jwt_masked"):
        print("success: a JWT is now stored; join/create will use it automatically")
        return 0
    print("partial: cookies/identity stored but no JWT obtained (refresh failed or no cookies); "
          "log in on the site / check expiry, then re-import")
    return 3


async def cmd_login(args) -> int:
    from .browser_login import BrowserLoginError, run_login
    try:
        summary = await run_login(
            site=args.site, api_base=args.api_base, state_path=args.state,
            browser_mode=args.browser, timeout_s=args.timeout, headless=args.headless)
    except BrowserLoginError as e:
        print(str(e), file=sys.stderr)
        return 2
    print_session_summary(summary)
    if summary.get("jwt_masked"):
        print("success: login captured; JWT + cookies stored for join/create")
        return 0
    if summary.get("timed_out") and not summary.get("cookies_found"):
        print("failure: no login detected before timeout and no cookies captured")
        return 4
    print("partial: session data captured/stored but no JWT (not logged in, or refresh failed)")
    return 3


async def cmd_join(args) -> int:
    try:
        token = resolve_token(args.token, args.token_env, dev=args.dev or bool(args.dev_base),
                              state_path=args.state, api_base=args.api_base)
    except AuthError as e:
        print(str(e), file=sys.stderr)
        return 2
    cluster, letter, git_commit, mismatch, dev_ep = await resolve_environment(args, args.game_id)
    if mismatch and not args.allow_version_mismatch:
        srv = cluster.servers.get(letter).version if cluster and letter in (cluster.servers or {}) else "?"
        print(f"SCHEMA-COMMIT MISMATCH: server={srv} client-pinned={PINNED_COMMIT} git-commit={git_commit}. "
              "Wire has NO version byte; joining would silently mis-decode. Refusing. "
              "Use --allow-version-mismatch to override (expect decode errors).", file=sys.stderr)
        return 3
    log.info("joining %s via letter=%s git_commit=%s mismatch=%s", args.game_id, letter, git_commit[:12], mismatch)
    return await play(args, args.game_id, cluster, letter, git_commit, dev_ep, token)


async def cmd_create(args) -> int:
    try:
        token = resolve_token(args.token, args.token_env, dev=args.dev or bool(args.dev_base),
                              state_path=args.state, api_base=args.api_base)
    except AuthError as e:
        print(str(e), file=sys.stderr)
        return 2
    cluster, letter, git_commit, mismatch, dev_ep = await resolve_environment(args)
    if mismatch and not args.allow_version_mismatch and dev_ep is None:
        print("SCHEMA-COMMIT MISMATCH: refusing to create on a server whose version differs "
              "from the pinned schemas (see --allow-version-mismatch).", file=sys.stderr)
        return 3
    config = None
    if args.config_json:
        raw = args.config_json
        if os.path.exists(raw):
            raw = open(raw, encoding="utf-8").read()
        config = json.loads(raw)
        if isinstance(config, dict) and (set(config) & {"pool", "customMap"}):
            print("create_game rejects pool/customMap (admin-bot route only); remove them.", file=sys.stderr)
            return 2
    ep = dev_ep or endpoint_for_letter(cluster, letter)
    log.info("creating private game via %s/w0/api/create_game", ep.http_base)
    try:
        created = await api_create_game(ep, token, config)
    except Exception as e:
        print(f"create_game failed: {e}", file=sys.stderr)
        return 4
    game_id = created.get("gameID")
    print(f"created game {game_id} workerIndex={created.get('workerIndex')} workerPath={created.get('workerPath')}")
    if args.listed:
        try:
            await set_listing(ep, game_id, token, True)
            print("listed publicly")
        except Exception as e:
            print(f"warning: listing failed: {e}", file=sys.stderr)
    args.spectate = False
    args.keep_alive = getattr(args, "keep_alive", False)
    args.blind_spawn_tile = None
    return await play(args, game_id, cluster, letter, git_commit, dev_ep, token,
                      start_when_full=args.max_players,
                      start_immediately=args.start_immediately)


async def amain(args) -> int:
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "lobbies":
        return await cmd_lobbies(args)
    if args.cmd == "join":
        return await cmd_join(args)
    if args.cmd == "create":
        return await cmd_create(args)
    if args.cmd == "import-cookies":
        return await cmd_import_cookies(args)
    if args.cmd == "login":
        return await cmd_login(args)
    return 2


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(amain(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
