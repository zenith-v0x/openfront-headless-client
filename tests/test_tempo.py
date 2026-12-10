"""TempoBot (posture + weighted scoring) unit tests on synthetic States."""
import pytest

from openfront_client.strategy import State, TempoBot, make_strategy


def player(cid, troops, tiles, gold="10000", spawn=5010, alive=True, team=None):
    return {"clientID": cid, "troops": troops, "tilesOwned": tiles,
            "gold": str(gold), "isAlive": alive, "spawnTile": spawn,
            "team": team, "hasSpawned": True}


def make_state(tick=0, troops=20000, gold="200000", tiles=2000,
               foes=(), border=None, buildables=(), unit_counts=None,
               attacks=(), allies=()):
    own = {"troops": troops, "gold": gold, "tilesOwned": tiles,
           "hasSpawned": True, "isAlive": True, "team": None,
           "unitCounts": unit_counts or {}, "attacks": list(attacks),
           "allies": list(allies)}
    players = [player("ME", troops, tiles, gold=gold, spawn=500)] + list(foes)
    return State(tick=tick, own=own, players=players, config={},
                 client_id="ME", map_width=1000,
                 border_owners=border or {}, buildables=list(buildables),
                 spawned=True)


def buildable(btype, cost, tile=12345):
    return {"type": btype, "cost": cost, "canBuild": tile,
            "canUpgrade": False, "upgradeCosts": []}


# -- posture transitions -----------------------------------------------------

def test_posture_claim_with_free_land():
    bot = TempoBot(seed=0)
    foe = player("FOE", 16000, 20000)
    st = make_state(tick=0, foes=[foe], border={None: 60, "FOE": 40})
    bot.decide(st)
    assert bot.posture == "claim"


def test_posture_press_against_weak_neighbor():
    bot = TempoBot(seed=0)
    foe = player("FOE", 10000, 30000)
    st = make_state(tick=0, troops=40000, foes=[foe], border={"FOE": 50})
    bot.decide(st)
    assert bot.posture == "press"


def test_posture_brace_when_outmatched():
    bot = TempoBot(seed=0)
    foe = player("FOE", 50000, 3000)
    st = make_state(tick=0, troops=30000, foes=[foe], border={"FOE": 50})
    bot.decide(st)
    assert bot.posture == "brace"


def test_posture_finish_when_dominant():
    bot = TempoBot(seed=0)
    foe = player("FOE", 20000, 60000)
    st = make_state(tick=0, troops=40000, tiles=40000, foes=[foe],
                    border={"FOE": 50})
    bot.decide(st)
    assert bot.posture == "finish"


def test_posture_stockpile_when_no_free_land_or_opening():
    bot = TempoBot(seed=0)
    foe = player("FOE", 30000, 30000)
    st = make_state(tick=0, troops=20000, foes=[foe], border={"FOE": 50})
    bot.decide(st)
    assert bot.posture == "stockpile"


def test_posture_brace_on_land_loss_trend():
    bot = TempoBot(seed=0)
    bot._history = [(0, 10000, 30000)]
    bot._last_sample = -10 ** 9
    foe = player("FOE", 20000, 3000)
    # tiles fell 10000 -> 7000 (30%) over the sampled window
    st = make_state(tick=300, troops=30000, tiles=7000, foes=[foe],
                    border={"FOE": 50})
    bot.decide(st)
    assert bot.posture == "brace"


def test_posture_dwell_blocks_rapid_switch():
    bot = TempoBot(seed=0)
    weak = player("FOE", 10000, 30000)
    bot.decide(make_state(tick=0, troops=40000, foes=[weak], border={"FOE": 50}))
    assert bot.posture == "press"
    strong = player("FOE", 30000, 30000)
    # 10 ticks later the desired posture flips to stockpile, but the dwell
    # window keeps press.
    bot.decide(make_state(tick=10, troops=20000, foes=[strong], border={"FOE": 50}))
    assert bot.posture == "press"
    bot.decide(make_state(tick=300, troops=20000, foes=[strong], border={"FOE": 50}))
    assert bot.posture == "stockpile"


# -- build scoring -------------------------------------------------------------

def _scores(bot, state):
    m = bot._metrics(state)
    return bot._build_scores(state, m)


def test_build_ranking_first_core_buildings():
    bot = TempoBot(seed=0)
    entries = [buildable("City", 10000), buildable("Factory", 8000),
               buildable("Defense Post", 5000), buildable("Port", 20000),
               buildable("SAM Launcher", 30000), buildable("Missile Silo", 50000)]
    st = make_state(buildables=entries)
    ranked = [e["type"] for _, e in _scores(bot, st)]
    assert ranked[0] == "City"
    assert ranked[1] == "Factory"


def test_build_ranking_saturation_demotes_owned_types():
    bot = TempoBot(seed=0)
    entries = [buildable("City", 10000), buildable("Factory", 8000)]
    st = make_state(tiles=30000, buildables=entries,
                    unit_counts={"City": 10, "Factory": 0})
    ranked = [e["type"] for _, e in _scores(bot, st)]
    assert ranked[0] == "Factory"


def test_build_ranking_defense_wins_under_pressure():
    bot = TempoBot(seed=0)
    bot.posture = "brace"
    entries = [buildable("City", 10000), buildable("Defense Post", 5000)]
    foe = player("FOE", 50000, 3000)
    st = make_state(troops=30000, foes=[foe], border={"FOE": 80},
                    buildables=entries)
    ranked = [e["type"] for _, e in _scores(bot, st)]
    assert ranked[0] == "Defense Post"


