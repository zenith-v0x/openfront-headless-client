"""Orchestrates transport + engine bridge + strategy for one game session."""
from __future__ import annotations

import asyncio
import logging
import time

from .strategy import State

log = logging.getLogger("openfront_client.runner")


class HeadlessPlayer:
    def __init__(self, transport, bridge, strategy, *, stop_on_death=True,
                 stop_after_winner=True, turn_timeout=30.0):
        self.transport = transport
        self.bridge = bridge            # EngineBridge or None (blind mode)
        self.strategy = strategy
        self.stop_on_death = stop_on_death
        self.stop_after_winner = stop_after_winner
        self.turn_timeout = turn_timeout
        self.all_turns: list[dict] = []
        self.summary = None
        self.winner_sent = False
        self.dead = False
        self._spawn_candidates = []
        self._map_width = 0
        self._map_height = 0
        self._border_owners: dict = {}
        self._buildables = []
        self._last_border_tick = -10**9
        self._last_build_tick = -10**9
        self._queries_ready = False
        self._rl_obs = None

    async def _ensure_queries(self, tick):
        if not self.bridge or self._queries_ready:
            if self.bridge and tick % 60 == 0:
                await self._refresh_border()
            if self.bridge and tick % 25 == 0:
                await self._refresh_buildables()
            return
        try:
            info = await self.bridge.query("map_info")
            self._map_width = int(info["width"])
            self._map_height = int(info["height"])
            cand = await self.bridge.query("spawn_candidates", limit=1200)
            self._spawn_candidates = cand.get("candidates") or []
            log.info("engine ready: map %sx%s land=%s spawn_candidates=%d",
                     info["width"], info["height"], info["numLandTiles"], len(self._spawn_candidates))
            self._queries_ready = True
            await self._refresh_border()
            await self._refresh_buildables()
        except Exception as e:
            log.warning("engine queries failed (continuing): %s", e)

    async def _refresh_border(self):
        cid = self.transport.my_client_id
        if not cid:
            return
        try:
            bt = await self.bridge.query("player_border_tiles", playerID=self._own_player_id(), clientID=cid)
            tiles = bt.get("borderTiles") or []
            stride = max(1, len(tiles) // 512)
            sample = tiles[::stride][:512]
            # playerBorderTiles are OUR owned border tiles; the actionable
            # frontier is their unowned/enemy neighbors. Count neighbor
            # owners (None key = terra nullius), not the border tiles
            # themselves (which are always ours).
            w, h = self._map_width, self._map_height
            if not w:
                return
            neighbors: list[int] = []
            seen: set[int] = set()
            for t in sample:
                x, y = t % w, t // w
                for n in ([t - 1] if x > 0 else []) + ([t + 1] if x < w - 1 else []) \
                        + ([t - w] if y > 0 else []) + ([t + w] if y < h - 1 else []):
                    if n not in seen:
                        seen.add(n)
                        neighbors.append(n)
            owners = await self.bridge.query("tile_owners", tiles=neighbors[:4096])
            counts: dict = {}
            for o in owners:
                k = o.get("ownerClientID")
                counts[k] = counts.get(k, 0) + 1
            if counts:
                self._border_owners = counts
        except Exception as e:
            log.debug("border query failed: %s", e)

    def _own_player_id(self):
        if self.summary and self.summary.get("own"):
            return self.summary["own"].get("id")
        return None

    async def _refresh_buildables(self):
        cid = self.transport.my_client_id
        if not cid:
            return
        # playerBuildables only reports canBuild tiles relative to a cursor
        # tile; without x/y every entry is canBuild=false. Anchor the probe
        # at our own spawn tile so strategies get real build options.
        kw = {}
        if self._map_width:
            for p in (self.summary or {}).get("players") or []:
                if p.get("clientID") == cid and isinstance(p.get("spawnTile"), int):
                    kw = {"x": p["spawnTile"] % self._map_width,
                          "y": p["spawnTile"] // self._map_width}
                    break
        try:
            self._buildables = await self.bridge.query(
                "player_buildables", playerID=self._own_player_id(), clientID=cid, **kw) or []
        except Exception as e:
            log.debug("buildables query failed: %s", e)

    def _state(self, tick) -> State:
        own = (self.summary or {}).get("own") if self.summary else None
        players = (self.summary or {}).get("players") or []
        gsi = self.transport.game_start_info or {}
        spawned = bool(own and own.get("hasSpawned")) or \
            any(p.get("clientID") == self.transport.my_client_id and p.get("hasSpawned") for p in players)
        return State(
            tick=tick, own=own, players=players,
            config=gsi.get("config") or {},
            client_id=self.transport.my_client_id,
            spawn_candidates=self._spawn_candidates,
            map_width=self._map_width,
            border_owners=self._border_owners,
            buildables=self._buildables,
            winner=(self.summary or {}).get("winner") if self.summary else None,
            spawned=spawned,
            rl_obs=self._rl_obs,
        )

    async def _maybe_live_stats(self, tick):
        cfg = (self.transport.game_start_info or {}).get("config") or {}
        if not cfg.get("liveStatsEnabled") or tick % 100 != 0 or not self.summary:
            return
        players = []
        for p in self.summary.get("players") or []:
            if not p.get("clientID"):
                continue
            players.append({
                "clientID": p["clientID"], "tilesOwned": int(p.get("tilesOwned") or 0),
                "troops": float(p.get("troops") or 0), "gold": str(p.get("gold") or "0"),
                "isAlive": bool(p.get("isAlive")), "team": p.get("team"),
                "killedBy": p.get("killedBy"), "deathPosition": p.get("deathPosition"),
            })
        if players:
            self.transport.send_live_stats({"turn": tick, "players": players})

    async def run(self, duration_s=None):
        transport_task = asyncio.create_task(self.transport.run())
        deadline = time.monotonic() + duration_s if duration_s else None
        try:
            # wait for start (or transport end)
            while not self.transport.started.is_set():
                if transport_task.done():
                    log.warning("transport ended before start (refused=%s reason=%s code=%s)",
                                self.transport.connection_refused, self.transport.close_reason, self.transport.close_code)
                    return
                if deadline and time.monotonic() > deadline:
                    return
                await asyncio.sleep(0.1)
            gsi = self.transport.game_start_info
            if self.bridge:
                try:
                    await self.bridge.start()
                    for _ in range(100):
                        if self.bridge.ready:
                            break
                        await asyncio.sleep(0.1)
                    res = await self.bridge.init(gsi, self.transport.my_client_id)
                    self.summary = {"own": res.get("own"), "players": []}
                    log.info("engine initialized: %s", res.get("map"))
                except Exception as e:
                    log.error("engine init failed (%s); continuing in DEGRADED blind mode "
                              "(no hash/victory votes, no map-aware strategy)", e)
                    self.bridge = None
                # turns bundled in the start frame are already queued in
                # transport.turn_queue and consumed by the loop below
            while not transport_task.done():
                if deadline and time.monotonic() > deadline:
                    log.info("duration reached; stopping")
                    break
                try:
                    turn = await asyncio.wait_for(self.transport.turn_queue.get(), timeout=min(self.turn_timeout, 5.0))
                except asyncio.TimeoutError:
                    if transport_task.done():
                        break
                    continue
                self.all_turns.append(turn)
                tick = int(turn.get("turnNumber", len(self.all_turns)))
                intents_out: list[dict] = []
                if self.bridge:
                    try:
                        res = await self.bridge.turn(turn)
                        summ = res.get("last") or (res.get("updates") or [{}])[-1]
                        if summ and summ.get("error"):
                            # deterministic engine crash for this config: restart+replay
                            # would hit the same tick; degrade instead of looping.
                            log.error("engine tick error at turn %s: %s; continuing blind from last good state",
                                      tick, summ["error"].get("errMsg"))
                            self.bridge = None
                        elif summ:
                            self.summary = summ
                    except Exception as e:
                        log.error("engine turn failed (%s); restarting sidecar and replaying %d turns", e, len(self.all_turns))
                        try:
                            await self.bridge.restart()
                            for past in self.all_turns[:-1]:
                                await self.bridge.turn(past)
                            res = await self.bridge.turn(turn)
                            summ = res.get("last") or {}
                            if summ:
                                self.summary = summ
                            self._queries_ready = False
                        except Exception as e2:
                            log.error("engine restart failed; continuing blind: %s", e2)
                            self.bridge = None
                if self.summary and self.summary.get("hash"):
                    h = self.summary["hash"]
                    self.transport.send_hash(h.get("tick", tick), h.get("hash"))
                if self.bridge:
                    await self._ensure_queries(tick)
                # Observation-hungry strategies (onnx-ai) opt in via
                # wants_rl_obs; query the exact-grid snapshot at their cadence.
                self._rl_obs = None
                if self.bridge and getattr(self.strategy, "wants_rl_obs", False):
                    every = int(getattr(self.strategy, "rl_obs_every_ticks", 15) or 15)
                    if tick % every == 0:
                        try:
                            self._rl_obs = await self.bridge.query("rl_obs", timeout=60.0)
                        except Exception as e:
                            log.error("rl_obs query failed at tick %d: %s", tick, e)
                state = self._state(tick)
                try:
                    intents_out = self.strategy.decide(state) or []
                except Exception as e:
                    log.error("strategy failed: %s", e)
                    intents_out = []
                for it in intents_out:
                    self.transport.send_intent(it)
                if self.bridge:
                    await self._maybe_live_stats(tick)
                # winner / death handling
                summ = self.summary or {}
                if summ.get("winner") and not self.winner_sent:
                    self.winner_sent = True
                    w = summ["winner"]
                    log.info("winner: %s", w.get("winner"))
                    self.transport.send_winner(w.get("winner"), w.get("allPlayersStats") or {})
                    if self.stop_after_winner:
                        break
                own = summ.get("own") or {}
                if own.get("hasSpawned") and not own.get("isAlive") and not self.dead:
                    self.dead = True
                    log.info("own player dead at tick %d", tick)
                    if self.stop_on_death:
                        break
        finally:
            await self.transport.stop()
            try:
                await asyncio.wait_for(transport_task, timeout=5)
            except asyncio.TimeoutError:
                transport_task.cancel()
            if self.bridge:
                await self.bridge.stop()
