"""Wire schema spec tables, derived field-by-field from the TS schemas at
PINNED_COMMIT (packages/engine-api/src/Schemas.ts, packages/shared/src/
WireSchemas.ts + CosmeticSchemas.ts + PlayerCardSchemas.ts + CardTrackers.ts,
packages/engine-api/src/game/GameTypes.ts + Maps.gen.ts + StatsSchemas.ts).
Field/variant order here IS the wire format; do not reorder.

Regenerate golden vectors with tools/gen_vectors (see tests/vectors/README.md)
and re-derive this file by hand from the TS sources when the pin moves.
"""
from __future__ import annotations

import re

from .zbin_codec import (
    ABSENT,
    Arr,
    Big,
    Bool,
    Default,
    DUnion,
    EnumOf,
    F,
    I,
    Json,
    Lazy,
    Lit,
    Mapped,
    Null,
    Obj,
    Opt,
    Rec,
    Str,
    Stamped,
    Tup,
    U,
    UUnion,
    ZbContext,
    ZbDecodeError,
    ZbEncodeError,
    decode,
    encode,
    is_sendable_troops,
)

GAME_ID_RE = r"^[A-Za-z0-9]{8,10}$"
CLIENT_ID_MAPPING = "clientId"

# --- enums (values in declaration order = ordinal order) ---
# __MAPS__
GAME_MAP_VALUES = ['Achiran', 'Aegean', 'Africa', 'Alps', 'Amazon River', 'Antarctica', 'ArchipelagoSea', 'Arctic', 'Asia', 'Australia', 'Bab el-Mandeb Strait', 'Baikal', 'Baikal Nuke Wars', 'Baja California', 'Balkans', 'Balkhash', 'Baltics', 'Benelux', 'Bering Sea', 'Bering Strait', 'Between Two Seas', 'Black Sea', 'Bosphorus Straits', 'Brahmaputra', 'Brain Rot', 'Branching Paths', 'Britannia', 'Britannia Classic', 'California', 'Canada', 'Canary Islands', 'Cape Cod', 'Cape Of Good Hope', 'Caribbean', 'Caspian Sea', 'Caucasus', 'Central America', 'Channel Islands', 'China', 'Chopping Block', 'Clearwater Lakes', 'Conakry', 'Crimea', 'Danish Straits', 'Deglaciated Antarctica', 'Didier', 'Didier France', 'Dyslexdria', 'East Asia', 'Europe', 'Europe Classic', 'Falkland Islands', 'Faroe Islands', 'Finger Lakes', 'Four Islands', 'France', 'Galapagos', 'Gateway to the Atlantic', 'Germany', 'Giant World Map', 'Great Lakes', 'Gulf Of Guinea', 'Gulf Of Mexico', 'Gulf of St. Lawrence', 'Halkidiki', 'Hawaii', 'Hecate Strait', 'Hong Kong', 'Horn Of Africa', 'Iceland', 'Indian Subcontinent', 'Indochina', 'Irish Sea', 'Italia', 'Japan', 'Juan De Fuca Strait', 'Korea', 'Labyrinth', 'Las Vegas Strip', 'Lemnos', 'Levant', 'Lisbon', 'London', 'Los Angeles', 'Luna', 'Madagascar', 'Manicouagan', 'Mare Nostrum', 'Mars', 'Mena', 'Mexico', 'Middle East', 'MilkyWay', 'Mississippi River', 'Montreal', 'More Than Luck', 'New York City', 'New Zealand', 'Nile Delta', 'North America', 'Northwest Passage', 'Oceania', 'Ommatrypta', 'Onion', 'Ottoman Empire', 'Pangaea', 'Paris', 'Passage', 'Pluto', 'Pulicat Lake', 'Qing China', 'Rio de Janeiro', 'Russia', 'San Francisco', 'Scandinavia', 'Sierpinski', 'Sol', 'South America', 'SoutheastAsia', 'Strait of Gibraltar', 'Strait of Hormuz', 'Strait Of Malacca', 'Surrounded', 'Svalmel', 'Taiwan Strait', 'The Box', 'Tierra Del Fuego', 'Titan', 'Tongass', 'Tourney 2 Teams', 'Tourney 3 Teams', 'Tourney 4 Teams', 'Tourney 8 Teams', 'Traders Dream', 'Turkiye', 'Tutorial', 'Two Lakes', 'Ukraine', 'United States', 'Valdes Peninsula', 'Vancouver Island', 'Venice', 'Vietnam', 'Warship Warship', 'White Sea', 'World', 'World 10000', 'World 4000', 'World Inverted', 'Yangtze River', 'Yellow Sea', 'Yenisei', 'Zealandia']
MAP_VALUES_FULL = tuple(GAME_MAP_VALUES) + ("Custom",)
DIFFICULTY = ("Easy", "Medium", "Hard", "Impossible")
GAME_TYPE = ("Singleplayer", "Public", "Private")
GAME_MODE = ("Free For All", "Team")
RANKED_TYPE = ("1v1", "2v2", "ffa", "clanwars")
GAME_MAP_SIZE = ("Compact", "Normal")
UNIT_TYPES = (
    "Transport", "Warship", "Shell", "SAMMissile", "Port", "Atom Bomb",
    "Hydrogen Bomb", "Trade Ship", "Missile Silo", "Defense Post",
    "SAM Launcher", "City", "MIRV", "MIRV Warhead", "Train", "Factory",
)
REPORT_REASONS = ("botting", "teaming", "inappropriate_username", "griefing")
LOG_SEVERITY = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL")
CLIENT_PLATFORMS = ("web", "steam", "crazygames", "poki", "viverse")
CLIENT_DEVICES = ("desktop", "mobile")
CLIENT_ANONYMIZE = ("default", "hide_clan_tag", "hide_card", "hide_clan_tag_and_card")
PUBLIC_GAME_TYPES = ("ffa", "team", "special", "hosted")
LOBBY_ACCENTS = ("gold", "blue", "green", "red")
DOOMSDAY_SPEEDS = ("slow", "normal", "fast", "veryfast")
BOAT_UNITS = ("trade", "trans")
BOMB_UNITS = ("abomb", "hbomb", "mirv", "mirvw")
OTHER_UNITS = ("city", "defp", "port", "wshp", "silo", "saml", "fact")
TRACKER_STATS = ("wins", "games_played", "win_rate", "nukes_launched", "conquests", "best_elo", "ffa_peak_rating")
EFFECT_TYPES = ("transportShipTrail", "nukeTrail", "nukeExplosion", "structures", "warship", "train", "railroad")
CROWD_CONTROL_EFFECTS = (
    "gift_gold", "tax_gold", "reinforcements", "plague", "robin_hood", "boomtown",
    "fortify", "renovation", "earthquake", "land_grab", "border_dispute", "backstab",
    "charm_offensive", "diplomatic_incident", "berserk", "cold_feet", "nuke_strike",
    "airstrike", "pirate_warship", "rebel_nation",
    "gold_rush", "recession", "adrenaline", "famine",
)
QUICKCHAT_KEYS = ['help.troops', 'help.troops_frontlines', 'help.gold', 'help.no_attack', 'help.sorry_attack', 'help.alliance', 'help.help_defend', 'help.trade_partners', 'help.send_troops_to', 'help.send_gold_to', 'help.renew_alliance', 'help.break_alliance', 'attack.attack', 'attack.mirv', 'attack.focus', 'attack.finish', 'attack.build_warships', 'attack.betray', 'attack.build_sams', 'attack.crown', 'attack.nuke', 'attack.spend_gold', 'defend.defend', 'defend.defend_from', 'defend.dont_attack', 'defend.ally', 'defend.build_posts', 'defend.make_ally', 'greet.hello', 'greet.good_job', 'greet.good_luck', 'greet.have_fun', 'greet.gg', 'greet.nice_to_meet', 'greet.well_played', 'greet.hi_again', 'greet.bye', 'greet.thanks', 'greet.oops', 'greet.trust_me', 'greet.trust_broken', 'greet.ruining_games', 'greet.dont_do_that', 'greet.same_team', 'greet.what_doing', 'greet.why_attack', 'misc.go', 'misc.strategy', 'misc.fun', 'misc.team_up', 'misc.pr', 'misc.build_closer', 'misc.coastline', 'misc.join_discord', 'misc.alliances_end_together', 'warnings.strong', 'warnings.weak', 'warnings.mirv_soon', 'warnings.stalemate', 'warnings.has_allies', 'warnings.no_allies', 'warnings.betrayed', 'warnings.betrayed_me', 'warnings.getting_big', 'warnings.danger_base', 'warnings.saving_for_mirv', 'warnings.mirv_ready', 'warnings.snowballing', 'warnings.cheating', 'warnings.stop_trading', 'warnings.stop_trading_enemies', 'warnings.disconnected', 'warnings.pirating', 'warnings.stop_war', 'warnings.nuke_threat', 'warnings.renew_or_nuke']