def test_build_caps_skip_saturated_type():
    bot = TempoBot(seed=0)
    entries = [buildable("City", 10000)]
    st = make_state(tiles=1000, buildables=entries, unit_counts={"City": 2})
    # cap at 1000 tiles is 2 cities -> no eligible build score
    assert _scores(bot, st) == []


# -- target scoring --------------------------------------------------------------

def test_target_ranking_weak_rich_beats_strong_poor():
    bot = TempoBot(seed=0)
    weak_rich = player("WEAK", 8000, 8000, gold="500000", spawn=510)
    strong_poor = player("STRONG", 28000, 6000, gold="5000", spawn=100)
    st = make_state(tick=0, troops=30000, gold="100000", tiles=10000,
                    foes=[weak_rich, strong_poor],
                    border={"WEAK": 100, "STRONG": 100})
    m = bot._metrics(st)
    ranked = bot._rank_targets(st, m)
    assert [r["clientID"] for r in ranked] == ["WEAK", "STRONG"]
    assert ranked[0]["score"] > ranked[1]["score"]


def test_attack_emitted_against_weak_neighbor_in_press():
    bot = TempoBot(seed=0)
    foe = player("FOE", 8000, 8000, gold="500000", spawn=510)
    st = make_state(tick=3, troops=40000, gold="100000", tiles=10000,
                    foes=[foe], border={"FOE": 100})
    out = bot.decide(st)
    attacks = [i for i in out if i["type"] == "attack"]
    assert attacks and attacks[0]["targetID"] == "FOE"
    assert attacks[0]["troops"] > 500


def test_terra_attack_when_no_player_target():
    bot = TempoBot(seed=0)
    st = make_state(tick=3, troops=20000, border={None: 80})
    out = bot.decide(st)
    attacks = [i for i in out if i["type"] == "attack"]
    assert attacks and attacks[0]["targetID"] is None


def test_brace_holds_fire_and_recalls():
    bot = TempoBot(seed=0)
    foe = player("FOE", 90000, 9000)
    attacks = [{"id": "a1", "troops": 9000, "retreating": False,
                "targetClientID": "FOE"},
               {"id": "a0", "troops": 100, "retreating": True,
                "targetClientID": "FOE"}]
    st = make_state(tick=3, troops=30000, foes=[foe], border={"FOE": 100},
                    attacks=attacks)
    out = bot.decide(st)
    assert bot.posture == "brace"
    cancels = [i for i in out if i["type"] == "cancel_attack"]
    assert {i["attackID"] for i in cancels} == {"a1", "a0"}
    assert not [i for i in out if i["type"] == "attack"]


def test_reserve_grows_with_threat():
    bot = TempoBot(seed=0)
    bot.posture = "stockpile"
    foe = player("FOE", 30000, 3000)
    st = make_state(troops=30000, foes=[foe], border={"FOE": 50})
    m = bot._metrics(st)
    reserve, available = bot._reserve_and_available(st, m)
    # stockpile base 58% of 30000 = 17400, pressure 1.0 adds 0.22*30000*0.25
    assert reserve == pytest.approx(17400 + 1650)
    assert available == pytest.approx(30000 - reserve)


def test_low_troop_early_game_still_claims_free_land():
    # Regression: the original stall. Spawn-scale troops (1200) sit below
    # every combat min_troops floor, and the armed neighbor (1800) keeps
    # pressure < 1.55 so we are in claim, not brace. The bot must still
    # claim terra nullius with a risk-scaled small chunk.
    bot = TempoBot(seed=0)
    foe = player("FOE", 1800, 20000)
    st = make_state(tick=3, troops=1200, gold="5000", tiles=200,
                    foes=[foe], border={None: 80, "FOE": 20})
    out = bot.decide(st)
    assert bot.posture == "claim"
    terra = [i for i in out if i["type"] == "attack" and i["targetID"] is None]
    assert terra, f"expected a terra-nullius claim, got {out}"
    assert 100 <= terra[0]["troops"] <= 1200


def test_low_troop_early_game_still_gated_against_armed_player():
    # The combat floor stays for armed opponents: same tiny army, no free
    # land, weak-looking neighbor -> no player attack below the floor.
    bot = TempoBot(seed=0)
    foe = player("FOE", 600, 20000)
    st = make_state(tick=3, troops=1200, gold="5000", tiles=200,
                    foes=[foe], border={"FOE": 20})
    out = bot.decide(st)
    assert not [i for i in out if i["type"] == "attack"]


def test_brace_can_still_claim_to_raise_cap():
    # Outmatched neighbor (pressure 2.0) puts us in brace, where player
    # attacks are off. Claiming empty land must still happen (reduced
    # chunk) or the troop cap can never grow out of the hole.
    bot = TempoBot(seed=0)
    foe = player("FOE", 6000, 20000)
    st = make_state(tick=3, troops=3000, gold="5000", tiles=2000,
                    foes=[foe], border={None: 50, "FOE": 30})
    out = bot.decide(st)
    assert bot.posture == "brace"
    terra = [i for i in out if i["type"] == "attack" and i["targetID"] is None]
    assert terra and terra[0]["troops"] > 0
    assert not [i for i in out if i["type"] == "attack" and i["targetID"]]


def test_make_strategy_tempo():
    bot = make_strategy("tempo", seed=1)
    assert bot.name == "tempo"
