"""War Room preflight: is everything ready for the Red-vs-Blue demo, and which attacks are really detected?

    python scripts/demo_check.py                 # preflight only (about 30 s)
    python scripts/demo_check.py --attacks all   # + run every scripted attack once and time its detection
    python scripts/demo_check.py --attacks portscan,ssh_bruteforce
    python scripts/demo_check.py --build         # build the range image (once, needs internet)

Needs the stack running (scripts/run_stack.ps1). Results are measured on this laptop, never assumed, and
are written to reports/demo_check_<time>.md so you can choose the attacks for Acts 2-3 (detected) and an
undetected one for Act 4.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GRACE = 60          # seconds after an attack ends that an alarm still counts (capture + flow meter + scoring)


def api(server, path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server.rstrip("/") + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as exc:          # noqa: BLE001 - a preflight reports, it does not crash
        ok, detail = False, str(exc)
    print(f"  [{'OK ' if ok else 'FAIL'}] {name}: {detail}", flush=True)
    return ok


def docker_ok():
    r = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True)
    return r.returncode == 0, f"Docker {r.stdout.strip()}" if r.returncode == 0 else "Docker Desktop is not running"


def image(name):
    r = subprocess.run(["docker", "image", "inspect", name], capture_output=True, text=True)
    return r.returncode == 0, "present" if r.returncode == 0 else "missing"


def preflight(server) -> bool:
    print("Preflight", flush=True)
    ok = check("Docker", docker_ok)
    ok &= check("range image gnnids-warroom", lambda: image("gnnids-warroom"))
    ok &= check("flow-meter image gnnids-cicflowmeter", lambda: image("gnnids-cicflowmeter"))

    def health():
        h = api(server, "/health")
        ml = h.get("ml", {})
        return ml.get("status") == "ok" and "gnn_ewc_replay" in ml.get("models_loaded", []), \
            f"API ok, ML on {ml.get('device')} ({ml.get('gpu')})"
    ok &= check("API + model service", health)

    def range_up():
        st = api(server, "/range/status")
        if not st["up"] or not st["streaming"]:
            st = api(server, "/range/up")
        return len(st["containers"]) == len(st["expected"]), f"{len(st['containers'])}/{len(st['expected'])} containers"
    ok &= check("range up", range_up)

    def capturing():
        for _ in range(30):
            st = api(server, "/range/status")
            if st["flows_per_s"] > 0:
                return True, (f"{st['flows_per_s']} flows/s, capture -> verdict {st['last_latency_s']} s, "
                              f"{st['infer_ms']} ms per graph")
            time.sleep(2)
        return False, "no traffic reached the IDS in 60 s (see /range/status errors)"
    ok &= check("sensors capturing and scoring", capturing)

    def model():
        snaps = api(server, "/warroom/snapshots")["snapshots"]
        m = api(server, "/warroom/meter")
        return True, (f"live v{m['version']}, old-attack macro-F1 {m['macro_f1']:.3f}; "
                      f"demo-start snapshot {'saved' if 'demo-start' in snaps else 'NOT saved yet (see runbook, setup)'}")
    ok &= check("model + memory meter", model)

    def alarms_now():
        inc = api(server, "/live/incidents?site=war-room&minutes=1&windows=100")
        n = len(inc["incidents"])
        return True, ("no incident on normal traffic in the last minute: peace" if n == 0 else
                      f"{n} incident(s) on normal traffic in the last minute (false alarms; teach the range first)")
    check("false alarms on normal traffic", alarms_now)
    return ok


def run_attack(server, attack_id) -> dict:
    run = api(server, f"/range/attacks/{attack_id}/launch", {})
    print(f"  launched {run['name']} ...", flush=True)
    while True:
        time.sleep(2)
        v = api(server, f"/range/runs/{run['id']}")
        if v["detected"]:
            break
        if v["ended_at"] and time.time() - datetime.fromisoformat(v["ended_at"]).timestamp() > GRACE:
            break
    top = sorted(v["predicted"].items(), key=lambda kv: -kv[1])
    res = {"attack": attack_id, "name": v["name"], "class": v["category"], "mitre": v["mitre"],
           "detected": v["detected"], "time_to_detect_s": v["time_to_detect_s"], "attack_flows": v["attack_flows"],
           "alarm_flows": v["alarm_flows"], "flagged_flows": v["flagged_flows"],
           "called_it": top[0][0] if top else None}
    print(f"    -> {'DETECTED in ' + str(v['time_to_detect_s']) + ' s' if v['detected'] else 'NOT detected'} "
          f"({v['alarm_flows']} alarms / {v['attack_flows']} attack flows; called it {res['called_it']})", flush=True)
    # let the attack's last traffic drain so the next measurement starts clean
    while api(server, f"/range/runs/{run['id']}")["status"] != "finished":
        time.sleep(2)
    time.sleep(20)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--attacks", default="", help="'all' or comma-separated attack ids")
    ap.add_argument("--build", action="store_true", help="build the range image (once, needs internet)")
    a = ap.parse_args()
    if a.build:
        r = subprocess.run(["docker", "build", "-t", "gnnids-warroom", "-f", str(ROOT / "demo/warroom/warroom.Dockerfile"),
                            str(ROOT / "demo/warroom")])
        sys.exit(r.returncode)
    ready = preflight(a.server)
    if not a.attacks:
        sys.exit(0 if ready else 1)
    menu = [x["id"] for x in api(a.server, "/range/attacks")["attacks"]]
    ids = menu if a.attacks == "all" else [x.strip() for x in a.attacks.split(",") if x.strip()]
    print("\nAttacks (each run once, real detection measured)", flush=True)
    results = [run_attack(a.server, i) for i in ids]
    model = api(a.server, "/live/model")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    lines = [f"# War Room demo check, {datetime.now():%Y-%m-%d %H:%M}", "",
             f"Live model v{model['version']}. Time to detect = attack launch -> first confident alarm on the attacker's "
             "traffic (capture, flow extraction and scoring included).", "",
             "| Attack | Class | MITRE | Detected | Time to detect | Alarms / attack flows | Model called it |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {r['class']} | {r['mitre']} | {'yes' if r['detected'] else '**no**'} | "
                     f"{str(r['time_to_detect_s']) + ' s' if r['detected'] else '-'} | {r['alarm_flows']} / {r['attack_flows']} | "
                     f"{r['called_it'] or '-'} |")
    out = ROOT / "reports" / f"demo_check_{ts}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out.with_suffix(".json")).write_text(json.dumps({"model_version": model["version"], "results": results}, indent=2))
    print("\n" + "\n".join(lines[4:]))
    print(f"\nwritten {out}")


if __name__ == "__main__":
    main()