ALL_PLAYERS = "AllPlayers"
EMOJI_TABLE_SIZE = 60  # flattenedEmojiTable.length (12x5); EmojiSchema max 59
MAX_UPGRADE_AMOUNT = 50

# --- leaf spec helpers ---
ID = Str(pattern=GAME_ID_RE)
MAPPED = Mapped(pattern=GAME_ID_RE)
_NAME_CHARS = r" _.\-a-zA-Z0-9\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u00FF"
_USERNAME_RE = r"^(?=.*\S)[" + _NAME_CHARS + r"]+$"
USERNAME = Str(min=3, max=27, pattern=_USERNAME_RE)
JOIN_USERNAME = Str(min=3, max=20, pattern=_USERNAME_RE)
CLAN_TAG = Null(Str(pattern=r"^[a-zA-Z0-9]{2,5}$"))
COSMETIC_NAME = Str(max=32, pattern=r"^[a-z0-9_]+$")


def O(*fields):
    return Obj(tuple(fields))


def F_(name, spec):
    return (name, spec)


# --- nested objects ---
DOOMSDAY_CLOCK = O(F_("enabled", Opt(Bool())), F_("speed", Opt(EnumOf(DOOMSDAY_SPEEDS))))
OVERTIME = O(F_("enabled", Opt(Bool())), F_("startMinutes", Opt(U(min=1, max=120))))
PUBLIC_MODIFIERS = O(
    F_("isCompact", Opt(Bool())), F_("isRandomSpawn", Opt(Bool())),
    F_("isCrowded", Opt(Bool())), F_("isHardNations", Opt(Bool())),
    F_("startingGold", Opt(U())), F_("goldMultiplier", Opt(F(min=0.1, max=1000))),
    F_("isAlliancesDisabled", Opt(Bool())), F_("isPortsDisabled", Opt(Bool())),
    F_("isNukesDisabled", Opt(Bool())), F_("isSAMsDisabled", Opt(Bool())),
    F_("isPeaceTime", Opt(Bool())), F_("isWaterNukes", Opt(Bool())),
    F_("isDoomsdayClock", Opt(Bool())),
)
POOL = O(F_("id", Str(min=1, max=64)), F_("siblings", Arr(ID)))
SCENARIO_VERSION = O(F_("id", ID), F_("version", U()), F_("hash", Str(pattern=r"^[0-9a-f]{64}$")))
TEAM_COUNT = UUnion(
    (U(), Lit("Duos"), Lit("Trios"), Lit("Quads"), Lit("Humans Vs Nations")),
    select=lambda v: 0 if isinstance(v, int) and not isinstance(v, bool) else
        ("Duos", "Trios", "Quads", "Humans Vs Nations").index(v) + 1,
)
NATIONS = UUnion(
    (U(min=1, max=400), EnumOf(("default", "disabled"))),
    select=lambda v: 0 if isinstance(v, int) and not isinstance(v, bool) else 1,
)
HOST_CHEATS = O(
    F_("infiniteGold", Opt(Bool())), F_("infiniteTroops", Opt(Bool())),
    F_("goldMultiplier", Opt(Null(F(min=0.1, max=1000)))),
    F_("startingGold", Opt(Null(U(max=1_000_000_000)))),
)
GAME_CONFIG = O(
    F_("gameMap", EnumOf(MAP_VALUES_FULL)),
    F_("difficulty", EnumOf(DIFFICULTY)),
    F_("donateGold", Bool()),
    F_("donateTroops", Bool()),
    F_("gameType", EnumOf(GAME_TYPE)),
    F_("gameMode", EnumOf(GAME_MODE)),
    F_("rankedType", Opt(EnumOf(RANKED_TYPE))),
    F_("gameMapSize", EnumOf(GAME_MAP_SIZE)),
    F_("doomsdayClock", Opt(DOOMSDAY_CLOCK)),
    F_("overtime", Opt(OVERTIME)),
    F_("publicGameModifiers", Opt(PUBLIC_MODIFIERS)),
    F_("nations", NATIONS),
    F_("bots", U(max=1000)),
    F_("infiniteGold", Bool()),
    F_("infiniteTroops", Bool()),
    F_("instantBuild", Bool()),
    F_("disableNavMesh", Opt(Bool())),
    F_("disableAlliances", Opt(Null(Bool()))),
    F_("disableClanTags", Opt(Bool())),
    F_("liveStatsEnabled", Opt(Bool())),
    F_("anonymizeNames", Opt(Bool())),
    F_("nameReveals", Opt(Arr(Str()))),
    F_("nameRevealPublicIds", Opt(Arr(Str()))),
    F_("waterNukes", Opt(Null(Bool()))),
    F_("randomSpawn", Bool()),
    F_("tutorial", Opt(Bool())),
    F_("maxPlayers", Opt(U())),
    F_("allowedPublicIds", Opt(Arr(Str()))),
    F_("trusted", Opt(Bool())),
    F_("maxTimerValue", Opt(Null(U(min=1, max=120)))),
    F_("winThresholdTenths", Opt(Null(U(min=100, max=999)))),
    F_("customAllianceDuration", Opt(Null(U(max=15)))),
    F_("startDelay", Opt(Null(U(max=600)))),
    F_("spawnImmunityDuration", Opt(Null(U()))),
    F_("disabledUnits", Opt(Arr(EnumOf(UNIT_TYPES)))),
    F_("playerTeams", Opt(TEAM_COUNT)),
    F_("goldMultiplier", Opt(Null(F(min=0.1, max=1000)))),
    F_("startingGold", Opt(Null(U(max=1_000_000_000)))),
    F_("hostCheats", Opt(HOST_CHEATS)),
    F_("crowdControl", Opt(Bool())),
    F_("pool", Opt(POOL)),
    F_("customMap", Opt(SCENARIO_VERSION)),
    F_("matchmade", Opt(Bool())),
)

