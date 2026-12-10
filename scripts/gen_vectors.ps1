# Regenerate tests/vectors/vectors.json from the REAL schemas in the reference clone.
# Requires: node, the clone at ..\OpenFrontIO (override with $env:OPENFRONT_REPO_DIR), network for npm (first run only).
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$repo = if ($env:OPENFRONT_REPO_DIR) { $env:OPENFRONT_REPO_DIR } else { Join-Path (Split-Path $root -Parent) "OpenFrontIO" }
$vecgen = Join-Path $root "tools\vecgen"
# Materialize resources/*.json the engine imports (sparse clones lack resources/).
New-Item -ItemType Directory -Force (Join-Path $vecgen "resources") | Out-Null
foreach ($f in @("QuickChat.json", "tribeNameThemes.json")) {
  $dest = Join-Path $vecgen "resources\$f"
  if (-not (Test-Path $dest)) {
    python -c "import subprocess,sys; d=subprocess.run(['git','-C',sys.argv[1],'cat-file','-p','HEAD:resources/'+sys.argv[2]],capture_output=True,check=True).stdout; open(sys.argv[3],'wb').write(d)" $repo $f $dest
  }
}
Push-Location $vecgen
try {
  if (-not (Test-Path "node_modules\tsx")) { npm install --ignore-scripts --no-audit --no-fund }
  node node_modules\tsx\dist\cli.mjs --tsconfig tsconfig.json ../gen_vectors.ts (Join-Path $root "tests\vectors\vectors.json")
} finally { Pop-Location }
Write-Host "vectors written to tests\vectors\vectors.json"
