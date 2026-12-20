# Roll back to the previous container/image. Run between Sim Hours runs. Data volume is untouched (no schema change was made).
# Option A (default): restore the stopped previous container made by deploy-larkspur-verified-4.ps1.
# Option B: -Image delivery-harness-w2:larkspur-hardened   (older known-good image) started fresh on the same volume.
param([string]$Image = "")
$ErrorActionPreference = "Stop"
$name = "delivery-harness-preflight"; $prev = "delivery-harness-preflight-prev"
$volume = "delivery-harness-preflight-data"; $port = "8082"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"

if ($Image) {
  docker image inspect $Image | Out-Null
  $skip = "PATH","LANG","GPG_KEY","PYTHON_VERSION","PYTHON_SHA256","PYTHONPATH","PYTHONUNBUFFERED"
  $src = if (docker ps -aq -f "name=^$prev$") { $prev } else { $name }
  $envFile = Join-Path $env:TEMP "harness-env-$stamp.txt"
  docker inspect $src --format "{{range .Config.Env}}{{println .}}{{end}}" |
    Where-Object { $_ -and $skip -notcontains ($_ -split "=",2)[0] } | Set-Content -Encoding ascii $envFile
  try {
    if (docker ps -aq -f "name=^$name$") { docker rm -f $name | Out-Null }
    docker run -d --name $name --restart unless-stopped -p "${port}:8080" -v "${volume}:/data" --env-file $envFile $Image | Out-Null
  } finally { Remove-Item -Force $envFile -ErrorAction SilentlyContinue }
} else {
  if (-not (docker ps -aq -f "name=^$prev$")) { throw "$prev does not exist; use -Image delivery-harness-w2:larkspur-verified (or larkspur-hardened)" }
  if (docker ps -aq -f "name=^$name$") { docker rm -f $name | Out-Null }
  docker rename $prev $name
  docker update --restart=unless-stopped $name | Out-Null
  docker start $name | Out-Null
}
foreach ($i in 1..30) {
  Start-Sleep -Seconds 2
  try { if ((Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/healthz").StatusCode -eq 200) { Write-Host "healthy:" (docker inspect $name --format "{{.Config.Image}}"); exit 0 } } catch {}
}
throw "container did not become healthy; inspect with: docker logs $name"
