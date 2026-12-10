// Engine sidecar: wraps the REAL @openfront/engine GameRunner in-process
// (createGameRunner + addTurn + executeNextTick, the tests/util/Setup.ts
// headless pattern) behind newline-JSON over stdio.
//
// Python -> {cmd:"init", id, gameStartInfo, clientID, repoDir, cacheDir, cdnBase?}
//          {cmd:"turn", turn}            (execute one tick, reply update)
//          {cmd:"query", id, kind, ...}  (player_actions/buildables/border/profile/
//                                         human_stats/spawn_candidates/map_info/best_transport_spawn/rl_obs)
//          {cmd:"selfplay", ...}         (optional: local singleplayer tick with synthetic intents)
// Sidecar -> {type:"initialized"|"init_error"|"update"|"query_result"|"error", ...}
//
// Map files: repo/resources/maps/<key>/ first (full clone), then cache dir,
// then HTTP fetch from cdnBase candidates (`maps/<key>/f`, `assets/maps/<key>/f`).
// Custom maps are unsupported here (scenario bundles not handled) -> init_error.
import { createGameRunner, GameRunner } from "@openfront/engine/GameRunner";
import { GameUpdateType } from "@openfront/engine-api/game/GameUpdates";
import { GameMapSize, GameMapType, UnitType } from "@openfront/engine-api/game/GameTypes";
import * as fs from "fs";
import * as path from "path";
import * as readline from "readline";

// Engine code logs to stdout ([GameImpl] Constructor...); stdout is our
// JSON-lines protocol channel, so divert console noise to stderr.
const _origLog = console.log;
console.log = (...a: any[]) => process.stderr.write(a.map(String).join(" ") + "\n");
console.info = console.log;
void _origLog;

const send = (o: any) => process.stdout.write(JSON.stringify(o) + "\n");
const errLine = (e: any) => send({ type: "error", error: String(e?.stack ?? e) });

function ser(v: any): any {
  if (typeof v === "bigint") return v.toString();
  if (Array.isArray(v)) return v.map(ser);
  if (v && typeof v === "object") {
    if (v instanceof Set) return [...v].map(ser);
    const o: any = {};
    for (const [k, x] of Object.entries(v)) if (x !== undefined) o[k] = ser(x);
    return o;
  }
  return v;
}

function mapKey(gameMap: string): string {
  const key = Object.keys(GameMapType).find((k) => (GameMapType as any)[k] === gameMap);
  if (!key) throw new Error(`unknown stock map: ${gameMap}`);
  return key.toLowerCase();
}

async function fetchOrRead(file: string, candidates: string[]): Promise<Buffer> {
  for (const p of candidates) {
    try {
      return fs.readFileSync(p);
    } catch { /* next */ }
  }
  throw new Error(`map file ${file} not found in any candidate location: ${candidates.join(", ")}`);
}

async function fetchHttp(url: string): Promise<Buffer | null> {
  try {
    const r = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
    if (!r.ok) return null;
    return Buffer.from(await r.arrayBuffer());
  } catch { return null; }
}