COLOR_PALETTE = O(F_("name", Str()), F_("primaryColor", Str()), F_("secondaryColor", Str()))
PLAYER_PATTERN = O(F_("name", COSMETIC_NAME), F_("patternData", Str(max=1403)), F_("colorPalette", Opt(COLOR_PALETTE)))
PLAYER_COLOR = O(F_("color", Str()))
PLAYER_SKIN = O(F_("name", COSMETIC_NAME), F_("url", Str()))
PLAYER_CROWN = O(F_("name", COSMETIC_NAME), F_("url", Str()))
PLAYER_EFFECT = O(F_("name", COSMETIC_NAME), F_("effectType", EnumOf(EFFECT_TYPES)))
PLAYER_COSMETICS = O(
    F_("flag", Opt(Str())), F_("pattern", Opt(PLAYER_PATTERN)), F_("color", Opt(PLAYER_COLOR)),
    F_("skin", Opt(PLAYER_SKIN)), F_("crown", Opt(PLAYER_CROWN)),
    F_("effects", Opt(Rec(Str(), PLAYER_EFFECT))), F_("verified", Opt(Bool())),
)
PLAYER_COSMETIC_REFS = O(
    F_("flag", Opt(Str(max=128))), F_("color", Opt(Str())),
    F_("patternName", Opt(COSMETIC_NAME)), F_("patternColorPaletteName", Opt(Str())),
    F_("skinName", Opt(COSMETIC_NAME)), F_("crownName", Opt(COSMETIC_NAME)),
    F_("effects", Opt(Rec(Str(), COSMETIC_NAME))),
    F_("verified", Opt(Bool())), F_("anonymize", Opt(EnumOf(CLIENT_ANONYMIZE))),
)
CARD_TRACKER_VALUE = O(F_("stat", EnumOf(TRACKER_STATS)), F_("value", Opt(U())))
PLAYER_CARD = O(
    F_("background", Opt(COSMETIC_NAME)), F_("title", Opt(COSMETIC_NAME)),
    F_("taunt", Opt(COSMETIC_NAME)), F_("trackers", Arr(CARD_TRACKER_VALUE)),
    F_("publicId", Opt(Str())),
)
PLAYER = O(
    F_("clientID", ID), F_("username", USERNAME), F_("clanTag", CLAN_TAG),
    F_("isLobbyCreator", Opt(Bool())), F_("friends", Opt(Arr(ID))), F_("teamIndex", Opt(U())),
)
WIRE_PLAYER = O(
    F_("clientID", ID), F_("username", USERNAME), F_("clanTag", CLAN_TAG),
    F_("cosmetics", Opt(PLAYER_COSMETICS)),
    F_("isLobbyCreator", Opt(Bool())), F_("friends", Opt(Arr(ID))), F_("teamIndex", Opt(U())),
    F_("card", Opt(PLAYER_CARD)),
)
SCENARIO_START = O(
    F_("id", ID), F_("version", U()), F_("hash", Str(pattern=r"^[0-9a-f]{64}$")),
    F_("assignments", Arr(O(F_("clientID", ID), F_("nationID", ID)))),
)
GAME_START_INFO = O(
    F_("gameID", ID), F_("lobbyCreatedAt", U()), F_("visibleAt", Opt(U())),
    F_("listed", Opt(Bool())), F_("config", GAME_CONFIG),
    F_("players", Arr(PLAYER)), F_("tribes", Opt(Arr(Json()))),
    F_("scenario", Opt(SCENARIO_START)),
)
WIRE_GAME_START_INFO = O(
    F_("gameID", ID), F_("lobbyCreatedAt", U()), F_("visibleAt", Opt(U())),
    F_("listed", Opt(Bool())), F_("config", GAME_CONFIG),
    F_("players", Arr(WIRE_PLAYER)), F_("tribes", Opt(Arr(Json()))),
    F_("scenario", Opt(SCENARIO_START)),
)

