"""Build the War Room's starting model ("demo-start"), reproducibly, on this laptop.

    python scripts/demo_prepare.py --teach portscan,ddos,ssh_bruteforce

  1. back to the trained model (the lab-trained checkpoint, nothing learned on the range);
  2. a few rounds of: let the range's normal traffic flow, label it Benign (exact ground truth: no attacker
     address at either end), teach - so the model knows this network's normal traffic;
  3. for each attack in --teach: run it once, label its traffic with its class (ground truth), teach;
  4. save the result as the snapshot "demo-start" (scripts/demo_reset.ps1 loads it before every show).

Every update goes through the normal safety gate; a rolled-back update is reported, never forced. Leave at
least one attack untaught: it is Act 4's "new attack". Needs the stack running and the range up.
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime

from demo_check import api   # same folder


def teach(server, what: str) -> dict:
    r = api(server, "/warroom/teach", {"minutes": 15})
    b, a = r.get("old_attacks_before") or {}, r.get("old_attacks_after") or {}
    h = r.get("site_holdout") or {}
    print(f"  teach ({what}): {'ACCEPTED v' + str(r['version']) if r.get('accepted') else 'ROLLED BACK'} in {r.get('seconds')} s, "
          f"{r.get('epochs_kept')}/{r.get('epochs_max')} epochs, old-attack macro-F1 {b.get('macro_f1', 0):.3f} -> "
          f"{a.get('macro_f1', 0):.3f}, range false alarms {h.get('fpr_before', 0):.1%} -> {h.get('fpr_after', 0):.1%}"
          + ("" if r.get("accepted") else f"\n    reason: {r.get('reason')}"), flush=True)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--teach", default="portscan,ddos,ssh_bruteforce", help="attacks to pre-teach (comma-separated)")
    ap.add_argument("--normal-rounds", type=int, default=4)
    ap.add_argument("--wait", type=int, default=60, help="seconds of normal traffic before each normal round")
    ap.add_argument("--snapshot", default="demo-start")
    ap.add_argument("--sample", type=int, default=400, help="attack flows labelled per run (a sample)")
    ap.add_argument("--skip-normal", action="store_true", help="keep the current model; only teach the attacks")
    a = ap.parse_args()
    s = a.server
    if not a.skip_normal:
        print(f"{datetime.now():%H:%M:%S} fresh range + trained model", flush=True)
        api(s, "/warroom/reset", {"snapshot": None, "restart_range": True})
        api(s, "/live/reset", {})
    for i in range(1, 0 if a.skip_normal else a.normal_rounds + 1):
        time.sleep(a.wait)
        n = api(s, "/warroom/mark_normal", {"minutes": a.wait / 60 + 1})["labelled"]
        print(f"normal round {i}: {n} flows labelled Benign", flush=True)
        teach(s, f"normal {i}")
    for attack in [x.strip() for x in a.teach.split(",") if x.strip()]:
        run = api(s, f"/range/attacks/{attack}/launch", {})
        print(f"{datetime.now():%H:%M:%S} {run['name']}: running", flush=True)
        while api(s, f"/range/runs/{run['id']}")["status"] != "finished":
            time.sleep(3)
        time.sleep(25)                                   # its last captures reach the IDS
        lab = api(s, "/warroom/label_run", {"run_id": run["id"], "max_flows": a.sample})
        nrm = api(s, "/warroom/mark_normal", {"minutes": 3})
        print(f"  {lab['labelled']} of {lab['of']} attack flows labelled {lab['label']} (a sample, as an analyst would), "
              f"{nrm['labelled']} normal flows labelled Benign", flush=True)
        teach(s, attack)
        time.sleep(15)
    out = api(s, "/warroom/snapshot/save", {"name": a.snapshot})
    m = api(s, "/warroom/meter")
    print(f"\nsaved snapshot '{a.snapshot}' (v{out['version']}); memory: macro-F1 {m['macro_f1']:.3f}, "
          + ", ".join(f"{c} {v:.0%}" for c, v in m["recall_per_category"].items()))


if __name__ == "__main__":
    main()
