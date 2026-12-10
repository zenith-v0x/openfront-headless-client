"""Strategy brain. Deterministic (seeded RNG), pluggable via Strategy protocol.

The runner feeds a `State` built from the engine sidecar tick summary plus
throttled on-demand queries (spawn candidates, border-tile owners, buildables).
decide() is synchronous and pure-ish: all engine queries happen in the runner
and are passed in via State fields, so strategies are unit-testable offline.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Protocol

from . import intents as I


@dataclass
class State:
    tick: int
    own: dict | None                 # sidecar own summary (None pre-discovery)
    players: list = field(default_factory=list)   # sidecar player summaries
    config: dict = field(default_factory=dict)
    client_id: str | None = None
    spawn_candidates: list = field(default_factory=list)  # [{tile,x,y}]
    map_width: int = 0
    border_owners: dict = field(default_factory=dict)     # clientID -> border tile count; None key = terra nullius
    buildables: list = field(default_factory=list)        # player_buildables result
    winner: dict | None = None
    in_spawn_phase: bool = False
    spawned: bool = False
    # Full sidecar `rl_obs` snapshot (exact tile grids + entities + legality)
    # for observation-hungry strategies (openfront-ai ONNX policy). None unless
    # the strategy sets wants_rl_obs and the runner queried it this tick.
    rl_obs: dict | None = None


class Strategy(Protocol):
    name: str

    def decide(self, state: State) -> list[dict]:
        ...


def _wrap_dist(a, b, width):
    dx = abs(a[0] - b[0])
    if width:
        dx = min(dx, width - dx)
    return dx + abs(a[1] - b[1])


def pick_spawn(state: State, rng: random.Random, avoid_tiles: list[tuple[int, int]]) -> dict | None:
    cands = state.spawn_candidates
    if not cands:
        return None
    occupied = [(p["spawnTile"] % state.map_width, p["spawnTile"] // state.map_width)
                for p in state.players
                if p.get("hasSpawned") and p.get("spawnTile") is not None and state.map_width]
    occupied += avoid_tiles
    best, best_score = None, -1
    sample = cands if len(cands) <= 300 else rng.sample(cands, 300)
    for c in sample:
        pos = (c["x"], c["y"])
        mind = min((_wrap_dist(pos, o, state.map_width) for o in occupied), default=10**9)
        score = mind + rng.random() * 2  # tie-break jitter, seeded
        if score > best_score:
            best, best_score = c, score
    return best


BUILD_ORDER = ["City", "Factory", "Port", "Defense Post", "SAM Launcher", "Missile Silo"]


class AggressiveBot:
    name = "aggressive"

    def __init__(self, seed=0, attack_ratio=0.55, decide_every=3, build_every=25,
                 border_every=60, alliance_every=800, min_troops_to_attack=2000.0):
        self.rng = random.Random(seed)
        self.attack_ratio = attack_ratio
        self.decide_every = decide_every
        self.build_every = build_every
        self.border_every = border_every
        self.alliance_every = alliance_every
        self.min_troops_to_attack = min_troops_to_attack
        self._failed_spawns: list[tuple[int, int]] = []
        self._last_spawn_try = -100
        self._allied_requested: set[str] = set()
        self._target_cooldown: dict[str, int] = {}

    # -- spawn --
    def _spawn_intent(self, state: State):
        if state.spawned or state.tick - self._last_spawn_try < 12:
            return []
        if self._last_spawn_try >= 0 and getattr(self, "_last_spawn_tile", None) is not None:
            # previous pick did not take (still not spawned): avoid it next round
            self._failed_spawns.append(self._last_spawn_tile)
        cand = pick_spawn(state, self.rng, self._failed_spawns)
        if cand is None:
            return []
        self._last_spawn_try = state.tick
        self._last_spawn_tile = (cand["x"], cand["y"])
        return [I.spawn(cand["tile"])]

    def note_spawn_failed(self, state: State):
        # runner calls this when spawn retries exhaust ticks without spawning
        if state.spawn_candidates and self._last_spawn_try >= 0:
            pass

    # -- attacks --
    def _reserve_frac(self, state: State) -> float:
        total_tiles = sum(p.get("tilesOwned", 0) for p in state.players) or 1
        share = (state.own or {}).get("tilesOwned", 0) / total_tiles if state.players else 0
        return min(0.5, 0.15 + 0.35 * share)  # grows late-game

    def _attack_intents(self, state: State):
        own = state.own or {}
        troops = float(own.get("troops") or 0)
        if troops < self.min_troops_to_attack:
            return []
        reserve = troops * self._reserve_frac(state)
        send = troops * self.attack_ratio
        if send <= 0 or not math.isfinite(send):
            return []
        out = []
        # cancel retreating attacks
        for a in own.get("attacks", []):
            if a.get("retreating"):
                out.append(I.cancel_attack(a["id"]))
        active_targets = {a.get("targetClientID") for a in own.get("attacks", []) if not a.get("retreating")}
        owners = state.border_owners or {}
        by_client = {p.get("clientID"): p for p in state.players if p.get("clientID")}
        allies = set(own.get("allies") or [])
        my_team = own.get("team")
        # weakest adjacent player first; terra nullius when no player target or early expansion quota
        player_targets = []
        for cid, count in owners.items():
            if cid is None or cid == state.client_id or cid in allies or cid in active_targets:
                continue
            p = by_client.get(cid)
            if not p or not p.get("isAlive"):
                continue
            if my_team is not None and p.get("team") == my_team:
                continue
            if state.tick < self._target_cooldown.get(cid, 0):
                continue
            player_targets.append((float(p.get("troops") or 0), cid))
        player_targets.sort()
        # keep a troop buffer: only attack weaker/equal foes with the sendable chunk
        terra = owners.get(None, 0)
        if player_targets and player_targets[0][0] <= troops * 1.2:
            _t, cid = player_targets[0]
            out.append(I.attack(cid, send))
            self._target_cooldown[cid] = state.tick + 150
        elif terra:
            out.append(I.attack(None, send))
        return out

    # -- economy --
    def _build_intents(self, state: State):
        own = state.own or {}
        try:
            gold = int(own.get("gold") or 0)
        except (TypeError, ValueError):
            return []
        disabled = set(state.config.get("disabledUnits") or [])
        out = []
        bus = {b.get("type"): b for b in state.buildables or []}
        # upgrades first when very rich
        for b in state.buildables or []:
            up = b.get("canUpgrade")
            costs = b.get("upgradeCosts") or []
            if up not in (False, None) and costs:
                amount = 0
                total = 0
                for n, c in enumerate(costs, start=1):
                    ci = int(c)
                    if total + ci <= gold // 2:
                        total += ci
                        amount = n
                if amount >= 3 and gold > int(costs[0]) * 4:
                    out.append(I.upgrade_structure(b["type"], int(up), amount))
                    gold -= total
                    break
        for want in BUILD_ORDER:
            if len(out) >= 2:
                break
            if want in disabled:
                continue
            b = bus.get(want)
            if not b or b.get("canBuild") in (False, None):
                continue
            cost = int(b.get("cost") or 0)
            if cost <= 0 or gold < cost * 2:  # keep a gold buffer
                continue
            out.append(I.build_unit(want, int(b["canBuild"])))
            gold -= cost
        return out

    # -- boats / warships --
    def _naval_intents(self, state: State):
        own = state.own or {}
        troops = float(own.get("troops") or 0)
        out = []
        warships = [u for u in own.get("units", []) if u.get("type") == "Warship"] or \
                   [u for u in own.get("ownUnits", []) if u.get("type") == "Warship"]
        by_client = {p.get("clientID"): p for p in state.players if p.get("clientID")}
        enemies = [p for p in state.players
                   if p.get("isAlive") and p.get("clientID") not in (state.client_id, None)
                   and p.get("clientID") not in set(own.get("allies") or [])]
        enemies.sort(key=lambda p: float(p.get("troops") or 0))
        if warships and enemies and state.map_width:
            dst = enemies[0].get("spawnTile")
            if isinstance(dst, int):
                out.append(I.move_warship([int(w["id"]) for w in warships[:5]], dst))
        # boat attack only when landlocked-ish: no terra/player border and rich
        if (not state.border_owners) and troops > 20000 and enemies and enemies[0].get("spawnTile") is not None:
            out.append(I.boat_attack(troops * 0.3, int(enemies[0]["spawnTile"])))
        return out

    # -- diplomacy --
    def _alliance_intents(self, state: State):
        cfg = state.config or {}
        if cfg.get("disableAlliances") is True or cfg.get("playerTeams"):
            return []
        mods = cfg.get("publicGameModifiers") or {}
        if mods.get("isAlliancesDisabled"):
            return []
        own = state.own or {}
        allies = set(own.get("allies") or [])
        cands = [p for p in state.players
                 if p.get("isAlive") and p.get("clientID") not in (state.client_id, None)
                 and p.get("clientID") not in allies
                 and p.get("clientID") not in self._allied_requested]
        if not cands:
            return []
        cands.sort(key=lambda p: -float(p.get("troops") or 0))
        pick = cands[0]["clientID"]
        self._allied_requested.add(pick)
        return [I.alliance_request(pick)]

    def decide(self, state: State) -> list[dict]:
        if state.winner:
            return []
        if not state.spawned and state.own is not None and not state.own.get("hasSpawned", False):
            return self._spawn_intent(state)
        if not state.spawned and state.own is None:
            return self._spawn_intent(state)
        out: list[dict] = []
        if state.tick % self.decide_every == 0:
            out += self._attack_intents(state)
        if state.tick % self.build_every == 0:
            out += self._build_intents(state)
        if state.tick % 50 == 0:
            out += self._naval_intents(state)
        if self.alliance_every and state.tick > 0 and state.tick % self.alliance_every == 0:
            out += self._alliance_intents(state)
        return out


class PassiveBot(AggressiveBot):
    name = "passive"

    def _attack_intents(self, state: State):
        own = state.own or {}
        troops = float(own.get("troops") or 0)
        if troops < 1000 or not (state.border_owners or {}).get(None):
            return []
        return [I.attack(None, troops * 0.5)]

    def _build_intents(self, state: State):
        st = State(tick=state.tick, own=state.own, players=state.players, config=state.config,
                   client_id=state.client_id, buildables=[b for b in state.buildables if b.get("type") == "City"])
        return super()._build_intents(st)


class BlindBot:
    """Degraded no-engine mode: no troops/map knowledge. Only emits a spawn
    if the caller supplies a candidate tile (e.g. recorded game), plus an
    optional fixed terra-nullius attack rhythm. Explicitly labeled degraded."""
    name = "blind"

    def __init__(self, spawn_tile=None, seed=0):
        self.spawn_tile = spawn_tile
        self.rng = random.Random(seed)
        self._spawned_attempted = False

    def decide(self, state: State) -> list[dict]:
        if self.spawn_tile is not None and not self._spawned_attempted and not state.spawned:
            self._spawned_attempted = True
            return [I.spawn(int(self.spawn_tile))]
        return []


class ManualStrategy:
    """Intents arrive as JSON lines on stdin (handled by CLI); decide drains the queue."""
    name = "manual"

    def __init__(self):
        self.inbox: list[dict] = []

    def feed(self, intent: dict):
        self.inbox.append(intent)

    def decide(self, state: State) -> list[dict]:
        out, self.inbox = self.inbox, []
        return out


def make_strategy(name: str, seed: int = 0, spawn_tile=None, **kwargs):
    if name == "aggressive":
        return AggressiveBot(seed=seed)
    if name == "passive":
        return PassiveBot(seed=seed)
    if name == "blind":
        return BlindBot(spawn_tile=spawn_tile, seed=seed)
    if name == "manual":
        return ManualStrategy()
    if name == "onnx-ai":
        # Optional sibling package (openfront_ai_model repo); core client
        # works without it, same opt-in pattern as cfsolve/curl/browser.
        try:
            from openfront_ai import ONNXPolicyStrategy
        except ImportError as e:
            raise ValueError(
                "strategy 'onnx-ai' needs the openfront_ai package: "
                "pip install -e ../openfront_ai_model (see its README)") from e
        return ONNXPolicyStrategy(seed=seed, **kwargs)
    raise ValueError(f"unknown strategy {name!r}")