# --- intents (IntentSchema variant order is the wire order) ---
def _v(type_name, *fields):
    return O(F_("type", Lit(type_name)), *fields)


_EMBARGO_ACTION = UUnion((Lit("start"), Lit("stop")))
INTENT_VARIANTS = (
    _v("attack", F_("targetID", Null(MAPPED)), F_("troops", Null(F(min=0)))),
    _v("cancel_attack", F_("attackID", Str())),
    _v("spawn", F_("tile", U())),
    _v("mark_disconnected", F_("isDisconnected", Bool())),
    _v("boat", F_("troops", F(min=0)), F_("dst", U())),
    _v("cancel_boat", F_("unitID", U())),
    _v("allianceRequest", F_("recipient", MAPPED)),
    _v("allianceReject", F_("requestor", MAPPED)),
    _v("breakAlliance", F_("recipient", MAPPED)),
    _v("targetPlayer", F_("target", MAPPED)),
    _v("emoji",
       F_("recipient", UUnion((MAPPED, Lit(ALL_PLAYERS)),
                              select=lambda v: 1 if v == ALL_PLAYERS else 0)),
       F_("emoji", U(max=EMOJI_TABLE_SIZE - 1))),
    _v("donate_gold", F_("recipient", MAPPED), F_("gold", Null(F(min=0)))),
    _v("donate_troops", F_("recipient", MAPPED), F_("troops", Null(F(min=0)))),
    _v("build_unit", F_("unit", EnumOf(UNIT_TYPES)), F_("tile", U()),
       F_("rocketDirectionUp", Opt(Bool())), F_("amount", Opt(U(min=1, max=MAX_UPGRADE_AMOUNT))),
       F_("allowBetrayal", Opt(Bool()))),
    _v("upgrade_structure", F_("unit", EnumOf(UNIT_TYPES)), F_("unitId", U()),
       F_("amount", Opt(U(min=1, max=MAX_UPGRADE_AMOUNT)))),
    _v("embargo", F_("targetID", MAPPED), F_("action", _EMBARGO_ACTION)),
    _v("embargo_all", F_("action", _EMBARGO_ACTION)),
    _v("move_warship", F_("unitIds", Arr(I())), F_("tile", U())),
    _v("quick_chat", F_("recipient", MAPPED), F_("quickChatKey", EnumOf(tuple(QUICKCHAT_KEYS))),
       F_("target", Opt(MAPPED))),
    _v("allianceExtension", F_("recipient", MAPPED)),
    _v("delete_unit", F_("unitId", U())),
    _v("kick_player", F_("targetClientID", Opt(MAPPED)), F_("targetPublicID", Opt(MAPPED))),
    _v("toggle_pause", F_("paused", Default(Bool(), False))),
    _v("update_game_config", F_("config", Json())),
    _v("toggle_game_start_timer"),
    _v("set_lobby_scenario", F_("scenario", Null(O(
        F_("id", ID), F_("version", U()), F_("hash", Str(pattern=r"^[0-9a-f]{64}$")),
        F_("nations", Arr(ID)))))),
    _v("crowd_control", F_("effect", EnumOf(CROWD_CONTROL_EFFECTS)), F_("seed", U(max=0xFFFFFFFF)),
       F_("stop", Opt(Bool())), F_("durationSec", Opt(U(min=1, max=180)))),
    _v("set_lobby_map", F_("customMap", Null(O(
        F_("id", ID), F_("version", U()), F_("hash", Str(pattern=r"^[0-9a-f]{64}$")),
        F_("nationCount", U(max=400)))))),
)
INTENT = DUnion("type", INTENT_VARIANTS)
STAMPED_INTENT = Stamped(INTENT, O(F_("clientID", MAPPED)))
TURN = O(F_("turnNumber", U()), F_("intents", Arr(STAMPED_INTENT)), F_("hash", Opt(Null(F()))))

