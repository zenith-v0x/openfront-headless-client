# Install sidecar deps (esbuild+zod) and pre-build the engine bundle.
# Requires: node >= 20, npm. The reference clone is read-only for this script.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$sidecar = Join-Path $root "sidecar"
Push-Location $sidecar
try {
  npm install --ignore-scripts --no-audit --no-fund
  $repo = if ($env:OPENFRONT_REPO_DIR) { $env:OPENFRONT_REPO_DIR } else { Join-Path (Split-Path $root -Parent) "OpenFrontIO" }
  $env:OPENFRONT_REPO_DIR = $repo
  python -c "import sys; sys.path.insert(0, r'$root\src'); from openfront_client.engine_bridge import EngineBridge; b=EngineBridge(); print(b._ensure_bundle())"
} finally { Pop-Location }
Write-Host "sidecar bundle ready: sidecar\dist\main.mjs"