async function loadMapFiles(opts: any): Promise<any> {
  const { gameMap, gameMapSize } = opts.gameStartInfo.config;
  if (gameMap === "Custom") throw new Error("Custom/scenario maps unsupported in sidecar (no bundle handling)");
  const key = mapKey(gameMap);
  const files = gameMapSize === GameMapSize.Normal
    ? ["manifest.json", "map.bin", "map4x.bin"]
    : ["manifest.json", "map4x.bin", "map16x.bin"];
  const dirs: string[] = [];
  if (opts.repoDir) dirs.push(path.join(opts.repoDir, "resources", "maps", key));
  if (opts.cacheDir) dirs.push(path.join(opts.cacheDir, "maps", key));
  const out: any = { map: gameMap, mapSize: gameMapSize };
  for (const f of files) {
    let buf: Buffer | null = null;
    try { buf = await fetchOrRead(f, dirs.map((d) => path.join(d, f))); }
    catch {
      if (opts.cdnBase) {
        for (const base of [`${opts.cdnBase}/maps/${key}/${f}`, `${opts.cdnBase}/assets/maps/${key}/${f}`]) {
          buf = await fetchHttp(base);
          if (buf) break;
        }
      }
      if (!buf) {
        // last resort: extract from git object store of repo (sparse clones lack resources/)
        if (opts.repoDir) {
          try {
            const { execFileSync } = await import("child_process");
            buf = execFileSync("git", ["-C", opts.repoDir, "cat-file", "-p", `HEAD:resources/maps/${key}/${f}`], { maxBuffer: 256 * 1024 * 1024 });
          } catch { /* fall through */ }
        }
      }
      if (!buf) throw new Error(`cannot load map file ${f} for ${gameMap} (repo/cache/cdn/git all missed)`);
      if (opts.cacheDir) {
        const dest = path.join(opts.cacheDir, "maps", key, f);
        fs.mkdirSync(path.dirname(dest), { recursive: true });
        fs.writeFileSync(dest, buf);
      }
    }
    if (f === "manifest.json") out.manifest = JSON.parse(buf.toString("utf8"));
    else if (f === "map.bin") out.mapBin = new Uint8Array(buf);
    else if (f === "map4x.bin") out.map4xBin = new Uint8Array(buf);
    else if (f === "map16x.bin") out.map16xBin = new Uint8Array(buf);
  }
  return out;
}

let runner: GameRunner | null = null;
let ownClientID: string | null = null;
let pendingUpdates: any[] = [];

function playerByClientID(clientID: string): any {
  const g: any = (runner as any).game;
  // allPlayers(): players() filters to alive-only, which excludes us pre-spawn
  const all = g.allPlayers ? g.allPlayers() : g.players();
  return all.find((p: any) => p.clientID() === clientID) ?? null;
}

function playersSummary(): any[] {
  const g: any = (runner as any).game;
  const all = g.allPlayers ? g.allPlayers() : g.players();
  return all.map((p: any) => {
    let killedBy: any = null;
    let deathPosition: any = null;
    try {
      const ds = g.stats?.()?.getPlayerStats?.(p);
      killedBy = ds?.killedBy ?? null;
      deathPosition = ds?.deathPosition ?? null;
    } catch { /* ignore */ }
    return {
      id: p.id(), clientID: p.clientID(), username: p.name?.() ?? null,
      smallID: p.smallID(), type: p.type(), troops: p.troops(),
      gold: p.gold().toString(), tilesOwned: p.numTilesOwned(),
      isAlive: p.isAlive(), hasSpawned: p.hasSpawned(),
      team: p.team() ?? null, spawnTile: p.spawnTile() ?? null,
      killedBy, deathPosition, isDisconnected: p.isDisconnected?.() ?? false,
    };
  });
}

function ownSummary(): any {
  if (!ownClientID || !runner) return null;
  const p = playerByClientID(ownClientID);
  if (!p) return { found: false };
  const unitCounts: Record<string, number> = {};
  const ownUnits: any[] = [];
  for (const u of p.units()) {
    const t = u.type();
    unitCounts[t] = (unitCounts[t] ?? 0) + 1;
    if (t === UnitType.Warship || ownUnits.length < 200) {
      ownUnits.push({ id: u.id(), type: t, tile: u.tile(), troops: u.troops?.() ?? 0, level: u.level?.() ?? 0 });
    }
  }
  const attacks = (p.outgoingAttacks?.() ?? []).map((a: any) => ({
    id: a.id(), troops: a.troops(), retreating: a.retreating(),
    targetClientID: a.target()?.clientID?.() ?? null,
  }));
  return {
    found: true, id: p.id(), smallID: p.smallID(), troops: p.troops(),
    gold: p.gold().toString(), tilesOwned: p.numTilesOwned(), isAlive: p.isAlive(),
    hasSpawned: p.hasSpawned(), team: p.team() ?? null, unitCounts, ownUnits, attacks,
    allies: (p.allies?.() ?? []).map((a: any) => a.clientID?.() ?? a.id()),
  };
}

