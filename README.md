# OpenFrontIO Headless Client

A headless Python client for [OpenFrontIO](https://github.com/openfrontio/OpenFrontIO):
pure-Python zbin wire codec + async transport + real engine sidecar (Node) +
strategy bot. It discovers the cluster, joins games over the binary WebSocket,
runs the deterministic engine locally, votes hash/winner like a browser
client, and plays via intents.

**Pinned wire commit:** `5593bffd28beb3b8af6e5a84c4b4566c64bff059`
(the reference clone at `../OpenFrontIO`). The wire is positional zbin with
**no version byte** — a client built for a different commit can silently
mis-decode. This client therefore discovers the server version from
`cluster.json`, refuses joins on schema-commit mismatch by default
(`--allow-version-mismatch` overrides), and handles the server's
`version_mismatch` error (which carries the server commit) loudly.

Prod at time of writing runs `fdcc0a3e…` (servers a/b/e, 22 workers), which
**differs** from the pin. Prod joining therefore requires
`--allow-version-mismatch` (and matching `--git-commit`); see Limitations.

## Architecture

```
                ┌─────────────── Python (this repo) ───────────────┐
                │  cli.py ──► runner.py ──► strategy.py (bot)      │
                │      │              │                            │
                │      │              └─► engine_bridge.py ──stdio JSON-lines──┐
                │      ├─► transport.py (GameClient/LobbyClient, ws)           │
                │      ├─► discovery.py (cluster.json, routing)            Node sidecar
                │      ├─► auth.py / turnstile_cfsolve.py                  (sidecar/)
                │      └─► schemas.py + zbin_codec.py (pure Python)        main.ts bundled
                └───────────────────────────────────────────────────┘   by esbuild→ES2020
                                   ▲                                        │
                     wss://host/wN (binary zbin frames)          createGameRunner (real engine)
```

The server is not authoritative: it relays intents bundled per 100 ms turn;
every client simulates deterministically, sends a per-tick hash, and the
winner/stats are majority-voted. Headless play therefore needs all three
pieces above. Blind mode (`--engine-sidecar off`, `--strategy blind`) is
provided but explicitly degraded: no hash/winner votes, no map-aware play.

Layout:

- `src/openfront_client/zbin_codec.py` — generic zbin codec (reader/writer,
  presence-bit headers incl. multi-byte spillover, LEB128/zigzag/float64/
  bigint, strings, mapped dictionary + `ZbContext`, discriminated/untagged
  unions, `zb.json`, stamped intents, arrays/records/tuples; rejects trailing
  bytes, non-minimal varints, bad ordinals, unknown dict indexes, oversized
  counts (2^20 budget, depth 64), invalid UTF-8).
- `src/openfront_client/schemas.py` — spec tables for every client/server/
  public-lobby message and nested GameConfig/GameStartInfo/Turn/intents,
  derived field-by-field from the TS schemas at the pinned commit. Field
  order here **is** the wire format.
- `src/openfront_client/intents.py` — typed intent builders (troop-bearing
  builders reject non-finite/negative troops like `Transport.isSendableTroops`).
- `src/openfront_client/transport.py` — `GameClient` (join/rejoin, 5 s ping,
  pre-admission buffering, dictionary seeding on `start`, pool-redirect
  follow-once, 10-attempt reconnect backoff with jitter, terminal-close
  latching, optional Turnstile retry, JSONL recording — never records tokens)
  and `LobbyClient`.
- `src/openfront_client/discovery.py` — cluster discovery, server pick
  (open > draining, never fenced; version-match semantics ported from
  `packages/shared/src/ServerList.ts`), letter routing, `simpleHash` worker
  routing (`util.py`).
- `src/openfront_client/engine_bridge.py` + `sidecar/` — Node sidecar wrapping
  the real `createGameRunner` in-process (the `tests/util/Setup.ts` headless
  pattern). Protocol: newline JSON (`init`/`turn`/`query`). Per tick: hash,
  winner, compact player/own summaries (gold as decimal strings). On-demand
  queries: `player_actions`, `player_buildables`, `player_border_tiles`,
  `player_profile`, `human_stats`, `tile_owners`, `spawn_candidates`,
  `best_transport_spawn`, `map_info`.
- `src/openfront_client/strategy.py` — `AggressiveBot` (default), `PassiveBot`,
  `TempoBot` (`--strategy tempo`, an original posture + weighted-scoring
  heuristic described below), `BlindBot`, `ManualStrategy` (stdin JSON
  intents). Pluggable `decide(State)`.
  The sibling `openfront_ai_model` repo adds `--strategy onnx-ai` (djmango
  ppo_v11 ONNX policy) via a lazy import here, a `State.rl_obs` snapshot from
  the sidecar's `rl_obs` query, and `--model-path/--model-id` CLI flags.
- `src/openfront_client/turnstile_cfsolve.py` — optional cfsolve provider (below).
- `src/openfront_client/api.py` — `create_game` / exists / game-info / listing HTTP.

## Install

```powershell
pip install -e .            # runtime dep: websockets only (HTTP is stdlib)
pip install -e ".[dev]"     # pytest
./scripts/setup_sidecar.ps1 # Node >= 20: sidecar deps + esbuild bundle (see below)
```

Engine sidecar needs Node and the reference clone (default `../OpenFrontIO`,
override `--repo` / `OPENFRONT_REPO_DIR`). The sidecar bundles the clone's
engine packages with esbuild at **ES2020** — this matters: at native
class-field targets (`tsx` defaults), fields initialize before
constructor-body parameter-property assignments, and engine code such as
`NationNukeBehavior` (field initializer calling `this.cost()` → `this.game`)
crashes the tick. ES2020 lowering emits in-order constructor assignments and
the engine runs clean (verified: replay of a live 297-turn game, tick 201
previously crashed deterministically). Map files load from, in order: the
clone's `resources/maps/<map>/` (full clones), `~/.cache/openfront-client/maps/`
(cache), `--cdn-base` (`maps/<key>/…` or `assets/maps/<key>/…`), and finally
`git cat-file HEAD:resources/maps/…` from the clone object store (sparse
clones). Custom/scenario maps are not supported by the sidecar.

## Quickstart — local dev (verified end-to-end)

```powershell
./scripts/dev_e2e.ps1     # copies clone to tmp/devserver (clone untouched), npm ci there,
                          # boots GAME_ENV=dev server, creates+plays a game, asserts spawn relay
```

Manual equivalent:

```powershell
# 1. dev server (in a COPY of the clone; never npm-install in the reference clone)
#    npm ci && npm run start:server-dev        (GAME_ENV=dev; workers on 3001/3002, master 3000)
# 2. create + play (dev servers report GIT_COMMIT=DEV):
python -m openfront_client create --dev-base http://localhost:3001 --dev-workers 2 `
  --username DevBot --git-commit DEV --duration 60 --start-immediately --record tmp\game.jsonl
# or join an existing lobby:
python -m openfront_client join --dev-base http://localhost:3001 --dev-workers 2 `
  --game-id <ID> --git-commit DEV --duration 60
```

In dev mode the play token is a UUID persistent ID persisted to
`~/.cache/openfront-client/state.json` (the localStorage analogue), stable
across restarts. Vite-proxy alternative: `--dev` (base `http://localhost:9000`,
2 workers) when you run `npm run dev` in the clone.

