# Deploy delivery-harness-w2:larkspur-verified-4 in place of the running container. Run ONLY between Sim Hours runs.
# Keeps: the data volume (SQLite, releases, ledgers), the old container (renamed, stopped) and the old image (rollback).
# Never prints secrets: the old container's settings are copied through a temporary env-file that is deleted afterwards.
$ErrorActionPreference = "Stop"
$new      = "delivery-harness-w2:larkspur-verified-4"
$old      = "delivery-harness-preflight"
$prev     = "delivery-harness-preflight-prev"
$volume   = "delivery-harness-preflight-data"
$port     = "8082"
$root     = Split-Path -Parent $PSScriptRoot
$stamp    = Get-Date -Format "yyyyMMdd-HHmmss"
$backup   = Join-Path $root "docker-backups"

# 0. preconditions
docker image inspect $new | Out-Null
if (-not (docker ps -q -f "name=^$old$")) { throw "$old is not running; nothing to replace (use rollback-larkspur.ps1 to inspect state)" }
$probe = @'
import sqlite3
c = sqlite3.connect("/data/workdir/harness.sqlite3")
print(c.execute("select count(*) from orders where state not in ('live','failed','done','retired')").fetchone()[0])
'@
$busy = $probe | docker exec -i $old python -
if ([int]$busy -ne 0) { throw "$busy order(s) are still being built. Wait for them to finish, then re-run." }

# 1. back up the data volume (does not stop anything)
New-Item -ItemType Directory -Force $backup | Out-Null
docker run --rm -v "${volume}:/data:ro" -v "${backup}:/backup" --entrypoint tar $new czf "/backup/preflight-data-$stamp.tgz" -C /data .
if (-not (Test-Path (Join-Path $backup "preflight-data-$stamp.tgz"))) { throw "backup was not written" }
Write-Host "backup: docker-backups\preflight-data-$stamp.tgz"

# 2. copy the application settings (not image defaults) into a temporary env-file
$skip = "PATH","LANG","GPG_KEY","PYTHON_VERSION","PYTHON_SHA256","PYTHONPATH","PYTHONUNBUFFERED"
$envFile = Join-Path $env:TEMP "harness-env-$stamp.txt"
docker inspect $old --format "{{range .Config.Env}}{{println .}}{{end}}" |
  Where-Object { $_ -and $skip -notcontains ($_ -split "=",2)[0] } | Set-Content -Encoding ascii $envFile

try {
  # 3. stop the old container (kept, renamed, will not restart by itself)
  docker stop $old | Out-Null
  docker update --restart=no $old | Out-Null
  docker rename $old $prev

  # 4. start the new one on the same volume and port
  docker run -d --name $old --restart unless-stopped -p "${port}:8080" -v "${volume}:/data" --env-file $envFile $new | Out-Null
} finally {
  Remove-Item -Force $envFile -ErrorAction SilentlyContinue
}

# 5. health
$ok = $false
foreach ($i in 1..30) {
  Start-Sleep -Seconds 2
  try { if ((Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/healthz").StatusCode -eq 200) { $ok = $true; break } } catch {}
}
if (-not $ok) {
  Write-Host "NEW CONTAINER IS NOT HEALTHY - rolling back automatically" -ForegroundColor Red
  docker rm -f $old | Out-Null
  docker rename $prev $old
  docker update --restart=unless-stopped $old | Out-Null
  docker start $old | Out-Null
  throw "deploy failed health check; previous container restored"
}
Write-Host "healthy. image:" (docker inspect $old --format "{{.Config.Image}}")
Write-Host "gateway-status:"; (Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/gateway-status").Content
Write-Host "Previous container kept as '$prev' (stopped). Rollback: deploy-procedures\rollback-larkspur.ps1"
