"""War Room range: the subnet safety guard, the attack menu, the time-to-detect stopwatch, and
approve -> real rule -> undo. Docker is replaced by a recorder: no container is started and no rule is
applied by these tests."""
import re

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.db.models import ResponseAction
from src.db.session import reset_for_tests
from src.range import attacks as A
from src.range import controller as C
from src.range.guard import RANGE_SUBNET, RangeGuardError, check_container, check_target

IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


# ------------------------------------------------------------------ guard
@pytest.mark.parametrize("ok", ["10.89.0.10", "10.89.0.100", "10.89.0.254"])
def test_guard_accepts_range_hosts(ok):
    assert check_target(ok) == ok


@pytest.mark.parametrize("bad", ["8.8.8.8", "192.168.1.5", "127.0.0.1", "10.88.0.11", "10.89.1.10",
                                 "10.89.0.0", "10.89.0.255", "10.89.0.0/24", "evil.example", "",
                                 "10.89.0.10; rm -rf /", "::1"])
def test_guard_refuses_everything_outside_the_range(bad):
    with pytest.raises(RangeGuardError):
        check_target(bad)


@pytest.mark.parametrize("bad", ["gnnids-h11", "wr-h10; reboot", "attacker", "wr-../x"])
def test_guard_refuses_non_range_containers(bad):
    with pytest.raises(RangeGuardError):
        check_container(bad)


def test_every_attack_only_touches_the_range():
    for attack_id in A.CATALOG:
        cmds = A.build(attack_id)
        assert cmds
        for container, cmd in cmds:
            assert container.startswith("wr-")
            for ip in IP_RE.findall(cmd):
                assert ip in [str(h) for h in RANGE_SUBNET.hosts()], (attack_id, ip)
    with pytest.raises(KeyError):
        A.build("rm -rf")



def test_new_recon_acts_are_scans_only():
    """The real-world recon acts reuse nmap in scan/discovery modes only: no flood, brute-force or exploit tool."""
    for attack_id in ("udp_scan", "host_sweep", "version_scan"):
        a = A.CATALOG[attack_id]
        assert a.category == "PortScan" and a.sources == (A.ATTACKER,)
        for _, cmd in A.build(attack_id):
            assert cmd.startswith("nmap ")
            assert not any(t in cmd for t in ("hping3", "hydra", "httpflood", "slowloris", "webattack", "--script"))

def test_rules_are_rebuilt_from_a_checked_address():
    specs = C.rule_specs("block_source", "10.89.0.100")
    assert {c for c, _, _ in specs} == {A.cname(s) for s in A.SERVERS}
    assert all(add == "iptables -I INPUT -s 10.89.0.100 -j DROP" for _, add, _ in specs)
    assert C.rule_specs("rate_limit_to_victim", A.WEB)[0][0] == "wr-h10"
    for action, target in [("block_source", "8.8.8.8"), ("block_source", "10.89.0.10 -j ACCEPT"),
                           ("rate_limit_to_victim", A.ATTACKER), ("reboot", "10.89.0.100")]:
        with pytest.raises(RangeGuardError):
            C.rule_specs(action, target)


# ------------------------------------------------------------------ fake docker + app
class FakeDocker:
    def __init__(self, running):
        self.running, self.calls = list(running), []

    def run(self, args, timeout=120):
        self.calls.append(args)
        if args[:1] == ["ps"]:
            return 0, "\n".join(self.running), ""
        if args[:2] == ["image", "inspect"]:
            return 0, "[]", ""
        return 0, "", ""

    def stream(self, args):
        self.calls.append(args)
        yield "Starting Nmap"
        yield "Nmap done"


class _Svc:
    demo = None

    def stop_demo(self):
        pass


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'range.db').as_posix()}"
    Session = reset_for_tests(url)
    fake = FakeDocker([A.cname(ip) for ip in [*A.SERVERS, *A.WORKSTATIONS, A.ATTACKER, *A.BOTS]])
    monkeypatch.setattr(C.Docker, "run", staticmethod(fake.run))
    monkeypatch.setattr(C.Docker, "stream", staticmethod(fake.stream))
    monkeypatch.setattr(C, "_controller", C.RangeController(state_dir=tmp_path / "wr"))
    with TestClient(create_app(database_url=url, service=_Svc())) as c:
        c.Session, c.fake = Session, fake
        yield c


def _action(Session, status="proposed", site=A.SITE, target=A.ATTACKER, action="block_source"):
    with Session() as s:
        r = ResponseAction(window_id=-1, incident_id=1, model_name="gnn_ewc_replay-live", category="PortScan",
                           action=action, target=target, rationale="test", rule_linux=f"iptables -I INPUT -s {target} -j DROP",
                           rule_windows=None, status=status, site=site)
        s.add(r)
        s.commit()
        return r.id


def _iptables_calls(fake):
    return [a for a in fake.calls if a[:1] == ["exec"] and "iptables" in a[-1]]


