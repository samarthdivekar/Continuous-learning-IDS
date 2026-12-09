# War Room: back to the start of the show in one command.
#
#   powershell -ExecutionPolicy Bypass -File scripts\demo_reset.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\demo_reset.ps1 -Snapshot ""     # keep the current model
#
# Restarts every range container (so no iptables rule survives), deletes the War Room site's flows,
# incidents, timeline events and proposed actions, clears attack runs (stopwatch) and the naive shadow
# (meters), and loads the starting model snapshot (default "demo-start"). Other sites are not touched.
# Needs the stack running (scripts\run_stack.ps1) and Docker Desktop.
param([string]$Server = "http://127.0.0.1:8000", [string]$Snapshot = "demo-start")

$ErrorActionPreference = "Stop"
docker info --format "{{.ServerVersion}}" *> $null
if ($LASTEXITCODE -ne 0) { Write-Error "Docker Desktop is not running. Start it first." }
$body = @{ snapshot = $(if ($Snapshot) { $Snapshot } else { $null }); restart_range = $true } | ConvertTo-Json
Write-Host "resetting the War Room (fresh range containers take about 15 s)..."
$r = Invoke-RestMethod -Method Post -Uri "$Server/warroom/reset" -ContentType "application/json" -Body $body -TimeoutSec 600
Write-Host ("range: {0} containers up" -f $r.range.containers.Count)
Write-Host ("deleted: {0} flows, {1} chunks of War Room traffic" -f $r.deleted_flows, $r.deleted_windows)
if ($r.model.error) { Write-Warning "model: $($r.model.error) (the live model was left as it is)" }
elseif ($r.model) { Write-Host ("model: snapshot '{0}' loaded as v{1}" -f $r.model.loaded, $r.model.version) }
Write-Host "ready: open http://localhost:8080/warroom/ and http://localhost:8080/attacker/"