## Quickstart — production

```powershell
python -m openfront_client lobbies                       # read-only, no token needed
$env:OPENFRONT_JWT = "<your account JWT>"                # signed-in browser session token
python -m openfront_client join --game-id <ID> --username MyBot `
  --allow-version-mismatch --git-commit fdcc0a3e211fad86077a029a2d6a5346aa038615 `
  --duration 120 --record tmp\prod.jsonl
```

Reported honestly (2026-12-10, this machine): cluster discovery, lobby list
(37 games decoded from the `fdcc0a3e` server), sitekey fetch, a real cfsolve
Turnstile token (773 chars). A bare UUID token is rejected in prod
(`close_reason.invalid_token`), but a **guest JWT minted by the API's own
`/auth/refresh`** (see Logging in above) joined a live prod game as spectator:
`start` (28 players) + 245 turns decoded cleanly with the pinned schemas.
Prod *account* gameplay (spawn/attack as a logged-in user) was not verified —
no account login was performed here; the remaining gates are the
schema-commit drift above and the operator's bot policies.

### Logging in: `login` and `import-cookies`

Both commands feed the client's auth store (`~/.cache/openfront-client/state.json`
by default, `--state` to override; same file as the dev persistent ID) with
keys `jwt`, `jwt_exp`, `cookies[]`, `persistentID`. After either command,
`join`/`create` resolve the token automatically in this order: `--token`/env →
stored fresh JWT → refresh stored cookies at `POST /auth/refresh` → (dev only)
persisted UUID. Values are never printed — summaries mask them (`eyJhbG…wAw (310 chars)`).

