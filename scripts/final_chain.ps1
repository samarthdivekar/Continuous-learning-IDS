# Final-submission experiments on CIC-IDS2017: the 2017 steps of review_chain.ps1 / review_chain2.ps1, in priority
# order, run one after another on the GPU. CSE-CIC-IDS2018 steps stay in those scripts (they need the 2018 data).
# Each step's start/end and exit code go to logs/chain_final.steps.log; output to logs/chain_final_<id>.*.log.
# Re-running skips steps whose marker file already exists.
#
#   powershell -ExecutionPolicy Bypass -File scripts\final_chain.ps1
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force "logs" | Out-Null
$py = Join-Path $root ".venv\Scripts\python.exe"
$steps = "logs\chain_final.steps.log"
$env:PYTHONIOENCODING = "utf-8"

$CTX = "ffnn_ctx_ewc_replay ffnn_ctx_joint xgboost_replay xgboost_joint xgboost_ctx_replay"
$DROP = "features.drop=[dst_port,protocol,fwd_init_win_bytes,bwd_init_win_bytes]"
$T = "split.strategy=temporal_attack"
$M17 = "results\cicids2017\multiclass"

$plan = @(
  # RQ1: graph vs window host context, while learning attacks in sequence (interleaved, 3 seeds)
  @{ id = "ctx17";     done = "$M17\continual\seed44\final_predictions_xgboost_ctx_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --seeds 42 43 44 --no-checkpoints --models $CTX" },
  # RQ3: standard continual-learning baselines on the same graph network (interleaved, 3 seeds)
  @{ id = "cl17";      done = "$M17\continual\seed44\final_predictions_gnn_derpp.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --seeds 42 43 44 --no-checkpoints --models gnn_lwf gnn_derpp" },
  # RQ2a: shortcut features removed (temporal, 5 seeds)
  @{ id = "drop17t";   done = "$M17\continual_temporal_noshortcut\seed46\final_predictions_ffnn_ctx_ewc_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --set $T $DROP --seeds 42 43 44 45 46 --out-name continual_temporal_noshortcut --no-checkpoints --models gnn_ewc_replay ffnn_ewc_replay ffnn_ctx_ewc_replay" },
  # RQ1 and RQ3 on the harder temporal split (5 seeds)
  @{ id = "ctx17t";    done = "$M17\continual_temporal\seed46\final_predictions_xgboost_ctx_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --set $T --seeds 42 43 44 45 46 --out-name continual_temporal --no-checkpoints --models $CTX" },
  @{ id = "cl17t";     done = "$M17\continual_temporal\seed46\final_predictions_gnn_derpp.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --set $T --seeds 42 43 44 45 46 --out-name continual_temporal --no-checkpoints --models gnn_lwf gnn_derpp" },
  # RQ1 on unseen attacks: can window context alone catch an attack it never saw? (binary LOAO, 3 seeds)
  @{ id = "loao17_42"; done = "results\cicids2017\binary\loao_ctx\loao.csv";
     args = "-m experiments.run_loao --dataset cicids2017 --label-mode binary --seed 42 --out-name loao_ctx --models ffnn_ctx_naive xgboost_ctx_static" },
  @{ id = "loao17_43"; done = "results\cicids2017\binary\loao_ctx_seed43\loao.csv";
     args = "-m experiments.run_loao --dataset cicids2017 --label-mode binary --seed 43 --out-name loao_ctx_seed43 --models ffnn_ctx_naive xgboost_ctx_static" },
  @{ id = "loao17_44"; done = "results\cicids2017\binary\loao_ctx_seed44\loao.csv";
     args = "-m experiments.run_loao --dataset cicids2017 --label-mode binary --seed 44 --out-name loao_ctx_seed44 --models ffnn_ctx_naive xgboost_ctx_static" },
  # RQ2c: the graph without the degree node feature (temporal, 5 seeds)
  @{ id = "nodeg17t";  done = "$M17\continual_temporal_nodegree\seed46\final_predictions_gnn_ewc_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --set $T graph.node_features=constant --seeds 42 43 44 45 46 --out-name continual_temporal_nodegree --no-checkpoints --models gnn_ewc_replay" },
  # RQ3: five seeds for the interleaved headline table, and for the context models beside it
  @{ id = "seeds17";   done = "$M17\continual\seed46\final_predictions_gnn_ewc_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --seeds 45 46 --no-checkpoints" },
  @{ id = "more17";    done = "$M17\continual\seed46\final_predictions_xgboost_ctx_replay.parquet";
     args = "-m experiments.run_continual --dataset cicids2017 --label-mode multiclass --seeds 45 46 --no-checkpoints --models $CTX gnn_lwf gnn_derpp" }
)

"[$(Get-Date -Format HH:mm:ss)] FINAL CHAIN START ($($plan.Count) steps)" | Add-Content $steps
$i = 0
foreach ($s in $plan) {
  $i++
  if (Test-Path $s.done) { "[$(Get-Date -Format HH:mm:ss)] STEP $i/$($plan.Count) $($s.id) SKIP (done)" | Add-Content $steps; continue }
  "[$(Get-Date -Format HH:mm:ss)] STEP $i/$($plan.Count) $($s.id) START $($s.args)" | Add-Content $steps
  $p = Start-Process -FilePath $py -ArgumentList $s.args -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput "logs\chain_final_$($s.id).out.log" -RedirectStandardError "logs\chain_final_$($s.id).err.log"
  "[$(Get-Date -Format HH:mm:ss)] STEP $i/$($plan.Count) $($s.id) END rc=$($p.ExitCode)" | Add-Content $steps
}
"[$(Get-Date -Format HH:mm:ss)] ALL DONE" | Add-Content $steps
