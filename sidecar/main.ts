// Engine sidecar: wraps the REAL @openfront/engine GameRunner in-process
// (createGameRunner + addTurn + executeNextTick, the tests/util/Setup.ts
// headless pattern) behind newline-JSON over stdio.
//
// Python -> {cmd:"init", id, gameStartInfo, clientID, repoDir, cacheDir, cdnBase?}
//          {cmd:"turn", turn}            (execute one tick, reply update)
//          {cmd:"query", id, kind, ...}  (player_actions/buildables/border/profile/
//                                         human_stats/spawn_candidates/map_info/best_transport_spawn)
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
