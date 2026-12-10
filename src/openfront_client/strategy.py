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


# ---------------------------------------------------------------------------
# TempoBot: original posture + weighted-scoring heuristic strategy.
#
# Own design, written from scratch for this client (no third-party source
# consulted). Idea in one line: keep an explicit "posture" (strategic mode)
# that shifts reserves, spending and aggression, and choose builds/targets
# by transparent weighted scores whose terms are documented at each site.
# All numbers below were picked by reasoning about the resource trade-offs
# in this engine (troop growth scales with tiles, defense posts multiply
# border strength, gold spent early compounds), not copied from anywhere.
# ---------------------------------------------------------------------------

def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


# Posture parameters. reserve = fraction of own troops held back by default;
# send = fraction of troops committed to one attack; score_floor = minimum
# target score to attack a player; gold_keep = spend only when gold covers
# cost * this multiple (a savings buffer; <1 means spend aggressively);
# foe_cap = never attack a player whose troops exceed ours * this.
TEMPO_POSTURES = {
    # Early land grab: free tiles are the cheapest income there is, so keep
    # a moderate reserve and send steady chunks at neutral land.
    "claim": dict(reserve=0.42, send=0.40, min_troops=1800, score_floor=0.20,
                  gold_keep=1.4, foe_cap=1.35, terra_send=0.45),
    # Pause and bank: high reserve and savings buffer while the economy
    # catches up; only near-certain targets are worth the risk.
    "stockpile": dict(reserve=0.58, send=0.22, min_troops=3200, score_floor=0.65,
                      gold_keep=2.2, foe_cap=1.25, terra_send=0.30),
    # We have a clearly weaker neighbor: commit more, keep less back, and
    # accept targets a scoring coin-flip would normally reject.
    "press": dict(reserve=0.28, send=0.62, min_troops=7000, score_floor=-0.15,
                  gold_keep=1.1, foe_cap=1.70, terra_send=0.35),
    # Under real threat or losing land: hold almost everything home, spend
    # savings on border defense, start no new fights against players.
    # (Claiming empty land is still allowed, at a reduced chunk: without
    # new tiles the troop cap never grows, so a pure holdback can soft-lock
    # an early game permanently. See _terra_send.)
    "brace": dict(reserve=0.78, send=0.0, min_troops=10 ** 18, score_floor=99.0,
                  gold_keep=0.7, foe_cap=0.0, terra_send=0.25),
    # Dominant share of the map: convert size into a closeout; keep only a
    # small home guard and attack almost any reachable foe.
    "finish": dict(reserve=0.18, send=0.72, min_troops=5000, score_floor=-0.40,
                   gold_keep=0.9, foe_cap=2.20, terra_send=0.30),
}

# Intrinsic value of a completed building, before saturation/cost/posture.
# Cities raise the troop cap directly (the binding late-game constraint),
# factories pay passive gold, ports only pay with trade routes, a silo is
# an option on a decisive strike, SAM/defense are insurance.
TEMPO_BUILD_BASE = {
    "City": 1.15, "Factory": 1.00, "Port": 0.90,
    "Defense Post": 0.55, "SAM Launcher": 0.65, "Missile Silo": 0.80,
}

# Per-posture emphasis multipliers for the same build types.
TEMPO_BUILD_MULT = {
    "claim":     {"City": 1.3, "Factory": 1.2, "Port": 1.0, "Defense Post": 0.5, "SAM Launcher": 0.4, "Missile Silo": 0.4},
    "stockpile": {"City": 1.4, "Factory": 1.5, "Port": 1.1, "Defense Post": 0.7, "SAM Launcher": 0.6, "Missile Silo": 0.7},
    "press":     {"City": 0.8, "Factory": 0.8, "Port": 0.9, "Defense Post": 0.9, "SAM Launcher": 0.9, "Missile Silo": 1.3},
    "brace":     {"City": 0.5, "Factory": 0.5, "Port": 0.4, "Defense Post": 2.4, "SAM Launcher": 1.6, "Missile Silo": 0.5},
    "finish":    {"City": 0.9, "Factory": 0.9, "Port": 1.0, "Defense Post": 1.2, "SAM Launcher": 1.2, "Missile Silo": 1.5},
}


