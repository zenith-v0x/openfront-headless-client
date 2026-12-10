# Full local dev e2e: copy the reference clone to tmp/devserver (the clone
# itself is NEVER modified or npm-installed in place), npm ci there, boot the
# dev server (GAME_ENV=dev, ports 3000/3001/3002), create a private game and
# play it headlessly for ~35s asserting our spawn is relayed in a turn.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$repo = if ($env:OPENFRONT_REPO_DIR) { $env:OPENFRONT_REPO_DIR } else { Join-Path (Split-Path $root -Parent) "OpenFrontIO" }
$dest = Join-Path $root "tmp\devserver"
New-Item -ItemType Directory -Force $dest | Out-Null
robocopy (Join-Path $repo "src") (Join-Path $dest "src") /E /NFL /NDL /NJH /NJS | Out-Null
robocopy (Join-Path $repo "packages") (Join-Path $dest "packages") /E /NFL /NDL /NJH /NJS | Out-Null
Get-ChildItem $repo -File | Copy-Item -Destination $dest -Force
python (Join-Path $root "tmp\extract_maps.py") (Join-Path $dest "resources") resources/countries.json resources/QuickChat.json resources/tribeNameThemes.json
Push-Location $dest
try {
  if (-not (Test-Path "node_modules")) { npm ci --ignore-scripts --no-audit --no-fund }
  $env:GAME_ENV = "dev"; $env:TURNSTILE_SITE_KEY = "1x00000000000000000000AA"
  $env:API_KEY = "WARNING_DEV_API_KEY_DO_NOT_USE_IN_PRODUCTION"
  $env:ADMIN_BOT_API_KEY = "WARNING_DEV_ADMIN_BOT_KEY_DO_NOT_USE_IN_PRODUCTION"
  $env:DOMAIN = "localhost"; $env:GIT_COMMIT = "DEV"
  $srv = Start-Process node -ArgumentList "node_modules\tsx\dist\cli.mjs","src\server\Server.ts" -PassThru -NoNewWindow `
    -RedirectStandardOutput (Join-Path $root "tmp\devserver_out.log") -RedirectStandardError (Join-Path $root "tmp\devserver_err.log")
  Write-Host "dev server pid=$($srv.Id); waiting for :3001 ..."
  $ok = $false
  for ($i = 0; $i -lt 40; $i++) { Start-Sleep 2; if (Test-NetConnection 127.0.0.1 -Port 3001 -InformationLevel Quiet) { $ok = $true; break } }
  if (-not $ok) { throw "dev server did not listen on 3001; see tmp\devserver_err.log" }
  Push-Location $root
  try {
    python -m openfront_client create --dev-base http://localhost:3001 --dev-workers 2 --username DevE2E --git-commit DEV --duration 35 --start-immediately --record tmp\dev_record.jsonl
    if ($LASTEXITCODE -ne 0) { throw "client create/join exited $LASTEXITCODE" }
  } finally { Pop-Location }
  python -c "import json; ls=[json.loads(l) for l in open(r'$root\tmp\dev_record.jsonl',encoding='utf-8')]; sp=[x['msg']['turn'] for x in ls if x['dir']=='in' and x['msg'].get('type')=='turn' and any(i.get('type')=='spawn' for i in x['msg']['turn'].get('intents',[]))]; assert sp, 'no stamped spawn turn recorded'; print('DEV E2E OK spawn turn:', sp[0])"
} finally {
  Pop-Location
  if ($srv) { Stop-Process -Id $srv.Id -Force -ErrorAction SilentlyContinue }
}
