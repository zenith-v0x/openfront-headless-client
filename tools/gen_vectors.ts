// Generates golden wire vectors from the REAL @openfront/shared +
// @openfront/engine-api schemas in the reference clone (pinned commit).
// Run: see tests/vectors/README.md (tools/gen_vectors.ps1 or .sh).
// Output: tests/vectors/vectors.json {commit, vectors:[{name,kind,ctxPlayers,msg,hex}]}
// Bigints in msg are written as {"$bigint":"123"} markers.
import { createGameWireContext, encodeClientMessage, encodeLobbyMessage, encodeServerMessage } from "@openfront/shared/ZbinWire";
import * as fs from "fs";
import * as path from "path";

const OUT = process.argv[2] ?? path.join(process.cwd(), "tests/vectors/vectors.json");
const hex = (b: Uint8Array) => Buffer.from(b).toString("hex");
const gameID = "aAb3dEf7H9";
const P1 = "Ab3dEf7H";
const P2 = "Xy9Kw2Pq";
const P3 = "M7nB4vC8";
const GIT = "5593bffd28beb3b8af6e5a84c4b4566c64bff059";

const baseConfig: any = {
  gameMap: "World", difficulty: "Medium", donateGold: false, donateTroops: false,
  gameType: "Private", gameMode: "Free For All", gameMapSize: "Normal",
  nations: 100, bots: 10, infiniteGold: false, infiniteTroops: false,
  instantBuild: false, randomSpawn: false,
};
const fullConfig: any = {
  ...baseConfig, gameMap: "Europe", difficulty: "Hard", gameType: "Public",
  rankedType: "1v1", nations: "default",
  doomsdayClock: { enabled: true, speed: "fast" },
  overtime: { enabled: true, startMinutes: 30 },
  publicGameModifiers: { isCompact: true, startingGold: 5000, goldMultiplier: 1.5, isNukesDisabled: false },
  disableNavMesh: true, disableAlliances: null, disableClanTags: false,
  liveStatsEnabled: true, anonymizeNames: false, nameReveals: [P1],
  nameRevealPublicIds: ["pub123"], waterNukes: null, tutorial: false,
  maxPlayers: 100, allowedPublicIds: ["pub999"], trusted: true,
  maxTimerValue: null, winThresholdTenths: 755, customAllianceDuration: 0,
  startDelay: null, spawnImmunityDuration: 100, disabledUnits: ["City", "Factory"],
  playerTeams: "Duos", goldMultiplier: null, startingGold: 250000,
  hostCheats: { infiniteGold: false, goldMultiplier: 2.5, startingGold: null },
  crowdControl: true,
  pool: { id: "pool1", siblings: [gameID, "bCd4Ef7H9x"] },
  customMap: { id: "aScEnArIo1", version: 3, hash: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef" },
  matchmade: true,
};
const scenarioVersion = { id: "aScEnArIo1", version: 3, hash: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef" };
const wirePlayers: any[] = [
  { clientID: P1, username: "Alice", clanTag: "ABC", isLobbyCreator: true, teamIndex: 2 },
  { clientID: P2, username: "Bob99", clanTag: null,
    cosmetics: { flag: "country:de", pattern: { name: "stripes", patternData: "AAAA", colorPalette: { name: "pal", primaryColor: "#fff", secondaryColor: "#000" } },
      color: { color: "#ff0000" }, skin: { name: "skin1", url: "https://x/y.png" }, crown: { name: "crown1", url: "https://x/c.png" },
      effects: { nukeTrail: { name: "trail1", effectType: "nukeTrail" } }, verified: true },
    friends: [P1],
    card: { background: "bg1", trackers: [{ stat: "wins", value: 42 }, { stat: "games_played" }], publicId: "pub42" } },
  { clientID: P3, username: "PlayerThree", clanTag: "XYZ9" },
];
const gameStartInfo: any = {
  gameID, lobbyCreatedAt: 1700000000000, visibleAt: 1700000001000, listed: true,
  config: fullConfig, players: wirePlayers,
  tribes: [{ name: "Blue Tribe", extraKey: 123 }],
  scenario: { ...scenarioVersion, assignments: [{ clientID: P1, nationID: P2 }] },
};
const stamped = (intent: any, clientID = P1) => ({ ...intent, clientID });
const turn1: any = { turnNumber: 1, intents: [stamped({ type: "spawn", tile: 12345 })] };
const turn2: any = { turnNumber: 2, hash: null, intents: [
  stamped({ type: "attack", targetID: P2, troops: 500.5 }, P2),
  stamped({ type: "boat", troops: 100, dst: 999 }, "ADMINBOT"),
  stamped({ type: "build_unit", unit: "City", tile: 77, amount: 3 }, P3),
] };
const turn3: any = { turnNumber: 3, hash: 12345.6789, intents: [] };

const stats: any = {
  [P1]: { attacks: [10n, 20n], betrayals: 1n, killedBy: null, conquests: [5n],
    boats: { trade: [3n], trans: [1n] }, bombs: { abomb: [2n] }, gold: [1000n],
    units: { city: [4n], wshp: [1n] }, tiles: [999n], spawnTile: 4242,
    kills: [{ victim: P2, tick: 777n }] },
  [P2]: undefined,
  [P3]: { killedBy: P1, deathPosition: 2, finalTiles: 123n },
};

type V = { name: string; kind: string; ctxPlayers: string[] | null; msg: any; hex: string };
const vectors: V[] = [];
const ctx = createGameWireContext(wirePlayers);
function client(name: string, msg: any, useCtx = true) {
  vectors.push({ name, kind: "client", ctxPlayers: useCtx ? [P1, P2, P3] : null, msg, hex: hex(encodeClientMessage(msg, useCtx ? ctx : undefined)) });
}
function server(name: string, msg: any, useCtx = true) {
  const c = msg.type === "start" ? undefined : useCtx ? ctx : undefined;
  vectors.push({ name, kind: "server", ctxPlayers: msg.type === "start" || !useCtx ? null : [P1, P2, P3], msg, hex: hex(encodeServerMessage(msg, c)) });
}
function lobby(name: string, msg: any) {
  vectors.push({ name, kind: "lobby", ctxPlayers: null, msg, hex: hex(encodeLobbyMessage(msg)) });
}

const TOKEN = "11111111-1111-4111-8111-111111111111";
// client messages
client("client_ping", { type: "ping", sentAt: 300 }, false);
client("client_join_min", { type: "join", token: TOKEN, gameID, username: "Alice", clanTag: null, turnstileToken: null, gitCommit: GIT, platform: "web", device: "desktop" }, false);
client("client_join_full", { type: "join", token: TOKEN, gameID, username: "Bob99", clanTag: "ABC",
  cosmetics: { flag: "country:fr", color: "#00ff00", patternName: "dots", patternColorPaletteName: "pal", skinName: "skin1", crownName: "crown1",
    effects: { warship: "eff1" }, verified: true, anonymize: "hide_card" },
  turnstileToken: "turnstile-token-xyz", spectator: true, gitCommit: GIT, platform: "steam", device: "mobile" }, false);
client("client_rejoin", { type: "rejoin", gameID, lastTurn: 17, token: TOKEN, gitCommit: GIT }, false);
const intent = (name: string, it: any) => client(name, { type: "intent", intent: it });
intent("intent_spawn", { type: "spawn", tile: 12345 });
intent("intent_attack", { type: "attack", targetID: P2, troops: 250.25 });
intent("intent_attack_nulls", { type: "attack", targetID: null, troops: null });
intent("intent_boat", { type: "boat", troops: 100.5, dst: 987654 });
intent("intent_cancel_attack", { type: "cancel_attack", attackID: "atk-1" });
intent("intent_cancel_boat", { type: "cancel_boat", unitID: 55 });
intent("intent_alliance_request", { type: "allianceRequest", recipient: P2 });
intent("intent_alliance_reject", { type: "allianceReject", requestor: P3 });
intent("intent_break_alliance", { type: "breakAlliance", recipient: P2 });
intent("intent_alliance_extension", { type: "allianceExtension", recipient: P2 });
intent("intent_target_player", { type: "targetPlayer", target: P3 });
intent("intent_emoji_player", { type: "emoji", recipient: P2, emoji: 59 });
intent("intent_emoji_all", { type: "emoji", recipient: "AllPlayers", emoji: 0 });
intent("intent_donate_gold", { type: "donate_gold", recipient: P2, gold: 1000 });
intent("intent_donate_troops_null", { type: "donate_troops", recipient: P2, troops: null });
intent("intent_build_unit", { type: "build_unit", unit: "SAM Launcher", tile: 31337, rocketDirectionUp: true, amount: 5, allowBetrayal: false });
intent("intent_build_unit_min", { type: "build_unit", unit: "Atom Bomb", tile: 1 });
intent("intent_upgrade", { type: "upgrade_structure", unit: "City", unitId: 9, amount: 50 });
intent("intent_embargo_start", { type: "embargo", targetID: P2, action: "start" });
intent("intent_embargo_stop", { type: "embargo", targetID: P2, action: "stop" });
intent("intent_embargo_all", { type: "embargo_all", action: "stop" });
intent("intent_move_warship", { type: "move_warship", unitIds: [-3, 0, 42], tile: 6060 });
intent("intent_quick_chat", { type: "quick_chat", recipient: P2, quickChatKey: "help.troops", target: P3 });
intent("intent_quick_chat_min", { type: "quick_chat", recipient: P2, quickChatKey: "attack.mirv" });
intent("intent_delete_unit", { type: "delete_unit", unitId: 123 });
intent("intent_kick_client", { type: "kick_player", targetClientID: P2 });
intent("intent_kick_public", { type: "kick_player", targetPublicID: P3 });
intent("intent_kick_none", { type: "kick_player" });
intent("intent_toggle_pause_true", { type: "toggle_pause", paused: true });
intent("intent_toggle_pause_false", { type: "toggle_pause", paused: false });
intent("intent_update_config", { type: "update_game_config", config: { maxPlayers: 50, gameMap: "Asia", nations: 12 } });
intent("intent_toggle_start_timer", { type: "toggle_game_start_timer" });
intent("intent_set_scenario_null", { type: "set_lobby_scenario", scenario: null });
intent("intent_set_scenario", { type: "set_lobby_scenario", scenario: { ...scenarioVersion, nations: [P1, P2] } });
intent("intent_set_map_null", { type: "set_lobby_map", customMap: null });
intent("intent_set_map", { type: "set_lobby_map", customMap: { ...scenarioVersion, nationCount: 7 } });
intent("intent_crowd_control", { type: "crowd_control", effect: "nuke_strike", seed: 4294967295, stop: false, durationSec: 180 });
intent("intent_crowd_control_min", { type: "crowd_control", effect: "gift_gold", seed: 1 });
intent("intent_mark_disconnected", { type: "mark_disconnected", isDisconnected: true });
client("client_hash", { type: "hash", hash: 9876.54321, turnNumber: 42 });
client("client_log", { type: "log", severity: "WARN", log: gameID });
client("client_spectate", { type: "spectate", spectator: false });
client("client_report", { type: "report", reported: P2, reason: "griefing" });
client("client_live_stats", { type: "live_stats", stats: { turn: 9, players: [
  { clientID: P1, tilesOwned: 100, troops: 5000.5, gold: "12345678901234567890", isAlive: true, team: null, killedBy: null, deathPosition: null },
  { clientID: "ADMINBOT", tilesOwned: 0, troops: 0, gold: "0", isAlive: false, team: "Red", killedBy: P2, deathPosition: 3 },
] } });
client("client_winner_player", { type: "winner", winner: ["player", P1, P2], allPlayersStats: stats });
client("client_winner_team", { type: "winner", winner: ["team", "Red Team", P1], allPlayersStats: {} });
client("client_winner_nation", { type: "winner", winner: ["nation", "France"], allPlayersStats: { [P1]: { gold: [1n] } } });
client("client_winner_absent", { type: "winner", allPlayersStats: {} });

// server messages
server("server_ping", { type: "ping" }, false);
server("server_pong", { type: "pong", sentAt: 300 }, false);
server("server_prestart", { type: "prestart", gameMap: "World", gameMapSize: "Compact" }, false);
server("server_prestart_custom", { type: "prestart", gameMap: "Custom", gameMapSize: "Normal" }, false);
server("server_start", { type: "start", turns: [turn1], gameStartInfo, lobbyCreatedAt: 1700000000000, myClientID: P1, groupToken: "grp-token-1" });
server("server_start_min_config", { type: "start", turns: [], gameStartInfo: { gameID, lobbyCreatedAt: 1, config: baseConfig, players: [{ clientID: P1, username: "Alice", clanTag: null }] }, lobbyCreatedAt: 1 });
server("server_turn", { type: "turn", turn: turn2 });
server("server_turn_hash", { type: "turn", turn: turn3 });
server("server_desync", { type: "desync", turn: 8, correctHash: null, clientsWithCorrectHash: 2, totalActiveClients: 3, yourHash: 1.25 });
server("server_desync_float", { type: "desync", turn: 8, correctHash: 999.5, clientsWithCorrectHash: 3, totalActiveClients: 3 });
server("server_error_version", { type: "error", error: "version_mismatch", message: "refresh please", gitCommit: GIT }, false);
server("server_error_min", { type: "error", error: "banned" }, false);
server("server_lobby_info", { type: "lobby_info", lobby: {
  gameID, serverTime: 1700000002000, startsAt: 1700000060000, publicGameType: "ffa", listed: false,
  autoStartAt: 1700000120000, label: "Friday Night FFA", accent: "gold", featured: true, queued: true,
  boostedBy: P2, scenario: scenarioVersion, lobbyCreatorClientID: P1, gameConfig: fullConfig,
  clients: [
    { clientID: P1, username: "Alice", clanTag: null, verified: true, spectator: false, teamIndex: 1, levelBadge: 12345, cardBackground: "bg_gold" },
    { clientID: P2, username: "Bob99", clanTag: "ABC" },
  ],
}, myClientID: P1, myFriends: [P2, P3], groupToken: "grp-token-1", clanOverflowBlocked: true });
server("server_lobby_info_min", { type: "lobby_info", lobby: { gameID, serverTime: 1 }, myClientID: P1 }, false);
server("server_new_lobby", { type: "new_lobby", gameID: "bCd4Ef7H9x" });
server("server_redirect", { type: "redirect", gameID: "bCd4Ef7H9x" });

// lobby socket messages
lobby("lobby_full", { type: "full", serverTime: 1700000003000, gitCommit: GIT, active: false, games: {
  ffa: [{ gameID, numClients: 57, startsAt: 1700000060000, gameConfig: fullConfig, publicGameType: "ffa" }],
  hosted: [{ gameID: "bCd4Ef7H9x", numClients: 3, publicGameType: "hosted", label: "Custom Fun", accent: "blue", featured: false, autoStartAt: 1700000999000, custom: true, boosted: true, scenario: scenarioVersion }],
} });
lobby("lobby_full_min", { type: "full", serverTime: 1, games: {} });
lobby("lobby_counts", { type: "counts", serverTime: 1700000004000, counts: { [gameID]: 12, "bCd4Ef7H9x": 0 } });

function toJson(v: any): any {
  if (typeof v === "bigint") return { $bigint: v.toString() };
  if (Array.isArray(v)) return v.map(toJson);
  if (v && typeof v === "object") {
    const o: any = {};
    for (const [k, val] of Object.entries(v)) o[k] = val === undefined ? { $absent: true } : toJson(val);
    return o;
  }
  return v;
}
const out = { commit: GIT, vectors: vectors.map((v) => ({ ...v, msg: toJson(v.msg) })) };
fs.mkdirSync(path.dirname(OUT), { recursive: true });
fs.writeFileSync(OUT, JSON.stringify(out, null, 1));
console.log(`wrote ${vectors.length} vectors to ${OUT}`);
for (const v of vectors) console.log(v.name, v.hex.slice(0, 40) + (v.hex.length > 40 ? "..." : ""));
