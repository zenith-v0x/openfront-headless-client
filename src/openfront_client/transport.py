"""Async WebSocket transport mirroring src/client/Transport.ts.

- Binary zbin frames only. Dictionary ctx seeded on `start`, None before.
- join on first connect, rejoin{lastTurn} on reconnects
- ping every 5s {sentAt: monotonic ms}; pong is server's reply
- non-handshake sends buffered until session ready (first frame), FIFO order
- reconnect: 10 attempts, delays 0, ~1s, ~2s, ~4s... cap 15s +/-25% jitter;
  any received frame resets the budget; terminal closes latch
- pool redirect followed once per source game id
- Turnstile: only if a user-supplied refresh callable is configured, once,
  pre-admission, Unauthorized+Turnstile* reasons (no solving here)
- decode errors: logged with frame size only (never payload), counted;
  3 consecutive -> reconnect (schema drift must fail loudly, not silently)
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import struct
import time
from collections import deque
from pathlib import Path

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from .schemas import (
    create_game_wire_context,
    decode_lobby_message,
    decode_server_message,
    encode_client_message,
)
from .zbin_codec import ABSENT, ZbDecodeError, ZbEncodeError, is_sendable_troops

log = logging.getLogger("openfront_client.transport")

TERMINAL_CODES = (1000, 1002)
TURNSTILE_REASONS = ("close_reason.turnstile_pass_required", "close_reason.turnstile_failed")


def is_terminal_close(code: int) -> bool:
    return code in TERMINAL_CODES or 4000 <= code <= 4999


def reconnect_delay(attempt: int, rng: random.Random | None = None) -> int:
    """Transport.reconnectDelay: attempt 1-based."""
    if attempt <= 1:
        return 0
    rng = rng or random
    nominal = min(15_000, 1000 * 2 ** (attempt - 2))
    return round(nominal * (0.75 + rng.random() * 0.5))


def _jsonable(v):
    if v is ABSENT:
        return None
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, int):
        return v
    return v


class GameClient:
    RECONNECT_MAX_ATTEMPTS = 10

    def __init__(self, *, game_id, username, clan_tag, token, endpoint_resolver,
                 git_commit, turnstile_token=None, spectator=None, cosmetics=None,
                 platform="web", device="desktop", on_message=None, on_turn=None,
                 turnstile_refresh=None, record_path=None, rng=None,
                 allow_version_mismatch=False):
        self.game_id = game_id
        self.username = username
        self.clan_tag = clan_tag
        self.token = token
        self.endpoint_resolver = endpoint_resolver  # callable(game_id)->Endpoint
        self.git_commit = git_commit
        self.turnstile_token = turnstile_token
        self.spectator = spectator
        self.cosmetics = cosmetics
        self.platform = platform
        self.device = device
        self.on_message = on_message
        self.on_turn = on_turn
        self.turnstile_refresh = turnstile_refresh
        self.record_path = Path(record_path) if record_path else None
        self.rng = rng or random.Random()
        self.allow_version_mismatch = allow_version_mismatch

        self.ws = None
        self.ctx = None
        self.turn_queue: asyncio.Queue = asyncio.Queue()
        self.outbox: deque = deque()          # client msg dicts, FIFO
        self._outbox_event = asyncio.Event()
        self.session_ready = False
        self.has_been_admitted = False
        self.joined_ever = False
        self.connection_refused = False
        self.close_reason = None
        self.close_code = None
        self.turns_seen = 0
        self.my_client_id = None
        self.game_start_info = None
        self.lobby_info = None
        self.server_git_commit = None
        self.decode_errors = 0
        self._consecutive_decode_errors = 0
        self.frames_received = 0
        self._redirect_latches = set()
        self._retried_turnstile = False
        self._turnstile_retry_pending = False
        self._stopped = False
        self._ping_task = None
        self._sender_task = None
        self._record_fh = None
        self.started = asyncio.Event()      # first start frame decoded
        self.admitted = asyncio.Event()     # lobby_info or start
        self.ended = asyncio.Event()        # terminal / stopped

    # -- recording (never records join/rejoin: tokens must not hit disk) --
    def _record(self, direction, msg):
        if not self._record_fh:
            return
        try:
            self._record_fh.write(json.dumps({"dir": direction, "msg": _jsonable(msg)}) + "\n")
            self._record_fh.flush()
        except Exception:
            pass

    # -- sending --
    def send_msg(self, msg):
        if self.connection_refused or self._stopped:
            return False
        self.outbox.append(msg)
        self._outbox_event.set()
        self._record("out", msg) if msg.get("type") == "intent" else None
        return True

    def send_intent(self, intent) -> bool:
        t = intent.get("type")
        if t in ("attack", "boat"):
            troops = intent.get("troops")
            if troops is not None and not is_sendable_troops(troops):
                log.error("dropped %s intent with invalid troops: %r", t, troops)
                return False
        if t == "mark_disconnected":
            log.error("refusing server-internal mark_disconnected intent from client")
            return False
        return self.send_msg({"type": "intent", "intent": intent})

    def send_hash(self, tick, hash_value):
        return self.send_msg({"type": "hash", "hash": float(hash_value), "turnNumber": int(tick)})

    def send_winner(self, winner, all_players_stats):
        m = {"type": "winner", "allPlayersStats": all_players_stats}
        if winner is not None:
            m["winner"] = winner
        return self.send_msg(m)

    def send_live_stats(self, stats):
        return self.send_msg({"type": "live_stats", "stats": stats})

    def send_spectate(self, spectator: bool):
        self.spectator = spectator
        return self.send_msg({"type": "spectate", "spectator": bool(spectator)})

    async def _sender_loop(self):
        while not self._stopped:
            if not self.outbox:
                self._outbox_event.clear()
                try:
                    await asyncio.wait_for(self._outbox_event.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                continue
            ws = self.ws
            if ws is None or self.ws_closed(ws):
                await asyncio.sleep(0.05)
                continue
            msg = self.outbox[0]
            handshake = msg.get("type") in ("join", "rejoin", "ping")
            if not handshake and not self.session_ready:
                await asyncio.sleep(0.02)
                continue
            self.outbox.popleft()
            try:
                data = encode_client_message(msg, self.ctx)
            except (ZbEncodeError, ValueError) as e:
                if msg.get("type") in ("winner", "live_stats"):
                    # stats records can carry nation ids outside the strict ID
                    # shape; TS clients hit the same zod parse server-side, so
                    # retry structural-only rather than dropping the vote.
                    try:
                        data = encode_client_message(msg, self.ctx, strict=False)
                        log.warning("sent %s with strict=False after: %s", msg.get("type"), e)
                    except Exception as e2:
                        log.error("dropping unencodable %s message: %s", msg.get("type"), e2)
                        continue
                else:
                    log.error("dropping unencodable %s message: %s", msg.get("type"), e)
                    continue
            try:
                await ws.send(data)
            except Exception as e:
                log.warning("send failed (%s); requeueing %s", e, msg.get("type"))
                self.outbox.appendleft(msg)
                await asyncio.sleep(0.1)

    @staticmethod
    def ws_closed(ws) -> bool:
        return getattr(ws, "close_code", None) is not None

    async def _ping_loop(self):
        while not self._stopped:
            await asyncio.sleep(5.0)
            ws = self.ws
            if ws is None or self.ws_closed(ws) or self.connection_refused:
                continue
            msg = {"type": "ping", "sentAt": int(time.monotonic() * 1000)}
            try:
                await ws.send(encode_client_message(msg, self.ctx))
            except Exception:
                pass

    def _join_msg(self):
        if not self.joined_ever:
            m = {
                "type": "join", "token": self.token, "gameID": self.game_id,
                "username": self.username, "clanTag": self.clan_tag,
                "turnstileToken": self.turnstile_token,
                "gitCommit": self.git_commit, "platform": self.platform, "device": self.device,
            }
            if self.cosmetics is not None:
                m["cosmetics"] = self.cosmetics
            if self.spectator is not None:
                m["spectator"] = bool(self.spectator)
            return m
        return {"type": "rejoin", "gameID": self.game_id, "lastTurn": self.turns_seen,
                "token": self.token, "gitCommit": self.git_commit}

    # -- main loop --
    async def run(self):
        if self.record_path:
            self.record_path.parent.mkdir(parents=True, exist_ok=True)
            self._record_fh = open(self.record_path, "a", encoding="utf-8")
        self._ping_task = asyncio.create_task(self._ping_loop())
        self._sender_task = asyncio.create_task(self._sender_loop())
        attempts = 0
        try:
            while not self._stopped and not self.connection_refused:
                redirect_to = await self._connect_once()
                if self._stopped or self.connection_refused:
                    break
                if redirect_to is not None:
                    self.game_id = redirect_to
                    self.joined_ever = False
                    self.has_been_admitted = False
                    self.ctx = None
                    self.session_ready = False
                    self.turns_seen = 0
                    attempts = 0
                    continue
                if self._turnstile_retry_pending:
                    self._turnstile_retry_pending = False
                    attempts = 0
                    continue
                if attempts >= self.RECONNECT_MAX_ATTEMPTS:
                    log.warning("giving up after %d reconnect attempts", attempts)
                    self.connection_refused = True
                    break
                attempts += 1
                delay = reconnect_delay(attempts, self.rng)
                log.info("reconnect attempt %d/%d in %d ms", attempts,
                         self.RECONNECT_MAX_ATTEMPTS, delay)
                if delay:
                    await asyncio.sleep(delay / 1000.0)
        finally:
            self.ended.set()
            for t in (self._ping_task, self._sender_task):
                if t:
                    t.cancel()
            if self._record_fh:
                self._record_fh.close()

    async def _connect_once(self):
        """One connection. Returns redirect target game id, or None."""
        ep = self.endpoint_resolver(self.game_id)
        url = ep.ws_url(self.game_id)
        log.info("connecting %s", url)
        try:
            ws = await ws_connect(url, max_size=2**26, open_timeout=20)
        except Exception as e:
            log.warning("connect failed: %s", e)
            await asyncio.sleep(0.2)
            return None
        self.ws = ws
        self.session_ready = False
        self.outbox.append(self._join_msg())
        self.joined_ever = True
        self._outbox_event.set()
        self._consecutive_decode_errors = 0
        try:
            while not self._stopped and not self.connection_refused:
                try:
                    data = await ws.recv()
                except ConnectionClosed as e:
                    code = e.rcvd.code if e.rcvd else 1006
                    reason = e.rcvd.reason if e.rcvd else ""
                    self.close_code, self.close_reason = code, reason
                    log.info("socket closed code=%s reason=%r terminal=%s",
                             code, reason, is_terminal_close(code))
                    if await self._handle_close(code, reason):
                        return None  # turnstile retry pending
                    return None
                if isinstance(data, str):
                    self._on_decode_error(len(data.encode()), "text frame (binary only)")
                    continue
                redirect = await self._handle_frame(data)
                if redirect is not None:
                    try:
                        await ws.close(code=1000)
                    except Exception:
                        pass
                    return redirect
                if self._consecutive_decode_errors >= 3:
                    log.error("3 consecutive decode errors; reconnecting (schema drift?)")
                    try:
                        await ws.close(code=1002, reason="decode errors")
                    except Exception:
                        pass
                    return None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("recv loop ended: %s", e)
        finally:
            self.ws = None
            self.session_ready = False
        return None

    async def _handle_close(self, code, reason) -> bool:
        """Returns True if a Turnstile retry was arranged."""
        if self._stopped:
            self.connection_refused = True
            return False
        if is_terminal_close(code):
            if code == 1000:
                self.connection_refused = True
                return False
            if (code == 4001 and reason in TURNSTILE_REASONS
                    and not self.has_been_admitted and not self._retried_turnstile
                    and self.turnstile_refresh is not None):
                self._retried_turnstile = True
                try:
                    fresh = self.turnstile_refresh()
                    if inspect.isawaitable(fresh):
                        fresh = await fresh
                except Exception as e:
                    log.error("turnstile refresh failed: %s", e)
                    fresh = None
                if fresh:
                    self.turnstile_token = fresh
                    self._turnstile_retry_pending = True
                    log.info("retrying join once with fresh Turnstile token (user-supplied)")
                    self.joined_ever = False
                    return True
            self.connection_refused = True
            return False
        return False

    async def _handle_frame(self, data: bytes):
        """Returns redirect game id or None."""
        try:
            msg = decode_server_message(data, self.ctx)
        except (ZbDecodeError, ZbEncodeError, ValueError, IndexError, struct.error) as e:
            self._on_decode_error(len(data), e)
            return None
        self.frames_received += 1
        self._consecutive_decode_errors = 0
        self.session_ready = True
        t = msg.get("type")
        if t == "redirect":
            src = self.game_id
            if src in self._redirect_latches:
                log.error("second pool redirect from %s; refusing (latched)", src)
                self.connection_refused = True
                self.close_reason = "close_reason.pool_redirect"
                return None
            self._redirect_latches.add(src)
            log.info("pool redirect %s -> %s (following once)", src, msg["gameID"])
            return msg["gameID"]
        if t == "start":
            self.ctx = create_game_wire_context(msg["gameStartInfo"]["players"])
            self.game_start_info = msg["gameStartInfo"]
            if msg.get("myClientID"):
                self.my_client_id = msg["myClientID"]
            self.has_been_admitted = True
            self.admitted.set()
            self.started.set()
            for past in msg.get("turns") or []:
                self._note_turn(past)
        elif t == "lobby_info":
            self.lobby_info = msg["lobby"]
            self.my_client_id = msg["myClientID"]
            self.has_been_admitted = True
            self.admitted.set()
        elif t == "turn":
            self._note_turn(msg["turn"])
        elif t == "error":
            self.server_git_commit = msg.get("gitCommit")
            if msg.get("error") == "version_mismatch":
                log.error(
                    "VERSION MISMATCH: server commit=%s ours=%s (schema-commit mismatch; "
                    "wire has no version byte, frames may mis-decode). Pass --git-commit "
                    "with the server commit or update the client pin.",
                    msg.get("gitCommit"), self.git_commit)
                if not self.allow_version_mismatch:
                    self.connection_refused = True
                    self.close_reason = "version_mismatch"
        self._record("in", msg)
        if self.on_message:
            r = self.on_message(msg)
            if inspect.isawaitable(r):
                await r
        return None

    def _note_turn(self, turn):
        n = turn.get("turnNumber", 0)
        if n > self.turns_seen:
            self.turns_seen = n
        self.turn_queue.put_nowait(turn)
        if self.on_turn:
            r = self.on_turn(turn)
            if inspect.isawaitable(r):
                asyncio.ensure_future(r)

    def _on_decode_error(self, size, err):
        self.decode_errors += 1
        self._consecutive_decode_errors += 1
        log.error("decode error on %s-byte frame (%s); total=%d", size, err, self.decode_errors)

    async def stop(self):
        self._stopped = True
        self.connection_refused = True
        ws, self.ws = self.ws, None
        if ws is not None and not self.ws_closed(ws):
            try:
                await ws.close(code=1000)
            except Exception:
                pass
        self.ended.set()


class LobbyClient:
    """Public lobby socket: wss://host/wN/lobbies?platform=web, no dict ctx."""

    def __init__(self, *, endpoint, on_message=None, platform="web", rng=None):
        self.endpoint = endpoint
        self.on_message = on_message
        self.platform = platform
        self.rng = rng or random.Random()
        self.queue: asyncio.Queue = asyncio.Queue()
        self._stopped = False
        self.last_full = None
        self.decode_errors = 0

    async def run(self, max_messages=None):
        count = 0
        attempts = 0
        while not self._stopped:
            wp = f"w{self.rng.randrange(self.endpoint.num_workers)}"
            url = f"{self.endpoint.ws_base}/{wp}/lobbies?platform={self.platform}"
            try:
                async with ws_connect(url, max_size=2**24, open_timeout=20) as ws:
                    attempts = 0
                    log.info("lobby socket %s", url)
                    while not self._stopped:
                        data = await ws.recv()
                        if isinstance(data, str):
                            self.decode_errors += 1
                            continue
                        try:
                            msg = decode_lobby_message(data)
                        except Exception as e:
                            self.decode_errors += 1
                            log.error("lobby decode error (%s)", e)
                            continue
                        attempts = 0
                        if msg.get("type") == "full":
                            self.last_full = msg
                        self.queue.put_nowait(msg)
                        if self.on_message:
                            r = self.on_message(msg)
                            if inspect.isawaitable(r):
                                await r
                        count += 1
                        if max_messages and count >= max_messages:
                            self._stopped = True
                            break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("lobby socket closed: %s", e)
            if self._stopped:
                break
            attempts += 1
            if attempts > 10:
                break
            await asyncio.sleep(reconnect_delay(attempts, self.rng) / 1000.0 + 0.2)

    async def stop(self):
        self._stopped = True


async def fetch_lobby_snapshot(endpoint, timeout_msgs=1, wait_s=8.0) -> dict | None:
    """One-shot: connect, return first full message."""
    client = LobbyClient(endpoint=endpoint)
    got = {}

    async def take():
        while True:
            msg = await client.queue.get()
            if msg.get("type") == "full":
                got["msg"] = msg
                client._stopped = True
                return

    task = asyncio.create_task(client.run())
    take_task = asyncio.create_task(take())
    try:
        await asyncio.wait_for(take_task, timeout=wait_s)
    except asyncio.TimeoutError:
        pass
    finally:
        client._stopped = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return got.get("msg")
