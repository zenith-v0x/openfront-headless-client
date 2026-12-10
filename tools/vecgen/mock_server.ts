// Mock game server using the REAL @openfront/shared schemas (half-integration
// test): encodes server frames exactly like the prod server and decodes the
// Python client's frames. Flow: join -> lobby_info -> start -> turn1 ->
// (client spawn intent) -> turn2 containing the client's stamped spawn.
import { createGameWireContext, decodeClientMessage, encodeServerMessage } from "@openfront/shared/ZbinWire";
import { WebSocketServer } from "ws";

const P1 = "Ab3dEf7H";
const P2 = "Xy9Kw2Pq";
const config: any = {
  gameMap: "World", difficulty: "Medium", donateGold: false, donateTroops: false,
  gameType: "Private", gameMode: "Free For All", gameMapSize: "Normal",
  nations: 10, bots: 0, infiniteGold: false, infiniteTroops: false,
  instantBuild: false, randomSpawn: false,
};
const players: any[] = [
  { clientID: P1, username: "Alice", clanTag: null, isLobbyCreator: true },
  { clientID: P2, username: "Bob99", clanTag: "ABC" },
];
const ctx = createGameWireContext(players);
const wss = new WebSocketServer({ port: 0, host: "127.0.0.1" });
wss.on("listening", () => {
  const addr: any = wss.address();
  console.log(JSON.stringify({ type: "ready", port: addr.port }));
});
wss.on("connection", (ws: any) => {
  let myClientID = P1;
  const send = (m: any) => ws.send(encodeServerMessage(m, m.type === "start" ? undefined : ctx));
  ws.on("message", (data: any) => {
    let msg: any;
    try { msg = decodeClientMessage(new Uint8Array(data), undefined); }
    catch (e: any) { console.error("decode fail", String(e)); return; }
    if (msg.type === "join" || msg.type === "rejoin") {
      send({ type: "lobby_info", lobby: { gameID: msg.gameID, serverTime: 1700000000000, gameConfig: config,
        clients: players.map((p) => ({ clientID: p.clientID, username: p.username, clanTag: p.clanTag })) }, myClientID });
      send({ type: "start", turns: [{ turnNumber: 1, intents: [{ type: "spawn", tile: 111, clientID: P2 }] }],
        gameStartInfo: { gameID: msg.gameID, lobbyCreatedAt: 1700000000000, config, players }, lobbyCreatedAt: 1700000000000, myClientID });
      send({ type: "turn", turn: { turnNumber: 2, intents: [] } });
    } else if (msg.type === "intent") {
      const it = msg.intent;
      send({ type: "turn", turn: { turnNumber: 3, intents: [{ ...it, clientID: myClientID }] } });
    } else if (msg.type === "hash") {
      send({ type: "turn", turn: { turnNumber: 4, intents: [] } });
    }
  });
});
setTimeout(() => process.exit(0), 120000);