How the site auth actually works (verified in `src/client/Auth.ts` +
`docs/Auth.md`): the JWT is **in-memory only** (15-min TTL); the browser
exchanges a 30-day HttpOnly refresh cookie at `POST https://api.openfront.io/auth/refresh`
(`credentials:"include"`). The live `Set-Cookie` names it `refreshToken`
(observed from prod), rotated per exchange. That endpoint also mints a
**guest** JWT+cookie with no prior login (verified live) — handy, but for
*your account* log in first (below).

```powershell
# 1) Interactive browser login (patchright extra; headed window, you log in)
pip install -e ".[browser]"          # one-time; core client works without it
patchright install chromium          # only if real Chrome is absent (see --browser)
python -m openfront_client login     # auto: real Chrome -> bundled Chromium
#    --browser chrome|chromium --timeout 300 --state PATH
#    Log in with your account in the window, then press Enter in the terminal
#    (auto-detection via /auth/refresh also fires — possibly on the guest
#    session, so log in FIRST if you want your account JWT).

# 2) Or import an exported session instead of a browser:
python -m openfront_client import-cookies --file cookies.txt        # Netscape cookies.txt
python -m openfront_client import-cookies --file storage_state.json # Playwright storageState / Cookie-Editor JSON
python -m openfront_client import-cookies --clipboard               # Windows clipboard (stdlib powershell, no GUI dep)
python -m openfront_client import-cookies --stdin
```

Formats accepted for import: Netscape/Mozilla `cookies.txt` (incl.
`#HttpOnly_` lines), JSON cookie arrays (Cookie-Editor/EditThisCookie),
Playwright `storageState` JSON (cookies + `origins[].localStorage`, incl.
the `player_persistent_id` key Auth.ts uses), a raw `Cookie:` header, or a
bare JWT. Resolution: fresh JWT used directly → else cookies exchanged at
`/auth/refresh` (rotated cookies stored back) → `player_persistent_id`
stored as identity. Exit codes: `0` JWT stored · `3` cookies stored but no
JWT · `2` nothing usable / bad input · `4` login timed out with nothing
captured. Where these land: `--state` file above; point `--token-env` at any
env var instead if you export the JWT yourself (never printed, so copy it
from the state file yourself if needed — treat that file as a secret).

Verified 2026-12-10 on this machine: `import-cookies` (netscape + clipboard,
masked output, clipboard restored after test) and a **headed real-Chrome**
`login` smoke (guest detection + 11 cookies captured/stored). Headless
Chromium gets a Cloudflare 403 challenge on the site here — headed is the
real path; `--headless` exists only as a labeled test smoke. No account
login was performed in verification (no human in the loop); the capture
paths are the identical code paths an account login flows through.

### Tokens, Turnstile, and cfsolve

- **Account JWT** (`--token` / `OPENFRONT_JWT`): issuer
  `https://api.openfront.io`, audience `openfront.io`. Get it from your own
  signed-in browser session (devtools). Never logged by this client.