function tickSummary(gu: any): any {
  if (gu.errMsg) return { type: "update", tick: gu.tick ?? null, error: { errMsg: gu.errMsg, stack: String(gu.stack ?? "").slice(0, 2000) } };
  const updates = gu.updates ?? {};
  const hashes = updates[GameUpdateType.Hash] ?? [];
  const wins = updates[GameUpdateType.Win] ?? [];
  const out: any = {
    type: "update", tick: gu.tick,
    hash: hashes.length ? { tick: hashes[hashes.length - 1].tick, hash: hashes[hashes.length - 1].hash } : null,
    winner: null, players: null, own: null,
  };
  if (wins.length) {
    const w = wins[wins.length - 1];
    out.winner = { winner: ser(w.winner), allPlayersStats: ser(w.allPlayersStats) };
  }
  try { out.players = playersSummary(); } catch { /* partial */ }
  try { out.own = ownSummary(); } catch { /* partial */ }
  return out;
}

async function handleInit(msg: any) {
  try {
    const mapFiles = await loadMapFiles(msg);
    ownClientID = msg.clientID ?? null;
    pendingUpdates = [];
    runner = await createGameRunner(msg.gameStartInfo, msg.clientID ?? undefined, mapFiles, (gu: any) => {
      pendingUpdates.push(gu);
    });
    const g: any = (runner as any).game;
    send({
      type: "initialized", id: msg.id,
      map: { width: g.map().width(), height: g.map().height(), numLandTiles: g.map().numLandTiles() },
      own: ownSummary(),
    });
  } catch (e: any) {
    send({ type: "init_error", id: msg.id, error: String(e?.stack ?? e) });
  }
}

function handleTurn(msg: any) {
  try {
    if (!runner) throw new Error("turn before init");
    (runner as any).addTurn(msg.turn);
    pendingUpdates = [];
    let ok = (runner as any).executeNextTick();
    const summaries = pendingUpdates.map(tickSummary);
    // drain any additional queued ticks (start frames may carry several turns; caller sends singly)
    send({ type: "update", id: msg.id, ok, updates: summaries, last: summaries[summaries.length - 1] ?? null });
  } catch (e: any) { errLine(e); }
}

// --- rl_obs: exact observation snapshot for the openfront-ai ONNX policy ---
// Mirrors djmango/openfront-ai rust/engine/src/obs.rs entities()/legality()
// (itself a port of their fork's webbot obsCore.ts) so openfront_ai.obs can
// featurize against the live TS engine with the training-time layout.
// Grids ship as base64: packed u16 tile state (owner/fallout/defense bits,
// GameMapImpl.tileStateBuffer) + raw terrain bytes, full map resolution.
const RL_STRUCTURES = ["City", "Port", "Defense Post", "Missile Silo", "SAM Launcher", "Factory"];
const RL_LAUNCHABLE = ["Atom Bomb", "Hydrogen Bomb", "MIRV"];

function rlGoldGte(g: any, agent: any, unitType: string): boolean {
  try {
    const cost = g.unitInfo(unitType).cost(g, agent);
    const gold = agent.gold();
    return BigInt(gold) >= BigInt(cost);
  } catch { return false; }
}