WINNER = Opt(UUnion((
    Tup((Lit("player"), ID), rest=ID),
    Tup((Lit("team"), Str()), rest=ID),
    Tup((Lit("nation"), Str()), rest=ID),
)))
_BIGARR = Arr(Big())
PLAYER_STATS = O(
    F_("attacks", Opt(_BIGARR)), F_("betrayals", Opt(Big())), F_("killedAt", Opt(Big())),
    F_("killedBy", Opt(Null(Str()))), F_("deathPosition", Opt(U())), F_("finalTiles", Opt(Big())),
    F_("kills", Opt(Arr(O(F_("victim", Str()), F_("tick", Big()))))),
    F_("conquests", Opt(_BIGARR)),
    F_("boats", Opt(Rec(EnumOf(BOAT_UNITS), _BIGARR))),
    F_("bombs", Opt(Rec(EnumOf(BOMB_UNITS), _BIGARR))),
    F_("gold", Opt(_BIGARR)),
    F_("units", Opt(Rec(EnumOf(OTHER_UNITS), _BIGARR))),
    F_("tiles", Opt(_BIGARR)), F_("alliances", Opt(_BIGARR)),
    F_("peakTroops", Opt(Big())), F_("donations", Opt(_BIGARR)), F_("spawnTile", Opt(U())),
)
ALL_PLAYERS_STATS = Rec(ID, Opt(PLAYER_STATS))

