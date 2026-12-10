import random

from openfront_client.discovery import (
    Cluster,
    ServerEntry,
    endpoint_for_letter,
    parse_cluster,
    pick_server,
    resolve_game_host,
)
from openfront_client.strategy import AggressiveBot, PassiveBot, State
from openfront_client.transport import is_terminal_close, reconnect_delay
from openfront_client.util import commits_match, simple_hash, version_matches


def cluster():
    return parse_cluster({
        "latest": "fdcc0a3e211fad86077a029a2d6a5346aa038615",
        "servers": {
            "a": {"host": "green.falk2.openfront.io", "numWorkers": 22, "version": "8981bf9c6de977b6f4102fc8880b68acee3fee6c", "state": "draining"},
            "b": {"host": "blue.falk3.openfront.io", "numWorkers": 22, "version": "fdcc0a3e211fad86077a029a2d6a5346aa038615", "state": "open"},
            "e": {"host": "blue.falk2.openfront.io", "numWorkers": 22, "version": "fdcc0a3e211fad86077a029a2d6a5346aa038615", "state": "fenced"},
        }})


def test_pick_open_over_draining_never_fenced():
    c = cluster()
    rng = random.Random(1)
    for _ in range(20):
        assert pick_server(c, "fdcc0a3e211fad86077a029a2d6a5346aa038615", rng) == "b"
    # older build matches draining a
    assert pick_server(c, "8981bf9c6de977b6f4102fc8880b68acee3fee6c", rng) == "a"
    # unknown build -> None (refuse to guess)
    assert pick_server(c, "5593bffd28beb3b8af6e5a84c4b4566c64bff059", rng) is None
    # DEV/desktop labels match anything -> open preferred
    assert pick_server(c, "DEV", rng) == "b"


def test_commits_match():
    assert commits_match("fdcc0a3", "fdcc0a3e211fad86077a029a2d6a5346aa038615")
    assert not commits_match("fdcc0a3", "8981bf9c6de977b6f4102fc8880b68acee3fee6c")
    assert version_matches("desktop", "anything")
    assert not version_matches("5593bffd28beb3b8af6e5a84c4b4566c64bff059", "fdcc0a3e211fad86077a029a2d6a5346aa038615")


def test_routing():
    c = cluster()
    servers = c.servers
    assert resolve_game_host("abc12345", servers, "b").kind == "own"  # 8-char legacy
    r = resolve_game_host("bqEwd8kyKh", servers, "b")
    assert r.kind == "own"
    r = resolve_game_host("aqEwd8kyKh", servers, "b")
    assert r.kind == "cross" and r.host == "green.falk2.openfront.io" and r.num_workers == 22
    assert resolve_game_host("zqEwd8kyKh", servers, "b").kind == "unknown-letter"
    ep = endpoint_for_letter(c, "b")
    gid = "bqEwd8kyKh"
    assert ep.worker_path(gid) == f"w{simple_hash(gid) % 22}"
    assert ep.ws_url(gid).startswith("wss://blue.falk3.openfront.io/w")


def test_reconnect_delay_schedule():
    rng = random.Random(7)
    assert reconnect_delay(1, rng) == 0
    # nominal 1000,2000,4000,... cap 15000, jitter 0.75..1.25
    for attempt, nominal in [(2, 1000), (3, 2000), (4, 4000), (10, 15000)]:
        for _ in range(20):
            d = reconnect_delay(attempt, rng)
            assert nominal * 0.75 - 1 <= d <= nominal * 1.25 + 1


def test_terminal_close():
    assert is_terminal_close(1000)
    assert is_terminal_close(1002)
    assert is_terminal_close(4001)
    assert is_terminal_close(4105)
    assert not is_terminal_close(1006)
    assert not is_terminal_close(1013)


def _state(**kw):
    base = dict(tick=0, own={"hasSpawned": False, "troops": 0, "gold": "0", "tilesOwned": 0,
                             "isAlive": False, "attacks": [], "allies": [], "allPlayersStats": {}},
                players=[], config={}, client_id="Ab3dEf7H",
                spawn_candidates=[{"tile": 100, "x": 10, "y": 10}, {"tile": 200, "x": 900, "y": 10}],
                map_width=1000, border_owners={}, buildables=[], spawned=False)
    base.update(kw)
    return State(**base)


def test_strategy_spawn_and_retry():
    bot = AggressiveBot(seed=3)
    st = _state(tick=0)
    out = bot.decide(st)
    assert out and out[0]["type"] == "spawn"
    first_tile = out[0]["tile"]
    # not yet spawned, next decide after interval picks a different-ish candidate (failed recorded)
    out2 = bot.decide(_state(tick=20))
    assert out2 and out2[0]["type"] == "spawn"
    assert out2[0]["tile"] != first_tile or len(bot._failed_spawns) >= 1


def test_strategy_attack_weakest_adjacent():
    bot = AggressiveBot(seed=1, decide_every=1)
    own = {"hasSpawned": True, "troops": 100000, "gold": "0", "tilesOwned": 100, "isAlive": True,
           "attacks": [], "allies": [], "team": None}
    players = [
        {"clientID": "Strong1X", "troops": 90000, "isAlive": True, "tilesOwned": 90, "team": None},
        {"clientID": "Weak1XYZ", "troops": 1000, "isAlive": True, "tilesOwned": 5, "team": None},
    ]
    st = _state(tick=3, own=own, players=players, spawned=True,
                border_owners={"Strong1X": 5, "Weak1XYZ": 5}, map_width=1000)
    out = bot.decide(st)
    attacks = [i for i in out if i["type"] == "attack"]
    assert attacks and attacks[0]["targetID"] == "Weak1XYZ"
    assert 0 < attacks[0]["troops"] <= 100000


def test_strategy_builds_within_gold():
    bot = AggressiveBot(seed=1, build_every=1, decide_every=1000)
    own = {"hasSpawned": True, "troops": 0, "gold": "1000000", "tilesOwned": 10, "isAlive": True,
           "attacks": [], "allies": [], "team": None}
    bus = [{"type": "City", "canBuild": 55, "canUpgrade": False, "cost": "100000"},
           {"type": "Factory", "canBuild": 56, "canUpgrade": False, "cost": "5000000"}]
    st = _state(tick=25, own=own, buildables=bus, spawned=True)
    out = bot.decide(st)
    builds = [i for i in out if i["type"] == "build_unit"]
    assert builds and builds[0]["unit"] == "City"