function rlObs(): any {
  const g: any = (runner as any).game;
  const map = g.map();
  const width = map.width(), height = map.height();
  const all = g.allPlayers();
  const agent = ownClientID ? playerByClientID(ownClientID) : null;
  const cfg = g.config();
  const safe = <T,>(fn: () => T, dflt: T): T => { try { return fn(); } catch { return dflt; } };

  const players = all.map((p: any) => {
    const aliveP = safe(() => p.isAlive(), false);
    const relations = safe(() => all.filter((o: any) => o !== p)
      .map((o: any) => [o.smallID(), p.relation(o)] as [number, number])
      .filter(([, v]) => v !== 0), [] as [number, number][]);
    return {
      id: p.smallID(), pid: p.id(), type: p.type(),
      troops: safe(() => p.troops(), 0),
      gold: safe(() => p.gold().toString(), "0"),
      tiles: safe(() => p.numTilesOwned(), 0),
      alive: aliveP,
      traitor: safe(() => p.isTraitor(), false),
      embargoes: safe(() => (p.getEmbargoes?.() ?? []).map((e: any) => e.target().smallID()), [] as number[]),
      relations,
      reqsIn: safe(() => p.incomingAllianceRequests().map((r: any) => r.requestor().smallID()), [] as number[]),
      reqsOut: safe(() => p.outgoingAllianceRequests().map((r: any) => r.recipient().smallID()), [] as number[]),
      targets: safe(() => p.targets().map((t: any) => t.smallID()), [] as number[]),
      troopIncome: aliveP ? safe(() => cfg.troopIncreaseRate?.(p) ?? 0, 0) : 0,
      goldIncome: aliveP ? safe(() => String(cfg.goldAdditionRate?.(p) ?? 0), "0") : "0",
      team: safe(() => p.team() ?? null, null),
      doomsday: false, doomsdayTicks: 0,
    };
  });

  const alliances: any[] = [];
  const seen = new Set<string>();
  for (const p of all) {
    if (!safe(() => p.isAlive(), false)) continue;
    for (const al of safe(() => p.alliances(), [])) {
      const x = al.requestor().smallID(), y = al.recipient().smallID();
      const key = x < y ? `${x}:${y}` : `${y}:${x}`;
      if (!seen.has(key)) { seen.add(key); alliances.push([x, y, al.expiresAt()]); }
    }
  }

  const xy = (tile: number) => ({ x: map.x(tile), y: map.y(tile) });
  const units: any[] = [];
  for (const p of all) {
    if (!safe(() => p.isAlive(), false)) continue;
    for (const u of safe(() => p.units(), [])) {
      const t = u.tile();
      const tt = safe(() => u.targetTile(), undefined);
      const hasHealth = safe(() => u.hasHealth?.() ?? false, false);
      units.push({
        uid: u.id(), type: u.type(), owner: p.smallID(),
        x: map.x(t), y: map.y(t),
        tx: tt != null ? safe(() => map.x(tt), null) : null,
        ty: tt != null ? safe(() => map.y(tt), null) : null,
        samLock: safe(() => u.targetedBySAM(), false),
        level: safe(() => u.level(), 1),
        health: hasHealth ? safe(() => u.health(), null) : null,
        maxHealth: hasHealth ? safe(() => u.maxHealth(), null) : null,
        constructing: safe(() => u.isUnderConstruction(), false),
        cooldown: safe(() => u.isInCooldown(), false),
        station: safe(() => u.hasTrainStation(), false),
        troops: u.type() === UnitType.TransportShip ? Math.round(safe(() => u.troops(), 0)) : 0,
      });
      void xy;
    }
  }

  const terraSmall = safe(() => g.terraNullius().smallID(), 0);
  const attacks: any[] = [];
  for (const p of all) {
    if (!safe(() => p.isAlive(), false)) continue;
    for (const a of safe(() => p.outgoingAttacks(), [])) {
      const toSmall = safe(() => a.target()?.smallID?.() ?? 0, 0);
      const src = safe(() => a.sourceTile(), null);
      attacks.push({
        aid: String(a.id()), from: p.smallID(),
        to: toSmall === terraSmall ? 0 : toSmall,
        troops: Math.round(safe(() => a.troops(), 0)),
        retreating: safe(() => a.retreating(), false),
        srcX: src != null ? map.x(src) : null,
        srcY: src != null ? map.y(src) : null,
      });
    }
  }

  // legality (obs.rs legality())
  let legalActions: any = {};
  if (agent && safe(() => agent.isAlive(), false)) {
    const gold = agent.gold();
    const others = all.filter((p: any) => p.smallID() !== agent.smallID() && safe(() => p.isAlive(), false));
    const buildable: string[] = [];
    for (const t of [...RL_STRUCTURES, ...RL_LAUNCHABLE]) {
      if (rlGoldGte(g, agent, t)) buildable.push(t);
    }
    const hasPort = safe(() => agent.units(UnitType.Port).some((u: any) => !u.isUnderConstruction()), false);
    if (hasPort && rlGoldGte(g, agent, UnitType.Warship)) buildable.push(UnitType.Warship);
    const borders: number[] = [...safe(() => agent.borderTiles(), new Set())];
    const hasShore = borders.some((t: number) => safe(() => map.isShore(t), false));
    const bordersNeutral = borders.some((t: number) => {
      let found = false;
      safe(() => map.forEachNeighbor(t, (n: number) => {
        if (map.isLand(n) && !map.hasOwner(n)) found = true;
      }), undefined);
      return found;
    });
    const hasSilo = !safe(() => g.isSpawnImmunityActive(), false) &&
      safe(() => agent.units(UnitType.MissileSilo).some((u: any) =>
        !u.isUnderConstruction() && !u.isInCooldown()), false);
    const ownUnits = safe(() => agent.units(), []);
    const upgradable = ownUnits.filter((u: any) =>
      safe(() => agent.canUpgradeUnit(u), false) && rlGoldGte(g, agent, u.type())).map((u: any) => u.id());
    const deletable = safe(() => agent.canDeleteUnit(), false)
      ? ownUnits.filter((u: any) => map.isLand(u.tile()) && map.ownerID(u.tile()) === agent.smallID()).map((u: any) => u.id())
      : [];
    legalActions = {
      attackable: others.filter((p: any) => safe(() => agent.sharesBorderWith(p), false) && !safe(() => agent.isFriendly(p), false)).map((p: any) => p.smallID()),
      allianceRequestable: others.filter((p: any) => safe(() => agent.canSendAllianceRequest(p), false)).map((p: any) => p.smallID()),
      allianceRejectable: safe(() => agent.incomingAllianceRequests().map((r: any) => r.requestor().smallID()), []),
      breakable: safe(() => agent.alliances().map((a: any) => (a.requestor() === agent ? a.recipient() : a.requestor()).smallID()), []),
      targetable: others.filter((p: any) => safe(() => agent.canTarget(p), false)).map((p: any) => p.smallID()),
      donatableGold: others.filter((p: any) => safe(() => agent.canDonateGold(p), false)).map((p: any) => p.smallID()),
      donatableTroops: others.filter((p: any) => safe(() => agent.canDonateTroops(p), false)).map((p: any) => p.smallID()),
      embargoable: others.filter((p: any) => !safe(() => agent.hasEmbargoAgainst(p), false)).map((p: any) => p.smallID()),
      stopEmbargoable: safe(() => (agent.getEmbargoes?.() ?? []).map((e: any) => e.target().smallID()), []),
      extendable: safe(() => agent.alliances()
        .map((a: any) => (a.requestor() === agent ? a.recipient() : a.requestor()))
        .filter((o: any) => safe(() => agent.allianceInfo(o)?.canExtend ?? false, false))
        .map((o: any) => o.smallID()), []),
      buildableTypes: buildable,
      canBoat: safe(() => agent.unitCount(UnitType.TransportShip) < cfg.boatMaxNumber(), false) && hasShore,
      canExpand: bordersNeutral,
      hasSilo,
      troops: safe(() => agent.troops(), 0),
      gold: String(gold),
      attacks: safe(() => agent.outgoingAttacks().map((a: any) => String(a.id())), []),
      boats: ownUnits.filter((u: any) => u.type() === UnitType.TransportShip).map((u: any) => u.id()),
      warships: ownUnits.filter((u: any) => u.type() === UnitType.Warship).map((u: any) => u.id()),
      upgradable, deletable,
    };
  }

  const stateBuf = map.tileStateBuffer();
  const ownersB64 = Buffer.from(stateBuf.buffer, stateBuf.byteOffset, stateBuf.byteLength).toString("base64");
  let terrainArr: Uint8Array = (map as any).terrain;
  if (!(terrainArr instanceof Uint8Array) || terrainArr.length !== width * height) {
    terrainArr = new Uint8Array(width * height);
    for (let i = 0; i < width * height; i++) terrainArr[i] = map.terrainByte(i);
  }
  return {
    tick: safe(() => g.ticks(), 0), width, height,
    spawnPhase: safe(() => g.inSpawnPhase(), false),
    me: agent ? agent.smallID() : -1,
    alive: agent ? safe(() => agent.isAlive(), false) : false,
    players, units, attacks, alliances,
    doomsdayEnabled: false,
    legal: { spawn: safe(() => g.inSpawnPhase(), false), actions: legalActions },
    ownersB64, terrainB64: Buffer.from(terrainArr).toString("base64"),
  };
}