# --- lobby / info objects ---
CLIENT_INFO = O(
    F_("clientID", Str()), F_("username", USERNAME), F_("clanTag", CLAN_TAG),
    F_("verified", Opt(Bool())), F_("spectator", Opt(Bool())), F_("teamIndex", Opt(U())),
    F_("levelBadge", Opt(U())), F_("cardBackground", Opt(Str())),
)
GAME_INFO = O(
    F_("gameID", Str()), F_("clients", Opt(Arr(CLIENT_INFO))),
    F_("lobbyCreatorClientID", Opt(Str())), F_("startsAt", Opt(U())), F_("serverTime", U()),
    F_("gameConfig", Opt(Lazy(GAME_CONFIG))), F_("publicGameType", Opt(EnumOf(PUBLIC_GAME_TYPES))),
    F_("listed", Opt(Bool())), F_("autoStartAt", Opt(U())), F_("label", Opt(Str())),
    F_("accent", Opt(EnumOf(LOBBY_ACCENTS))), F_("featured", Opt(Bool())),
    F_("queued", Opt(Bool())), F_("boostedBy", Opt(Str())), F_("scenario", Opt(SCENARIO_VERSION)),
)
PUBLIC_GAME_INFO = O(
    F_("gameID", Str()), F_("numClients", U()), F_("startsAt", Opt(U())),
    F_("gameConfig", Opt(Lazy(GAME_CONFIG))), F_("publicGameType", EnumOf(PUBLIC_GAME_TYPES)),
    F_("label", Opt(Str())), F_("accent", Opt(EnumOf(LOBBY_ACCENTS))),
    F_("featured", Opt(Bool())), F_("autoStartAt", Opt(U())), F_("custom", Opt(Bool())),
    F_("boosted", Opt(Bool())), F_("scenario", Opt(SCENARIO_VERSION)),
)
PLAYER_LIVE_STATS = O(
    F_("clientID", MAPPED), F_("tilesOwned", U()), F_("troops", F()), F_("gold", Str()),
    F_("isAlive", Bool()), F_("team", Null(Str())), F_("killedBy", Null(MAPPED)),
    F_("deathPosition", Null(U(min=1))),
)
LIVE_STATS = O(F_("turn", U()), F_("players", Arr(PLAYER_LIVE_STATS)))