# ------------------------------------------------------------------ approve -> block -> undo
def test_nothing_is_applied_without_human_approval(app_client):
    aid = _action(app_client.Session)
    r = app_client.post("/range/enforce", json={"action_id": aid})
    assert r.status_code == 409 and "approve" in r.json()["detail"]
    assert not _iptables_calls(app_client.fake)


def test_approve_then_enforce_applies_and_undo_removes(app_client):
    aid = _action(app_client.Session)
    d = app_client.post(f"/actions/{aid}/decision", json={"decision": "approve", "analyst": "blue"}).json()
    assert d["status"] == "approved" and d["dry_run"] is True          # the decision itself still executes nothing
    assert not _iptables_calls(app_client.fake)
    blk = app_client.post("/range/enforce", json={"action_id": aid, "analyst": "blue"}).json()
    assert blk["status"] == "BLOCKED" and blk["target"] == A.ATTACKER
    calls = _iptables_calls(app_client.fake)
    assert len(calls) == len(A.SERVERS)
    assert all(c[1].startswith("wr-h") and c[-1] == f"iptables -I INPUT -s {A.ATTACKER} -j DROP" for c in calls)
    assert app_client.get("/range/blocks").json()["blocks"][0]["id"] == blk["id"]
    u = app_client.post(f"/range/blocks/{blk['id']}/undo", json={"analyst": "blue"}).json()
    assert u["status"] == "UNDONE"
    undo = [c for c in _iptables_calls(app_client.fake) if "-D INPUT" in c[-1]]
    assert len(undo) == len(A.SERVERS)


def test_enforce_refuses_other_sites_and_outside_targets(app_client):
    other = _action(app_client.Session, status="approved", site="home-lan")
    assert app_client.post("/range/enforce", json={"action_id": other}).status_code == 403
    outside = _action(app_client.Session, status="approved", target="8.8.8.8")
    r = app_client.post("/range/enforce", json={"action_id": outside})
    assert r.status_code == 403 and "outside the range" in r.json()["detail"]
    assert not _iptables_calls(app_client.fake)
    assert app_client.post("/range/enforce", json={"action_id": 9999}).status_code == 404


# ------------------------------------------------------------------ attacks and the stopwatch
def test_attack_menu_and_launch(app_client):
    menu = app_client.get("/range/attacks").json()["attacks"]
    assert {a["id"] for a in menu} == set(A.CATALOG)
    assert {a["mitre"] for a in menu} >= {"T1046", "T1110", "T1498", "T1499", "T1190"}
    assert app_client.post("/range/attacks/nope/launch").status_code == 404
    run = app_client.post("/range/attacks/portscan/launch").json()
    assert run["status"] in ("running", "finished") and run["sources"] == [A.ATTACKER]
    ev = app_client.get("/live/events", params={"site": A.SITE}).json()["events"]
    assert ev and ev[-1]["kind"] == "attack" and "Port scan" in ev[-1]["label"]
    import time
    for _ in range(50):
        v = app_client.get(f"/range/runs/{run['id']}").json()
        if v["status"] == "finished":
            break
        time.sleep(0.05)
    assert any("nmap -sS -T4" in line for line in v["log"]) and "Nmap done" in v["log"]


def test_launch_refused_when_range_is_down(app_client):
    app_client.fake.running = []
    assert app_client.post("/range/attacks/portscan/launch").status_code == 409


def test_stopwatch_stops_on_first_confident_alarm_from_the_attacker(app_client, monkeypatch):
    ctl = C.get()
    run = app_client.post("/range/attacks/ssh_bruteforce/launch").json()
    replies = iter([
        {"labels": ["BruteForce", "Benign"], "unsure_flags": [True, False]},     # unsure: no alarm yet
        {"labels": ["Benign", "PortScan"], "unsure_flags": [False, False]},      # attack from someone else
        {"labels": ["BruteForce"], "unsure_flags": [False]},                    # the alarm
    ])

    def fake_process(site, flows, source, detail=False):
        r = next(replies)
        return {"n_flows": len(flows), "flagged": 0, "infer_ms": 4.2, **r}

    monkeypatch.setattr("src.live.routes.process_flows", fake_process)
    f = lambda s, d: {"src_ip": s, "dst_ip": d, "features": {}}               # noqa: E731
    ctl.ingest([f(A.ATTACKER, A.SSH), f(A.WORKSTATIONS[0], A.SSH)])
    assert app_client.get(f"/range/runs/{run['id']}").json()["detected"] is False
    ctl.ingest([f(A.WORKSTATIONS[0], A.WEB), f(A.WORKSTATIONS[1], A.WEB)])
    assert app_client.get(f"/range/runs/{run['id']}").json()["detected"] is False
    ctl.ingest([f(A.SSH, A.ATTACKER)])
    v = app_client.get(f"/range/runs/{run['id']}").json()
    assert v["detected"] is True and v["time_to_detect_s"] is not None and v["predicted"]["BruteForce"] == 2
    assert v["attack_flows"] == 2 and v["alarm_flows"] == 1
    assert app_client.get("/range/status").json()["infer_ms"] == 4.2