- **Turnstile**: prod first joins require a Turnstile token (token mode) or an
  account pass (6 h, persistentId+IP). Providers (`--turnstile-provider`):
  - `cfsolve` (default in prod): obtains a token via
    [cfsolve](https://github.com/chris124567/cfsolve) (MIT, Rust). Verified
    interface: it is a Rust library + CLI binary `challenge`, **not** an HTTP
    service and not a Python package:
    `challenge --page <url> <outdir> --solve --fingerprint <profile.json> --sitekey <key> --blank-page`
    prints the token to stdout. Build it once (`cargo build --release --bin challenge`
    in a cfsolve clone; needs the pinned Rust toolchain + CMake + C/C++ compiler +
    libclang + Git) and point `--cfsolve-bin` / `CFSOLVE_BIN`, `--cfsolve-dir` /
    `CFSOLVE_DIR` (profile `profiles/safari-26-ios.json`) at it; `--cfsolve-proxy`,
    `--cfsolve-timeout`, `--cfsolve-page-url` also available.
    The sitekey is fetched legitimately from the picked server's
    `index.html` `BOOTSTRAP_CONFIG.turnstileSiteKey` (the same value
    `ClientEnv.turnstileSiteKey()` reads); override with `--turnstile-sitekey`.
    Flow: proactive token for the first join; if the server still closes
    pre-admission with `TurnstilePassRequired`/`TurnstileFailed`, exactly one
    fresh-token retry (mirroring `Transport.ts`), never a solving loop.
  - `manual`: only `--turnstile-token` / `OPENFRONT_TURNSTILE_TOKEN` from your
    own browser session; no retry fetching.
  - `none`: never; gate failures are fatal with an explanation.
  - Dev mode never uses a provider.
- **Risk notice (cfsolve):** automated Turnstile solving on production likely
  violates Cloudflare's and the game operator's terms and can get accounts or
  IPs banned; bots may also be reported/kicked in-game. This path exists
  because it was explicitly requested; the supported legit paths remain your
  account JWT/pass or a manually obtained token. Do not use `--turnstile-provider cfsolve`
  against services you don't have permission to automate.
- **curl_cffi (evaluated, opt-in):** HTTP defaults to stdlib urllib (verified:
  `api.openfront.io` Cloudflare-challenges httpx's fingerprint; urllib +
  browser UA passes cluster/API calls, and the lobby socket works directly).
  If that ever breaks, `pip install -e ".[curl]"` + `OPENFRONT_HTTP_BACKEND=curl_cffi`
  switches cluster/API HTTP to Chrome-impersonating curl_cffi. WebSocket
  transport is unaffected (already working).
- **jsdom (evaluated, not used):** the engine sidecar runs the pure engine
  (`packages/engine`) headless in Node; no DOM-dependent code is on that path,
  so jsdom would add weight for no verified benefit. Revisit only if a future
  DOM-coupled client path (e.g. `ClientEnv` in the browser bundle) is ported.

## CLI reference

| Command | Purpose |
| --- | --- |
| `login [--browser auto\|chrome\|chromium] [--timeout S]` | Headed browser login (patchright extra), capture session |
| `import-cookies (--file PATH\|--clipboard\|--stdin)` | Import cookies/JWT from exports into the auth store |
| `lobbies [--json] [--watch SEC]` | List public games (read-only; works on prod) |
| `join --game-id ID [--spectate] [--duration S] [--keep-alive]` | Join and play (bot/manual/blind) |
| `create [--config-json FILE\|JSON] [--max-players N] [--start-immediately] [--listed]` | POST `create_game`, join as creator, optionally start timer |

Common flags: `--username --clan-tag --token/--token-env --dev/--dev-base/--dev-workers
--api-base --cluster-url --site --server LETTER --host HOST --workers N --git-commit
--allow-version-mismatch --repo --cdn-base --state --verbose`, plus Turnstile flags
above. Exit codes: `0` ok, `2` auth/config error, `3` schema-commit mismatch
refused, `4` transport/server refused, `130` Ctrl-C.

Manual strategy: `--strategy manual`, then feed JSON intent lines on stdin
(e.g. `{"type":"spawn","tile":12345}` or `{"intent":{...}}`).

### Tempo strategy (`--strategy tempo`)

`TempoBot` is this client's own conventional heuristic brain — the
programmed alternative to the ML `onnx-ai` policy. Design, in brief:

- **Posture state machine** (`claim` / `stockpile` / `press` / `brace` /
  `finish`), chosen from territory share, troop density, land-loss trend
  over ~300 ticks, strongest border neighbor pressure and free-land
  contact. Switches are rate-limited (240-tick dwell) except entering
  `brace`, which fires immediately when outmatched or losing land.
- **Reserve model:** each posture holds back a base fraction of troops
  (0.18–0.78 by posture), plus a surcharge that grows with border-neighbor
  pressure and a smaller one while land is being lost. Attacks spend only
  troops above that reserve and below the posture's send fraction.
- **Target scoring:** border enemies are ranked by a weighted sum of
  relative strength, economic lure (log gold ratio), frontier contact
  share, spawn-to-spawn reach, territory prize, a risk term for chunks
  smaller than the enemy army, and a bonus for nearly undefended foes.
  Neutral land competes with the best player target on the same scale
  shape. Per-posture score floors and foe-strength caps gate the attack.
- **Build scoring:** buildables from `player_buildables` (anchored at our
  spawn tile by the runner) are ranked by intrinsic value × saturation
  (1/(1+0.55·count)) × cost term × posture multiplier, with a first-copy
  bonus for the first city/factory and territory-scaled caps per type.
  Deep cash triggers bulk upgrades instead.
- **Hooks:** `brace` recalls the largest detached attack and stops new
  ones; `press`/`finish` may fire one Atom Bomb at the strongest enemy's
  spawn when a silo exists and a large gold buffer remains; warships hunt
  the weakest enemy, boats land only when land-closed or finishing; a
  pact is offered to the strongest border neighbor when it could hurt us.

Numbers are documented at each site in `strategy.py` with the reasoning
behind them. Tests: `tests/test_tempo.py` (posture transitions, build and
target ranking, reserve math) and opt-in `tests/test_tempo_smoke.py`
(`OPENFRONT_TEMPO_SMOKE=1`: 1200 real sidecar ticks on Onion, asserting
tiles/troops grow well past the spawn footprint).

## Tests

```powershell
python -m pytest tests -q     # 128 passed, 2 skipped at time of writing (see below)
./scripts/gen_vectors.ps1     # regenerate the 71 golden vectors from real TS schemas
```

- `tests/test_vectors.py` — 71 vectors generated from the real schemas
  (`tools/gen_vectors.ts`; how: `tests/vectors/README.md`), byte-exact both
  directions, incl. dictionary-seeded turns, inline pre-start joins, lobby
  full/counts, GameConfig presence-header spillover, bigint stats, mapped
  escape for outsider ids (`ADMINBOT`).
- `tests/test_codec_unit.py` — golden primitives from the clone's
  `tests/zbin/golden.test.ts`, rejection cases (trailing/non-minimal/
  truncated/bad ordinal/unknown dict index/invalid UTF-8/oversized counts),
  `simpleHash`, intent-builder troop validation.
- `tests/test_discovery_strategy.py` — cluster pick (open > draining > never
  fenced), letter routing, reconnect backoff schedule, strategy spawn/attack/
  build decisions.
- `tests/test_tempo.py` — TempoBot posture transitions (claim/stockpile/press/
  brace/finish, dwell, land-anchor trend), build-priority and attack-target
  ranking under constructed scenarios, reserve math. `test_tempo_smoke.py` is an
  opt-in (`OPENFRONT_TEMPO_SMOKE=1`) 1200-tick real-sidecar run.
- `tests/test_integration_mock.py` — half-integration against a Node mock
  server using the **real** TS schemas (join → lobby_info → start → turns →
  stamped spawn echo); cfsolve provider mocked with a fake binary. Skips
  cleanly when `tools/vecgen` deps are not installed.
- `tests/test_session.py` — import formats (netscape/JSON/storageState/header/
  bare JWT), masked summaries, store+refresh precedence, clipboard (stubbed
  subprocess), browser-login extraction against a fake Playwright.
- `scripts/dev_e2e.ps1` — full local dev-server e2e (verified: spawn intent
  relayed in a stamped turn by the real server; engine ran beside it).

## Limitations & risks

- **Schema drift is the big one.** Pinned `5593bffd…` ≠ prod `fdcc0a3e…`.
  The prod lobby-list message happened to decode cleanly, but game frames on
  prod may mis-decode silently (or fail loudly — decode errors are counted,
  logged by size only, and force reconnect after 3 consecutive). Re-pin by
  re-deriving `schemas.py` from the new TS sources and regenerating vectors.
- **Prod gameplay unverified** (needs your account JWT; UUID tokens are
  dev-only — verified `invalid_token` close). Hash/winner votes are only as
  correct as the engine run: sidecar restart replays all recorded turns, but
  a deterministic engine crash for a config degrades to blind mode loudly
  instead of voting garbage.
- **cfsolve** needs a Rust build (one-time, minutes) and carries the ToS/ban
  risk above; without the binary the provider fails with build instructions
  and the client falls back to joining token-less (server gate then applies).
- Custom/scenario maps unsupported in the sidecar; map loading from prod CDN
  depends on `--cdn-base` correctness (repo/cache/git paths are the verified
  ones). Self-play/singleplayer mode not implemented (engine via server turns
  only).
- Encountered upstream quirk: under tsx/native-field emit, `NationNukeBehavior`
  crashes at first initialization; the ES2020 esbuild bundle avoids it
  (verified by full replay). If you run the sidecar under tsx manually
  (`sidecar/main.ts`), expect that crash on nations-enabled games.

## License / attribution

Independent Python reimplementation of the wire protocol and client logic,
written from the OpenFrontIO sources (AGPL-3.0-or-later). No TS code is copied
beyond enum/field tables and short behavioral ports (`simpleHash`, reconnect
backoff, presence-header packing) with the semantics verified against golden
vectors generated by the real schemas. cfsolve is MIT (its `vendor/` patches
keep their own licenses) and is used as an external binary, not vendored.
Respect the game operator's terms, rate limits, and other players.