# --- messages ---
def _m(type_name, *fields):
    return O(F_("type", Lit(type_name)), *fields)


SERVER_MESSAGE = DUnion("type", (
    _m("turn", F_("turn", TURN)),
    _m("prestart", F_("gameMap", EnumOf(MAP_VALUES_FULL)), F_("gameMapSize", EnumOf(GAME_MAP_SIZE))),
    _m("start", F_("turns", Arr(TURN)), F_("gameStartInfo", WIRE_GAME_START_INFO),
       F_("lobbyCreatedAt", U()), F_("myClientID", Opt(ID)), F_("groupToken", Opt(Str(min=1, max=64)))),
    _m("ping"),
    _m("desync", F_("turn", U()), F_("correctHash", Null(F())), F_("clientsWithCorrectHash", U()),
       F_("totalActiveClients", U()), F_("yourHash", Opt(F()))),
    _m("error", F_("error", Str()), F_("message", Opt(Str())), F_("gitCommit", Opt(Str(max=64)))),
    _m("lobby_info", F_("lobby", GAME_INFO), F_("myClientID", ID),
       F_("myFriends", Opt(Arr(ID))), F_("groupToken", Opt(Str(min=1, max=64))),
       F_("clanOverflowBlocked", Opt(Bool()))),
    _m("new_lobby", F_("gameID", ID)),
    _m("pong", F_("sentAt", U())),
    _m("redirect", F_("gameID", ID)),
))
CLIENT_MESSAGE = DUnion("type", (
    _m("winner", F_("winner", WINNER), F_("allPlayersStats", ALL_PLAYERS_STATS)),
    _m("live_stats", F_("stats", LIVE_STATS)),
    _m("ping", F_("sentAt", U())),
    _m("intent", F_("intent", INTENT)),
    _m("join", F_("token", Str()), F_("gameID", ID), F_("username", JOIN_USERNAME),
       F_("clanTag", CLAN_TAG), F_("cosmetics", Opt(PLAYER_COSMETIC_REFS)),
       F_("turnstileToken", Null(Str())), F_("spectator", Opt(Bool())),
       F_("gitCommit", Opt(Str(max=64))), F_("platform", Opt(EnumOf(CLIENT_PLATFORMS))),
       F_("device", Opt(EnumOf(CLIENT_DEVICES)))),
    _m("rejoin", F_("gameID", ID), F_("lastTurn", U()), F_("token", Str()),
       F_("gitCommit", Opt(Str(max=64)))),
    _m("log", F_("severity", EnumOf(LOG_SEVERITY)), F_("log", ID)),
    _m("hash", F_("hash", F()), F_("turnNumber", U())),
    _m("spectate", F_("spectator", Bool())),
    _m("report", F_("reported", ID), F_("reason", EnumOf(REPORT_REASONS))),
))
PUBLIC_LOBBY_MESSAGE = DUnion("type", (
    _m("full", F_("serverTime", U()),
       F_("games", Rec(EnumOf(PUBLIC_GAME_TYPES), Arr(PUBLIC_GAME_INFO))),
       F_("gitCommit", Opt(Str(max=64))), F_("active", Opt(Bool()))),
    _m("counts", F_("serverTime", U()), F_("counts", Rec(Str(), U()))),
))
# PublicGames (not a socket message; kept for completeness / HTTP-ish use)
PUBLIC_GAMES = O(F_("serverTime", U()), F_("games", Rec(EnumOf(PUBLIC_GAME_TYPES), Arr(PUBLIC_GAME_INFO))))


