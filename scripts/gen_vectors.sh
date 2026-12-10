#!/usr/bin/env bash
# Regenerate tests/vectors/vectors.json from the REAL schemas in the reference clone.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="${OPENFRONT_REPO_DIR:-$ROOT/../OpenFrontIO}"
VECGEN="$ROOT/tools/vecgen"
mkdir -p "$VECGEN/resources"
for f in QuickChat.json tribeNameThemes.json; do
  if [ ! -f "$VECGEN/resources/$f" ]; then
    git -C "$REPO" cat-file -p "HEAD:resources/$f" > "$VECGEN/resources/$f"
  fi
done
cd "$VECGEN"
[ -d node_modules/tsx ] || npm install --ignore-scripts --no-audit --no-fund
node node_modules/tsx/dist/cli.mjs --tsconfig tsconfig.json ../gen_vectors.ts "$ROOT/tests/vectors/vectors.json"
