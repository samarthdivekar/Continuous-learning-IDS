# Attacker-spread curve on CIC-IDS2017 (3 seeds): each model is trained once through the task sequence and scored
# with the window's attack flows spread over k fresh source hosts (src/graph/ip_remap.py), plus the random_src extreme.
# The per-flow FFNN is the control (never sees hosts); the host-context FFNN shows whether window counts break too.
#
#   powershell -ExecutionPolicy Bypass -File scripts\spread_chain.ps1
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force "logs" | Out-Null
$py = Join-Path $root ".venv\Scripts\python.exe"
$steps = "logs\chain_spread.steps.log"
$env:PYTHONIOENCODING = "utf-8"

$MODELS = "gnn_ewc_replay ffnn_ewc_replay ffnn_ctx_ewc_replay"
$MODES = "none spread_4 spread_16 spread_64 spread_256 spread_all random_src"
$plan = @(
  @{ id = "spread42"; out = "attacker_spread";        seed = 42 },
  @{ id = "spread43"; out = "attacker_spread_seed43"; seed = 43 },
  @{ id = "spread44"; out = "attacker_spread_seed44"; seed = 44 }
)
"[$(Get-Date -Format HH:mm:ss)] SPREAD CHAIN START" | Add-Content $steps
foreach ($s in $plan) {
  $done = "results\cicids2017\multiclass\$($s.out)\summary.csv"
  if (Test-Path $done) { "[$(Get-Date -Format HH:mm:ss)] $($s.id) SKIP (done)" | Add-Content $steps; continue }
  $a = "-m experiments.run_ip_remap --dataset cicids2017 --label-mode multiclass --seed $($s.seed) --out-name $($s.out) --models $MODELS --modes $MODES"
  "[$(Get-Date -Format HH:mm:ss)] $($s.id) START $a" | Add-Content $steps
  $p = Start-Process -FilePath $py -ArgumentList $a -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput "logs\chain_spread_$($s.id).out.log" -RedirectStandardError "logs\chain_spread_$($s.id).err.log"
  "[$(Get-Date -Format HH:mm:ss)] $($s.id) END rc=$($p.ExitCode)" | Add-Content $steps
}
"[$(Get-Date -Format HH:mm:ss)] ALL DONE" | Add-Content $steps