def create_game_wire_context(players) -> ZbContext:
    """Mirror ZbinWire.createGameWireContext: seed clientId dict in array order."""
    ctx = ZbContext()
    ctx.mapping(CLIENT_ID_MAPPING)
    for p in players:
        ctx.assign(CLIENT_ID_MAPPING, p["clientID"] if isinstance(p, dict) else p.clientID)
    return ctx


def encode_server_message(msg, ctx=None, strict=True):
    # start frames are encoded WITHOUT context (they seed the receiver)
    return encode(SERVER_MESSAGE, msg, None if msg.get("type") == "start" else ctx, strict=strict)


def decode_server_message(data, ctx=None, strict=True):
    return decode(SERVER_MESSAGE, data, ctx, strict=strict)


def encode_client_message(msg, ctx=None, strict=True):
    return encode(CLIENT_MESSAGE, msg, ctx, strict=strict)


def decode_client_message(data, ctx=None, strict=True):
    return decode(CLIENT_MESSAGE, data, ctx, strict=strict)


def encode_lobby_message(msg, strict=True):
    return encode(PUBLIC_LOBBY_MESSAGE, msg, None, strict=strict)


def decode_lobby_message(data, strict=True):
    return decode(PUBLIC_LOBBY_MESSAGE, data, None, strict=strict)


def encode_intent(intent, ctx=None, strict=True):
    return encode(INTENT, intent, ctx, strict=strict)


__all__ = [n for n in dir() if not n.startswith("_")]