function handleQuery(msg: any) {
  const id = msg.id;
  try {
    if (!runner) throw new Error("query before init");
    const g: any = (runner as any).game;
    let result: any = null;
    const pidFor = (clientID: string) => {
      const p = clientID ? playerByClientID(clientID) : null;
      return p ? p.id() : (msg.playerID ?? null);
    };
    switch (msg.kind) {
      case "player_actions":
        result = ser((runner as any).playerActions(pidFor(msg.clientID), msg.x, msg.y, msg.units ?? undefined));
        break;
      case "player_buildables":
        result = ser((runner as any).playerBuildables(pidFor(msg.clientID), msg.x, msg.y, msg.units ?? undefined));
        break;
      case "player_border_tiles": {
        const bt = (runner as any).playerBorderTiles(pidFor(msg.clientID));
        result = { borderTiles: [...bt.borderTiles], count: bt.borderTiles.size };
        break;
      }
      case "player_profile":
        result = ser((runner as any).playerProfile(msg.smallID));
        break;
      case "human_stats":
        result = ser((runner as any).humanStats());
        break;
      case "human_disconnects":
        result = ser((runner as any).humanDisconnects());
        break;
      case "best_transport_spawn":
        result = { tile: (runner as any).bestTransportShipSpawn(pidFor(msg.clientID), msg.targetTile) };
        break;
      case "map_info":
        result = { width: g.map().width(), height: g.map().height(), numLandTiles: g.map().numLandTiles() };
        break;
      case "spawn_candidates": {
        const map = g.map();
        const w = map.width(), h = map.height();
        const total = w * h;
        const wanted = msg.limit ?? 800;
        const stride = Math.max(1, Math.floor(total / Math.max(1, wanted * 4)));
        const cands: any[] = [];
        for (let ref = 0; ref < total && cands.length < wanted; ref += stride) {
          if (!map.isLand(ref) || map.hasOwner(ref)) continue;
          const x = map.x(ref), y = map.y(ref);
          if (x < 3 || y < 3 || x >= w - 3 || y >= h - 3) continue; // spawn exec rejects edge tiles
          let landNeighbors = 0;
          map.forEachNeighbor(ref, (n: number) => { if (map.isLand(n)) landNeighbors++; });
          if (landNeighbors < 3) continue;
          // density in an 11x11 box: filters tiny islands/shore slivers the spawn execution rejects
          let dense = 0;
          for (let dy = -5; dy <= 5; dy++) for (let dx = -5; dx <= 5; dx++) {
            const nx = x + dx, ny = y + dy;
            if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
            if (map.isLand(map.ref(nx, ny))) dense++;
          }
          if (dense < 55) continue;
          cands.push({ tile: ref, x, y });
        }
        result = { candidates: cands, width: w, height: h, numLandTiles: map.numLandTiles() };
        break;
      }
      case "tile_owners": {
        const map = g.map();
        const bySmall = new Map(g.players().map((p: any) => [p.smallID(), p]));
        result = (msg.tiles as number[]).map((tile: number) => {
          const oid = map.ownerID(tile);
          const owner = oid ? bySmall.get(oid) : null;
          return { tile, ownerSmallID: oid || null, ownerClientID: owner?.clientID?.() ?? null, ownerID: owner?.id?.() ?? null };
        });
        break;
      }
      case "state":
        result = { players: playersSummary(), own: ownSummary() };
        break;
      case "rl_obs":
        result = rlObs();
        break;
      default:
        throw new Error(`unknown query kind ${msg.kind}`);
    }
    send({ type: "query_result", id, kind: msg.kind, result });
  } catch (e: any) {
    send({ type: "query_result", id, kind: msg.kind, error: String(e?.stack ?? e) });
  }
}

const rl = readline.createInterface({ input: process.stdin, terminal: false });
rl.on("line", async (line: string) => {
  if (!line.trim()) return;
  let msg: any;
  try { msg = JSON.parse(line); } catch (e) { errLine(e); return; }
  try {
    if (msg.cmd === "init") await handleInit(msg);
    else if (msg.cmd === "turn") handleTurn(msg);
    else if (msg.cmd === "query") handleQuery(msg);
    else if (msg.cmd === "ping") send({ type: "pong", id: msg.id });
    else if (msg.cmd === "shutdown") process.exit(0);
    else send({ type: "error", error: `unknown cmd ${msg.cmd}` });
  } catch (e) { errLine(e); }
});
send({ type: "ready" });
