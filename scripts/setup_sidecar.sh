#!/usr/bin/env bash
# Install sidecar deps (esbuild+zod) and pre-build the engine bundle.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/sidecar"
npm install --ignore-scripts --no-audit --no-fund
OPENFRONT_REPO_DIR="${OPENFRONT_REPO_DIR:-$ROOT/../OpenFrontIO}" \
  python3 -c "import sys; sys.path.insert(0, '$ROOT/src'); from openfront_client.engine_bridge import EngineBridge; print(EngineBridge()._ensure_bundle())"
echo "sidecar bundle ready: sidecar/dist/main.mjs"
