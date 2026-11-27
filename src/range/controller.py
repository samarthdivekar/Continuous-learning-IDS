"""The War Room range controller: keeps the isolated range up, streams its traffic into the live IDS,
runs the scripted attacks on request, measures time-to-detect, and applies analyst-approved blocks.

One controller per API process (`get()`). It drives Docker through the `docker` CLI; tests replace
`Docker.run` / `Docker.stream` with fakes. Nothing is ever run outside containers named wr-* and no address
outside the range subnet is ever used (guard.py).

Time-to-detect is measured, never assumed: the clock starts when an attack is launched (a timeline event
is stored at that moment) and stops at the first confident alarm the live scorer returns on a flow whose
source or destination is one of that attack's attacker addresses. It therefore includes capture, flow
extraction and scoring, exactly what the analyst would experience. An attack that is never flagged
stays "not detected".
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from src.range import attacks as A
from src.range.guard import RANGE_SUBNET, RangeGuardError, check_container, check_target

ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = ROOT / "cache" / "warroom"
CHUNK_SECONDS = 3
DETECT_GRACE_SECONDS = 60          # alarms this long after an attack ends still count for its stopwatch


def _now() -> float:
    return time.time()


def _iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat()


class Docker:
    """Thin wrapper over the docker CLI (replaced by a fake in tests)."""

    @staticmethod
    def run(args: list[str], timeout: float = 120) -> tuple[int, str, str]:
        r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        return r.returncode, r.stdout, r.stderr

    @staticmethod
    def stream(args: list[str]):
        """Yield the output lines of a long command as they appear."""
        p = subprocess.Popen(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             bufsize=1, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        try:
            for line in p.stdout:
                yield line.rstrip("\n")
        finally:
            p.wait()


def _exec(container: str, cmd: str, timeout: float = 60) -> tuple[int, str, str]:
    return Docker.run(["exec", check_container(container), "sh", "-c", cmd], timeout=timeout)


# ------------------------------------------------------------------ blocking rules
def rule_specs(action: str, target: str) -> list[tuple[str, str, str]]:
    """(container, add command, delete command) for one approved action, inside the range only.
    The rule is REBUILT here from a guard-checked address; the stored rule text is never executed."""
    ip = check_target(target)
    if action == "block_source":
        return [(A.cname(s), f"iptables -I INPUT -s {ip} -j DROP", f"iptables -D INPUT -s {ip} -j DROP")
                for s in A.SERVERS if s != ip]
    if action == "isolate_host":
        # the range has no router, so "isolate" = every server drops traffic from and to the host
        return [(A.cname(s), f"iptables -I INPUT -s {ip} -j DROP && iptables -I OUTPUT -d {ip} -j DROP",
                 f"iptables -D INPUT -s {ip} -j DROP; iptables -D OUTPUT -d {ip} -j DROP")
                for s in A.SERVERS if s != ip]
    if action == "rate_limit_to_victim":
        if ip not in A.SERVERS:
            raise RangeGuardError(f"refused: {ip} is not a range server, nothing to rate-limit")
        name = "wr_" + ip.replace(".", "_")
        spec = f"-m hashlimit --hashlimit-above 200/sec --hashlimit-mode srcip --hashlimit-name {name} -j DROP"
        return [(A.cname(ip), f"iptables -I INPUT {spec}", f"iptables -D INPUT {spec}")]
    raise RangeGuardError(f"refused: action {action!r} cannot be applied in the range")


class RangeController:
    def __init__(self, state_dir: Path = STATE_DIR):
        self.state_dir = Path(state_dir)
        self.lock = threading.RLock()
        self.runs: dict[str, dict] = {}
        self.blocks: dict[str, dict] = {}
        self.streamer: threading.Thread | None = None
        self._stop = threading.Event()
        self.started_at: float | None = None
        self.stats = {"chunks": 0, "flows": 0, "flagged": 0, "last_latency_s": None, "infer_ms": None,
                      "errors": deque(maxlen=20)}
        self._rate: deque = deque(maxlen=400)     # (time, n_flows) per shipped chunk
        # an alarm = a confident attack verdict (the model did not abstain) at or above this confidence;
        # 0 = every confident verdict (the console's default). Shown on the War Room, settable there.
        self.alarm_min_confidence = float(os.environ.get("GNNIDS_WARROOM_MIN_CONF", "0"))

    # ------------------------------------------------------------------ lifecycle
    @property
    def cap_dir(self) -> Path:
        return self.state_dir / "cap"

    def _log(self, kind: str, **data) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / "log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": _iso(_now()), "kind": kind, **data}) + "\n")

    def image_ready(self) -> bool:
        return Docker.run(["image", "inspect", A.IMAGE], timeout=30)[0] == 0

    def containers(self) -> list[str]:
        rc, out, _ = Docker.run(["ps", "--filter", f"network={A.NET}", "--format", "{{.Names}}"], timeout=30)
        return sorted(n for n in out.split() if n.startswith("wr-")) if rc == 0 else []

    def all_names(self) -> list[str]:
        return [A.cname(ip) for ip in [*A.SERVERS, *A.WORKSTATIONS, A.COMPROMISED, A.ATTACKER, *A.BOTS]]

    def up(self) -> dict:
        if not self.image_ready():
            raise RuntimeError(f"the range image {A.IMAGE!r} is missing: build it once while online with "
                               "python scripts/demo_check.py --build")
        self.down(stop_streamer=True)
        # --internal: no gateway, so nothing on this network can reach the host, the LAN or the internet
        rc, _, err = Docker.run(["network", "create", "--internal", "--subnet", str(RANGE_SUBNET), A.NET])
        if rc != 0:
            raise RuntimeError(f"could not create the isolated network: {err[-300:]}")
        for ip in A.SERVERS:
            d = self.cap_dir / A.cname(ip)
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob("c_*.pcap"):
                old.unlink(missing_ok=True)
            self._start(ip, A.server_script(ip, CHUNK_SECONDS), volume=f"{d}:/cap", admin=True)
        for ip in A.WORKSTATIONS:
            self._start(ip, A.workstation_script())
        for ip in [A.ATTACKER, *A.BOTS, A.COMPROMISED]:
            self._start(ip, "while true; do sleep 3600; done")
        with self.lock:
            self.blocks.clear()           # fresh containers carry no rules
        self.started_at = _now()
        self._stop.clear()
        self.streamer = threading.Thread(target=self._stream_loop, daemon=True, name="warroom-streamer")
        self.streamer.start()
        self._log("up", containers=self.containers())
        return self.status()

    def _start(self, ip: str, script: str, volume: str | None = None, admin: bool = False) -> None:
        name = A.cname(check_target(ip))
        args = ["run", "-d", "--rm", "--name", name, "--hostname", name, "--network", A.NET, "--ip", ip]
        if admin:                      # servers need it for the analyst-approved iptables rules
            args += ["--cap-add", "NET_ADMIN"]
        if volume:
            args += ["-v", volume]
        rc, _, err = Docker.run([*args, A.IMAGE, "sh", "-c", script])
        if rc != 0:
            raise RuntimeError(f"could not start {name}: {err[-300:]}")

    def down(self, stop_streamer: bool = True) -> dict:
        if stop_streamer:
            self._stop.set()
            if self.streamer is not None:
                self.streamer.join(timeout=15)
            self.streamer = None
        for n in self.all_names():
            Docker.run(["rm", "-f", n], timeout=60)
        Docker.run(["network", "rm", A.NET], timeout=60)
        with self.lock:
            self.blocks.clear()
        self.started_at = None
        return {"down": True}

    # ------------------------------------------------------------------ streaming
    def _finished_chunks(self) -> list[Path]:
        out = []
        if not self.cap_dir.exists():
            return out
        for d in self.cap_dir.iterdir():
            if d.is_dir():
                files = sorted(d.glob("c_*.pcap"), key=lambda p: int(p.stem.split("_")[1]))
                out += files[:-1]                      # the newest is still being written
        return out

    def _stream_loop(self):
        while not self._stop.is_set():
            try:
                self.ship_once()
            except Exception as exc:                   # noqa: BLE001 - keep the range streaming
                self.stats["errors"].append(f"{_iso(_now())} {exc}")
            self._stop.wait(1.0)

    def ship_once(self) -> dict | None:
        from src.live.flowmeter import FlowMeterError, is_ip_flow, pcaps_to_flows
        files = self._finished_chunks()
        if not files:
            return None
        newest_end = max(int(f.stem.split("_")[1]) for f in files) + CHUNK_SECONDS
        try:
            flows = [f for f in pcaps_to_flows(files) if is_ip_flow(f)]
        except FlowMeterError as exc:
            self.stats["errors"].append(str(exc))
            return None
        finally:
            for f in files:
                f.unlink(missing_ok=True)
        return self.ingest(flows, newest_end)

    def ingest(self, flows: list[dict], captured_until: float | None = None) -> dict | None:
        """Score one batch of range flows through the normal live path and update every running stopwatch."""
        from src.live.routes import process_flows
        if not flows:
            return None
        res = process_flows(A.SITE, flows, "pcap", detail=True)
        now = _now()
        self.stats["chunks"] += 1
        self.stats["flows"] += res["n_flows"]
        self.stats["flagged"] += res["flagged"]
        self.stats["infer_ms"] = res.get("infer_ms")
        if captured_until:
            self.stats["last_latency_s"] = round(max(0.0, now - captured_until), 1)
        self._rate.append((now, res["n_flows"]))
        labels, unsure = res.get("labels", []), res.get("unsure_flags") or [False] * len(flows)
        confs = res.get("confidence") or [1.0] * len(flows)
        thr = self.alarm_min_confidence
        with self.lock:
            for run in self.runs.values():
                if run["launched_at"] > now or (run["ended_at"] and now > run["ended_at"] + DETECT_GRACE_SECONDS):
                    continue
                srcs = set(run["sources"])
                for f, lab, u, cf in zip(flows, labels, unsure, confs):
                    if f["src_ip"] in srcs or f["dst_ip"] in srcs:
                        run["attack_flows"] += 1
                        if lab != "Benign":
                            run["flagged_flows"] += 1
                            run["predicted"][lab] = run["predicted"].get(lab, 0) + 1
                            if not u:
                                run["confidences"].append(round(float(cf), 3))
                            if not u and cf >= thr:
                                run["alarm_flows"] += 1
                                if run["first_alarm_at"] is None:
                                    run["first_alarm_at"] = now
                                    run["time_to_detect_s"] = round(now - run["launched_at"], 1)
                                    self._log("detected", run=run["id"], attack=run["attack"],
                                              seconds=run["time_to_detect_s"], label=lab)
        return res

    def rate(self, seconds: float = 15.0) -> float:
        now = _now()
        n = sum(k for t, k in self._rate if now - t <= seconds)
        return round(n / seconds, 1)

    # ------------------------------------------------------------------ attacks
    def launch(self, attack_id: str) -> dict:
        from src.live.routes import add_event
        cmds = A.build(attack_id)                     # guard-checked; KeyError / RangeGuardError -> refused
        a = A.CATALOG[attack_id]
        running = [c for c in self.containers() if c in {c for c, _ in cmds}]
        if len(running) < len(cmds):
            raise RuntimeError("the range is not up (start it first)")
        rid = uuid.uuid4().hex[:8]
        ev = add_event(A.SITE, f"Attack launched: {a.name}", "attack")
        run = {"id": rid, "attack": a.id, "name": a.name, "category": a.category, "mitre": a.mitre,
               "mitre_name": a.mitre_name, "sources": list(a.sources), "targets": list(a.targets),
               "launched_at": _now(), "event_id": ev["id"], "ended_at": None, "status": "running",
               "log": [], "first_alarm_at": None, "time_to_detect_s": None, "attack_flows": 0,
               "flagged_flows": 0, "alarm_flows": 0, "predicted": {}, "commands": [c for c in cmds],
               "confidences": [], "alarm_min_confidence": self.alarm_min_confidence}
        with self.lock:
            self.runs[rid] = run
        self._log("launch", run=rid, attack=a.id)
        threading.Thread(target=self._run_attack, args=(run, cmds), daemon=True, name=f"attack-{rid}").start()
        return self.run_view(rid)

    def _run_attack(self, run: dict, cmds: list[tuple[str, str]]):
        def one(container, cmd):
            self._say(run, f"[{container}]$ {cmd}")
            for line in Docker.stream(["exec", check_container(container), "sh", "-c", cmd]):
                self._say(run, line)

        threads = [threading.Thread(target=one, args=c, daemon=True) for c in cmds]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with self.lock:
            run["ended_at"] = _now()
            run["status"] = "finished"
        self._say(run, f"--- attack finished after {run['ended_at'] - run['launched_at']:.0f} s ---")

    def _say(self, run: dict, line: str):
        with self.lock:
            run["log"].append(line[:400])
            if len(run["log"]) > 2000:
                del run["log"][:500]

    def run_view(self, rid: str, since: int = 0) -> dict:
        with self.lock:
            r = self.runs.get(rid)
            if r is None:
                raise KeyError(rid)
            now = _now()
            elapsed = (r["first_alarm_at"] or now) - r["launched_at"]
            cs = sorted(r["confidences"])
            conf = None if not cs else {"n": len(cs), "median": cs[len(cs) // 2], "p10": cs[len(cs) // 10],
                                        "max": cs[-1], "share_ge_0_8": round(sum(c >= 0.8 for c in cs) / len(cs), 3)}
            return {**{k: v for k, v in r.items() if k not in ("log", "commands", "confidences")},
                    "alarm_confidence": conf,
                    "launched_at": _iso(r["launched_at"]), "ended_at": _iso(r["ended_at"]),
                    "first_alarm_at": _iso(r["first_alarm_at"]), "elapsed_s": round(elapsed, 1),
                    "detected": r["first_alarm_at"] is not None,
                    "log_total": len(r["log"]), "log": r["log"][since:], "log_from": since}

    def runs_view(self) -> list[dict]:
        with self.lock:
            ids = sorted(self.runs, key=lambda k: self.runs[k]["launched_at"], reverse=True)
        return [{k: v for k, v in self.run_view(i).items() if k != "log"} for i in ids]

    # ------------------------------------------------------------------ blocks
    def enforce(self, action_id: int, action: str, target: str, by: str = "analyst") -> dict:
        specs = rule_specs(action, target)
        live = set(self.containers())
        applied, errors = [], []
        for container, add, _ in specs:
            if container not in live:
                errors.append(f"{container} is not running")
                continue
            rc, _, err = _exec(container, add)
            (applied if rc == 0 else errors).append(container if rc == 0 else f"{container}: {err.strip()[-200:]}")
        if not applied:
            raise RuntimeError("no rule could be applied: " + "; ".join(errors))
        bid = uuid.uuid4().hex[:8]
        blk = {"id": bid, "action_id": action_id, "action": action, "target": check_target(target),
               "applied_at": _iso(_now()), "by": by, "containers": applied, "errors": errors, "status": "BLOCKED",
               "rules": [a for c, a, _ in specs if c in applied]}
        with self.lock:
            self.blocks[bid] = blk
        self._log("block", **blk)
        return blk

    def unblock(self, block_id: str, by: str = "analyst") -> dict:
        with self.lock:
            blk = self.blocks.get(block_id)
        if blk is None:
            raise KeyError(block_id)
        undo = {c: d for c, _, d in rule_specs(blk["action"], blk["target"])}
        for container in blk["containers"]:
            _exec(container, undo[container])
        with self.lock:
            blk.update(status="UNDONE", undone_at=_iso(_now()), undone_by=by)
        self._log("unblock", id=block_id, target=blk["target"])
        return blk

    # ------------------------------------------------------------------ view
    def status(self) -> dict:
        names = self.containers()
        return {"site": A.SITE, "network": A.NET, "subnet": str(RANGE_SUBNET), "image_ready": self.image_ready(),
                "up": len(names) > 0, "containers": names, "expected": self.all_names(),
                "streaming": bool(self.streamer and self.streamer.is_alive()),
                "started_at": _iso(self.started_at), "flows_per_s": self.rate(),
                "chunks": self.stats["chunks"], "flows_scored": self.stats["flows"],
                "flagged": self.stats["flagged"], "last_latency_s": self.stats["last_latency_s"],
                "infer_ms": self.stats["infer_ms"], "errors": list(self.stats["errors"])[-5:],
                "alarm_min_confidence": self.alarm_min_confidence,
                "blocks": list(self.blocks.values())}

    def clear_runs(self):
        with self.lock:
            self.runs.clear()


_controller: RangeController | None = None


def get() -> RangeController:
    global _controller
    if _controller is None:
        _controller = RangeController()
    return _controller