class TempoBot:
    """Posture state machine + weighted build/target scoring.

    Postures (mine): claim / stockpile / press / brace / finish.
    Transition logic lives in _desired_posture; switches are rate-limited
    (240-tick dwell) except entering brace, so the bot does not oscillate
    between attack and build modes every few ticks.
    """

    name = "tempo"

    def __init__(self, seed=0):
        self.rng = random.Random(seed)
        self.posture = "claim"
        self._posture_since = -10 ** 9
        self._history: list[tuple[int, float, float]] = []  # (tick, tiles, troops)
        self._last_sample = -10 ** 9
        self._target_cooldown: dict[str, int] = {}
        self._terra_ready_at = 0
        self._pacted: set[str] = set()
        self._last_recall = -10 ** 9
        self._last_nuke = -10 ** 9
        self._last_boat = -10 ** 9
        self._spawn_try = -100
        self._spawn_avoid: list[tuple[int, int]] = []
        self._spawn_xy = None

    # -- metrics ------------------------------------------------------------
    def _metrics(self, state: State):
        own = state.own or {}
        players = state.players or []
        troops = float(own.get("troops") or 0)
        try:
            gold = int(own.get("gold") or 0)
        except (TypeError, ValueError):
            gold = 0
        tiles = float(own.get("tilesOwned") or 0)
        claimed = sum(float(p.get("tilesOwned") or 0) for p in players) or tiles or 1.0
        by_client = {p.get("clientID"): p for p in players if p.get("clientID")}
        allies = set(own.get("allies") or [])
        my_team = own.get("team")
        border = state.border_owners or {}
        frontier = sum(border.values()) or 0
        neighbors = []
        for cid, count in border.items():
            if cid is None or cid == state.client_id or cid in allies:
                continue
            p = by_client.get(cid)
            if not p or not p.get("isAlive"):
                continue
            if my_team is not None and p.get("team") == my_team:
                continue
            neighbors.append((cid, int(count), p))
        alive_foes = [p for p in players
                      if p.get("isAlive") and p.get("clientID") not in (state.client_id, None)
                      and p.get("clientID") not in allies
                      and not (my_team is not None and p.get("team") == my_team)]
        strongest = max((float(p.get("troops") or 0) for _, _, p in neighbors), default=0.0)
        weakest_p = min(((float(p.get("troops") or 0), p) for _, _, p in neighbors),
                        default=None)
        # territory trend vs a sample ~300 ticks ago (about 30 s of game)
        tiles_drop = 0.0
        for t_old, tiles_old, _ in reversed(self._history):
            if state.tick - t_old >= 250:
                if tiles_old > 0:
                    tiles_drop = max(0.0, (tiles_old - tiles) / tiles_old)
                break
        return {
            "own": own, "troops": troops, "gold": gold, "tiles": tiles,
            "share": tiles / claimed, "density": troops / max(tiles, 1.0),
            "neighbors": neighbors, "alive_foes": alive_foes,
            "strongest": strongest,
            "weakest_troops": weakest_p[0] if weakest_p else None,
            "terra": int(border.get(None, 0)), "frontier": frontier,
            "pressure": strongest / max(troops, 1.0) if neighbors else 0.0,
            "tiles_drop": tiles_drop, "by_client": by_client, "allies": allies,
        }

    def _desired_posture(self, m) -> str:
        # Brace first: a stronger border army plus visible land loss (or a
        # paper-thin defense over a big territory) means survival spending.
        if m["pressure"] >= 1.55 or m["tiles_drop"] >= 0.12 \
                or (m["density"] < 0.35 and m["tiles"] > 3000):
            return "brace"
        # Dominance closeout.
        if m["share"] >= 0.27 or (len(m["alive_foes"]) <= 2 and m["share"] >= 0.14):
            return "finish"
        # A border foe we out-troop by a wide margin is a free win window.
        if m["weakest_troops"] is not None and m["troops"] >= 9000 \
                and m["troops"] >= 1.4 * m["weakest_troops"]:
            return "press"
        # Cheap land still on the frontier.
        if m["terra"] > 0 and m["share"] < 0.25:
            return "claim"
        return "stockpile"

    def _update_posture(self, state: State, m) -> str:
        desired = self._desired_posture(m)
        if desired != self.posture:
            emergency = desired == "brace" or (
                self.posture == "brace" and m["pressure"] < 1.30
                and m["tiles_drop"] < 0.05)
            if emergency or state.tick - self._posture_since >= 240:
                self.posture = desired
                self._posture_since = state.tick
        return self.posture

    def _reserve_and_available(self, state: State, m):
        params = TEMPO_POSTURES[self.posture]
        troops = m["troops"]
        # Base holdback per posture, plus a threat surcharge that grows as
        # the strongest border neighbor approaches parity and beyond, plus
        # a small surcharge while we are actively losing land.
        reserve = troops * params["reserve"]
        reserve += troops * 0.22 * _clamp(m["pressure"] - 0.75, 0.0, 1.5)
        if m["tiles_drop"] > 0.06:
            reserve += troops * 0.12
        reserve = min(reserve, 0.86 * troops)
        committed = sum(float(a.get("troops") or 0)
                        for a in (m["own"].get("attacks") or []))
        return reserve, max(0.0, troops - reserve - committed)

    # -- spawn --------------------------------------------------------------
    def _spawn_intent(self, state: State):
        if state.spawned or state.tick - self._spawn_try < 12:
            return []
        if self._spawn_try >= 0 and self._spawn_xy is not None:
            self._spawn_avoid.append(self._spawn_xy)
        cand = pick_spawn(state, self.rng, self._spawn_avoid)
        if cand is None:
            return []
        self._spawn_try = state.tick
        self._spawn_xy = (cand["x"], cand["y"])
        return [I.spawn(cand["tile"])]

    # -- attack scoring -------------------------------------------------------
    def _target_score(self, state: State, m, player, border_count,
                      max_border, est_send) -> float:
        troops = m["troops"]
        et = float(player.get("troops") or 0)
        try:
            eg = float(int(player.get("gold") or 0))
        except (TypeError, ValueError):
            eg = 0.0
        # How much stronger we are than their standing army, in (-1, 1).
        strength_edge = _clamp((troops - et) / max(troops, 1.0), -1.0, 1.0)
        # Rich foes are worth conquering; poor foes are not. Log-scaled so
        # late-game inflation does not swamp the term.
        eco_lure = _clamp((math.log1p(eg) - math.log1p(m["gold"])) / 5.0, -1.0, 1.0)
        # Share of our frontier that touches them: more contact, easier war.
        contact = border_count / max_border if max_border else 0.0
        # Wrap-around distance between spawn points; closer is cheaper to
        # reach and reinforce.
        reach = 0.4
        own_spawn = next((p.get("spawnTile") for p in state.players
                          if p.get("clientID") == state.client_id), None)
        foe_spawn = player.get("spawnTile")
        if state.map_width and isinstance(own_spawn, int) and isinstance(foe_spawn, int):
            d = _wrap_dist((own_spawn % state.map_width, own_spawn // state.map_width),
                           (foe_spawn % state.map_width, foe_spawn // state.map_width),
                           state.map_width)
            reach = _clamp(1.0 - d / max(state.map_width, 1), 0.0, 1.0)
        # Bigger territories carry more income/troop-cap value.
        prize = _clamp(math.log((float(player.get("tilesOwned") or 0) + 1.0)
                                / (m["tiles"] + 1.0)), -1.0, 1.0)
        # Risk: send chunk smaller than their army invites a failed attack.
        risk = _clamp((et - est_send) / max(troops, 1.0), 0.0, 2.0)
        # A foe keeping almost nothing home is unusually cheap to take.
        soft = 0.35 if et < 0.35 * troops else 0.0
        return (1.6 * strength_edge + 0.7 * eco_lure + 0.5 * contact
                + 0.45 * reach + 0.5 * prize - 1.15 * risk + soft)

    def _rank_targets(self, state: State, m, est_send=None):
        params = TEMPO_POSTURES[self.posture]
        if est_send is None:
            _, est_send = self._reserve_and_available(state, m)
            est_send = min(est_send, m["troops"] * params["send"])
        active = {a.get("targetClientID") for a in (m["own"].get("attacks") or [])
                  if not a.get("retreating")}
        max_border = max((c for _, c, _ in m["neighbors"]), default=0)
        ranked = []
        for cid, count, p in m["neighbors"]:
            if cid in active or state.tick < self._target_cooldown.get(cid, 0):
                continue
            score = self._target_score(state, m, p, count, max_border, est_send)
            ranked.append({"score": score, "clientID": cid, "player": p})
        ranked.sort(key=lambda r: -r["score"])
        return ranked

    # Claiming undefended land is a different risk class from attacking an
    # armed player, so it gets its own gate (see _terra_send). The absolute
    # floors are deliberately tiny: an early spawn may field only a few
    # hundred troops above its home guard, and empty tiles are precisely
    # how the troop cap (hence future troops) grows. Gating claims behind
    # combat-grade floors soft-locks exactly that early game.
    TERRA_MIN_TROOPS = 300        # below this, regrow at home first
    TERRA_PRESSURE_MAX = 2.5      # neighbor >2.5x us: expansion invites death

    def _terra_send(self, state: State, m):
        """Troops we may send into terra nullius right now, or 0.

        Risk-scaled rather than count-scaled: the holdback for claims is
        capped (posture reserve smoothed down), grows only mildly with
        border pressure, and the send is a posture fraction of current
        troops. The only absolute gates are a minimal home force and a
        small minimum useful chunk (max(100, 3% of troops))."""
        params = TEMPO_POSTURES[self.posture]
        troops = m["troops"]
        if m["terra"] <= 0 or troops < self.TERRA_MIN_TROOPS:
            return 0.0
        if m["pressure"] >= self.TERRA_PRESSURE_MAX:
            return 0.0
        active = {a.get("targetClientID") for a in (m["own"].get("attacks") or [])
                  if not a.get("retreating")}
        if None in active or state.tick < self._terra_ready_at:
            return 0.0
        base = 0.50 if self.posture == "brace" else min(params["reserve"], 0.35)
        holdback = base + 0.10 * _clamp(m["pressure"] - 1.0, 0.0, 1.0)
        if m["tiles_drop"] > 0.06:
            holdback += 0.08
        holdback = min(holdback, 0.68)
        committed = sum(float(a.get("troops") or 0)
                        for a in (m["own"].get("attacks") or []))
        available = max(0.0, troops * (1.0 - holdback) - committed)
        send = min(troops * params["terra_send"], available)
        if send < max(100.0, 0.03 * troops):
            return 0.0
        return send

    def _attack_intents(self, state: State, m):
        params = TEMPO_POSTURES[self.posture]
        out = []
        for a in m["own"].get("attacks") or []:
            if a.get("retreating"):
                out.append(I.cancel_attack(a["id"]))
        if self.posture == "brace":
            # Recall the largest detached player attack once in a while so
            # its troops come home instead of dying far away.
            mine = [a for a in (m["own"].get("attacks") or [])
                    if not a.get("retreating") and a.get("targetClientID")]
            if mine and state.tick - self._last_recall >= 150:
                biggest = max(mine, key=lambda a: float(a.get("troops") or 0))
                out.append(I.cancel_attack(biggest["id"]))
                self._last_recall = state.tick
            # No return here: empty-land claims (own much lower gate) are
            # still allowed in brace, they are how the cap/troops recover.
        # --- armed-player attacks: combat-grade floor applies here only ---
        _, available = self._reserve_and_available(state, m)
        combat_send = min(m["troops"] * params["send"], available)
        best = None
        if combat_send >= max(params["min_troops"], 500) and combat_send > 0:
            ranked = self._rank_targets(state, m, est_send=combat_send)
            for r in ranked:
                et = float(r["player"].get("troops") or 0)
                if r["score"] >= params["score_floor"] \
                        and et <= m["troops"] * params["foe_cap"]:
                    best = r
                    break
        # --- terra nullius: independent, risk-scaled gate ---
        terra_send = self._terra_send(state, m)
        frontier = max(m["frontier"], 1)
        terra_score = 0.55 + 0.75 * (m["terra"] / frontier) \
            + (0.25 if self.posture == "claim" else 0.0)
        if best is not None and (terra_send <= 0 or best["score"] >= terra_score):
            out.append(I.attack(best["clientID"], combat_send))
            self._target_cooldown[best["clientID"]] = state.tick + 220
        elif terra_send > 0:
            out.append(I.attack(None, terra_send))
            self._terra_ready_at = state.tick + 90
        return out

    # -- build scoring --------------------------------------------------------
    def _build_caps(self, m) -> dict:
        tiles = m["tiles"]
        border_foes = len(m["neighbors"])
        return {
            "City": min(14, 2 + int(tiles // 2500)),
            "Factory": min(12, 2 + int(tiles // 3500)),
            "Port": min(5, 1 + int(tiles // 6000)),
            "Defense Post": min(12, 2 + border_foes * 2 + int(tiles // 8000)),
            "SAM Launcher": min(6, int(tiles // 9000)),
            "Missile Silo": 2 if self.posture == "finish" else 1,
        }

    def _build_score(self, entry, m, counts, caps) -> float | None:
        btype = entry.get("type")
        if btype not in TEMPO_BUILD_BASE:
            return None
        if entry.get("canBuild") in (False, None):
            return None
        count = int(counts.get(btype, 0))
        if count >= caps.get(btype, 0):
            return None
        cost = float(entry.get("cost") or 0)
        # Saturation: each extra copy of the same building is worth less.
        saturation = 1.0 / (1.0 + 0.55 * count)
        # Cheap buildings should usually win ties: same effect for less gold.
        cost_term = 1.0 / (1.0 + cost / 90000.0)
        mult = TEMPO_BUILD_MULT[self.posture].get(btype, 1.0)
        # First copies of the productive core are worth far more than later
        # ones (an economy with zero cities/factories earns almost nothing).
        core = 1.0
        if btype in ("City", "Factory"):
            core = 1.7 if count == 0 else 1.3 if count == 1 else 1.0
        # Border defense is worth more exactly when a stronger neighbor is
        # pressed against us.
        if btype == "Defense Post" and m["pressure"] > 0.8:
            mult *= 1.0 + (m["pressure"] - 0.8)
        return TEMPO_BUILD_BASE[btype] * saturation * cost_term * mult * core

    def _build_scores(self, state: State, m):
        counts = m["own"].get("unitCounts") or {}
        caps = self._build_caps(m)
        disabled = set(state.config.get("disabledUnits") or [])
        scored = []
        for entry in state.buildables or []:
            if entry.get("type") in disabled:
                continue
            s = self._build_score(entry, m, counts, caps)
            if s is not None:
                scored.append((s, entry))
        scored.sort(key=lambda x: -x[0])
        return scored

    def _build_intents(self, state: State, m):
        params = TEMPO_POSTURES[self.posture]
        gold = m["gold"]
        # Bulk-upgrade an existing productive building when cash is deep:
        # spend at most 30% of current gold, at least 2 levels to bother.
        if self.posture in ("stockpile", "press", "finish") and gold > 80000:
            for entry in state.buildables or []:
                up = entry.get("canUpgrade")
                costs = entry.get("upgradeCosts") or []
                if up in (False, None) or not costs:
                    continue
                amount = 0
                for n, c in enumerate(costs, start=1):
                    if float(c) <= gold * 0.30:
                        amount = n
                if amount >= 2:
                    return [I.upgrade_structure(entry["type"], int(up), amount)]
        # A savings buffer is pointless before the first productive
        # buildings exist (income is near zero, so waiting saves nothing);
        # spend freely until the core is started, then apply the buffer.
        counts = m["own"].get("unitCounts") or {}
        keep = params["gold_keep"]
        if not counts.get("City") and not counts.get("Factory"):
            keep = min(keep, 1.0)
        out = []
        for _score, entry in self._build_scores(state, m):
            if len(out) >= 2:
                break
            cost = float(entry.get("cost") or 0)
            if cost <= 0 or gold < cost * keep:
                continue
            out.append(I.build_unit(entry["type"], int(entry["canBuild"])))
            gold -= int(cost)
        return out

    # -- nuke / naval / diplomacy hooks ---------------------------------------
    def _nuke_intent(self, state: State, m):
        # One defensive-value strike at a time: only from press/finish, only
        # with a completed silo, only if a large gold buffer remains after.
        if self.posture not in ("press", "finish"):
            return []
        if state.tick - self._last_nuke < 1800:
            return []
        if int((m["own"].get("unitCounts") or {}).get("Missile Silo", 0)) < 1:
            return []
        disabled = set(state.config.get("disabledUnits") or [])
        entry = next((b for b in state.buildables or []
                      if b.get("type") == "Atom Bomb"), None)
        if entry is None or "Atom Bomb" in disabled or entry.get("canBuild") in (False, None):
            return []
        cost = float(entry.get("cost") or 0)
        if cost <= 0 or m["gold"] - cost < 100000:
            return []
        foes = [p for p in m["alive_foes"] if isinstance(p.get("spawnTile"), int)]
        if not foes:
            return []
        # Aim at the strongest enemy capital region: softening the leader
        # (or whoever menaces us most) buys more than sniping the weakest.
        target = max(foes, key=lambda p: float(p.get("troops") or 0))
        self._last_nuke = state.tick
        # The buildable entry only proves a launch is currently affordable/
        # enabled from our silos; the intent tile is the enemy target.
        return [I.build_unit("Atom Bomb", int(target["spawnTile"]),
                             rocket_direction_up=True)]

    def _naval_intents(self, state: State, m):
        own = m["own"]
        warships = [u for u in (own.get("ownUnits") or own.get("units") or [])
                    if u.get("type") == "Warship"]
        foes = [p for p in m["alive_foes"] if isinstance(p.get("spawnTile"), int)]
        if not foes:
            return []
        foes.sort(key=lambda p: float(p.get("troops") or 0))
        dst = int(foes[0]["spawnTile"])
        out = []
        if warships:
            out.append(I.move_warship([int(w["id"]) for w in warships[:4]], dst))
        # Amphibious landing only when land routes are closed (island start)
        # or in the closeout when no border target was ranked.
        land_closed = not state.border_owners
        if state.tick - self._last_boat >= 600 and m["troops"] > 25000 \
                and (land_closed or self.posture == "finish"):
            out.append(I.boat_attack(m["troops"] * 0.30, dst))
            self._last_boat = state.tick
        return out

    def _diplomacy_intents(self, state: State, m):
        cfg = state.config or {}
        if cfg.get("disableAlliances") is True or cfg.get("playerTeams"):
            return []
        if (cfg.get("publicGameModifiers") or {}).get("isAlliancesDisabled"):
            return []
        # Pact with the strongest border neighbor when it could plausibly
        # hurt us: removing the worst front matters more than the paper.
        cands = [(float(p.get("troops") or 0), cid) for cid, _, p in m["neighbors"]
                 if cid not in self._pacted]
        cands = [c for c in cands if c[0] >= 0.8 * m["troops"]]
        if not cands:
            return []
        cands.sort(reverse=True)
        pick = cands[0][1]
        self._pacted.add(pick)
        return [I.alliance_request(pick)]

    # -- main ------------------------------------------------------------------
    def decide(self, state: State) -> list[dict]:
        if state.winner:
            return []
        if not state.spawned and state.own is not None \
                and not state.own.get("hasSpawned", False):
            return self._spawn_intent(state)
        if not state.spawned and state.own is None:
            return self._spawn_intent(state)
        m = self._metrics(state)
        if not m["own"]:
            return []
        if state.tick - self._last_sample >= 40:
            self._history.append((state.tick, m["tiles"], m["troops"]))
            self._history = self._history[-40:]
            self._last_sample = state.tick
        self._update_posture(state, m)
        out: list[dict] = []
        if state.tick % 3 == 0:
            out += self._attack_intents(state, m)
        if state.tick % 22 == 0:
            out += self._build_intents(state, m)
        if state.tick % 50 == 0:
            out += self._naval_intents(state, m)
        if state.tick % 200 == 0:
            out += self._nuke_intent(state, m)
        if state.tick > 0 and state.tick % 700 == 0:
            out += self._diplomacy_intents(state, m)
        return out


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
    if name == "tempo":
        return TempoBot(seed=seed)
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
