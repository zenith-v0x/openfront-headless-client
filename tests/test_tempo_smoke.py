"""Opt-in sidecar smoke run for TempoBot.

Set OPENFRONT_TEMPO_SMOKE=1 to run it (needs the Node sidecar bundle and
the reference OpenFrontIO clone, like tests/test_integration_mock.py needs
vecgen deps). Drives ~240 real engine ticks on Onion through TempoBot and
asserts it emits intents without crashing.
"""
import asyncio
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("OPENFRONT_TEMPO_SMOKE") != "1",
    reason="set OPENFRONT_TEMPO_SMOKE=1 (needs sidecar + reference clone)")


def test_tempo_sidecar_smoke():
    from openfront_client.engine_bridge import EngineBridge
    from openfront_client.strategy import State, TempoBot

    me = "Ab3dEf7H"
    gsi = {
        "gameID": "aAb3dEf7H9", "lobbyCreatedAt": 1700000000000,
        "config": {"gameMap": "Onion", "difficulty": "Medium",
                   "donateGold": False, "donateTroops": False,
                   "gameType": "Private", "gameMode": "Free For All",
                   "gameMapSize": "Normal", "nations": 0, "bots": 5,
                   "infiniteGold": False, "infiniteTroops": False,
                   "instantBuild": False, "randomSpawn": False},
        "players": [{"clientID": me, "username": "TempoBot", "clanTag": None,
                     "isLobbyCreator": True}],
    }

    async def run():
        bridge = EngineBridge()
        await bridge.start()
        try:
            for _ in range(100):
                if bridge.ready:
                    break
                await asyncio.sleep(0.1)
            await bridge.init(gsi, me)
            info = await bridge.query("map_info")
            width = int(info["width"]); height = int(info["height"])
            cand = await bridge.query("spawn_candidates", limit=400)
            bot = TempoBot(seed=0)
            summary = {"own": None, "players": []}
            emitted = []
            buildables, border_owners = [], {}
            growth = {}
            for tick in range(1, 1201):
                if tick % 22 == 0:
                    kw = {}
                    own_p = next((p for p in summary["players"]
                                  if p.get("clientID") == me), None)
                    if own_p and isinstance(own_p.get("spawnTile"), int):
                        kw = {"x": own_p["spawnTile"] % width,
                              "y": own_p["spawnTile"] // width}
                    buildables = await bridge.query(
                        "player_buildables", clientID=me, **kw) or []
                if tick % 60 == 0:
                    bt = await bridge.query("player_border_tiles", clientID=me)
                    tiles = (bt or {}).get("borderTiles") or []
                    stride = max(1, len(tiles) // 256)
                    sample = tiles[::stride][:256]
                    # borderTiles are our own tiles; count their neighbors
                    neigh, seen = [], set()
                    for t in sample:
                        x, y = t % width, t // width
                        for n in ([t - 1] if x > 0 else []) + ([t + 1] if x < width - 1 else []) \
                                + ([t - width] if y > 0 else []) + ([t + width] if y < height - 1 else []):
                            if n not in seen:
                                seen.add(n); neigh.append(n)
                    owners = await bridge.query("tile_owners", tiles=neigh[:2048])
                    border_owners = {}
                    for o in owners:
                        k = o.get("ownerClientID")
                        border_owners[k] = border_owners.get(k, 0) + 1
                state = State(tick=tick, own=summary.get("own"),
                              players=summary.get("players") or [],
                              client_id=me, spawn_candidates=cand.get("candidates") or [],
                              map_width=width, border_owners=border_owners,
                              buildables=buildables,
                              spawned=bool(summary.get("own")
                                           and summary["own"].get("hasSpawned")))
                intents = bot.decide(state) or []
                emitted += [i["type"] for i in intents]
                stamped = [{**i, "clientID": me} for i in intents]
                out = await bridge.turn({"turnNumber": tick, "intents": stamped})
                last = out.get("last") or {}
                if last and not last.get("error"):
                    summary = last
                    own = last.get("own") or {}
                    if own.get("hasSpawned"):
                        rec = (own.get("tilesOwned"), own.get("troops"), own.get("gold"))
                        growth.setdefault("first", rec)
                        growth["last"] = rec
            print(f"smoke growth: first(post-spawn)={growth.get('first')} "
                  f"last={growth.get('last')} posture={bot.posture}")
            print(f"smoke emitted: {sorted(set(emitted))} count={len(emitted)}")
            return emitted, bot.posture, growth
        finally:
            await bridge.stop()

    emitted, posture, growth = asyncio.run(run())
    assert emitted, "TempoBot emitted no intents in 1200 ticks"
    assert "spawn" in emitted
    assert "attack" in emitted  # terra claims past the spawn footprint
    assert "build_unit" in emitted  # economy starts once gold allows
    assert posture in ("claim", "stockpile", "press", "brace", "finish")
    # Regression guard for the early-game stall: territory must actually
    # grow past the spawn footprint within the run.
    assert growth.get("first") and growth.get("last"), growth
    assert growth["last"][0] > growth["first"][0], (
        f"tiles did not grow: first={growth['first']} last={growth['last']}")
    assert growth["last"][1] >= growth["first"][1], (
        f"troops shrank: first={growth['first']} last={growth['last']}")
