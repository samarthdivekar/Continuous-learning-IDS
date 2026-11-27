"""War Room learning acts against the tiny synthetic dataset (test fixture only): memory meter, demo-start
snapshot, naive shadow (never deployed), the sabotage update (gate verdict, never deployed), the rollback
trigger, ADWIN drift and the one-poll summary."""
import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.api.service import MLService
from src.db.session import reset_for_tests
from src.evaluation.continual import run_task_sequence
from src.preprocessing.pipeline import load_processed, prepare_dataset
from src.range import attacks as A
from src.range import controller as C
from src.utils.config import apply_overrides
from tests.conftest import synthetic_raw_csv


@pytest.fixture
def client(cfg, tmp_path, monkeypatch):
    raw = tmp_path / "raw.csv"
    synthetic_raw_csv(raw)
    cfg = apply_overrides(cfg, [f"paths.checkpoints={tmp_path / 'ckpt'}"])
    prepare_dataset(cfg, csv_files=[raw])
    data = load_processed(cfg)
    ckpt = tmp_path / "ckpt" / cfg["dataset"] / cfg["label_mode"]
    run_task_sequence(cfg, data, ["xgboost_static", "gnn_ewc_replay", "gnn_naive", "ffnn_ewc_replay"], tmp_path / "res", checkpoint_dir=ckpt)
    url = f"sqlite:///{(tmp_path / 'wr.db').as_posix()}"
    Session = reset_for_tests(url)
    svc = MLService(cfg, session_factory=Session)
    svc.load_models()
    monkeypatch.setattr(C, "_controller", C.RangeController(state_dir=tmp_path / "wr"))
    monkeypatch.setattr(C.Docker, "run", staticmethod(lambda args, timeout=120: (0, "", "")))
    with TestClient(create_app(database_url=url, service=svc)) as c:
        c.svc = svc
        yield c


def _flows(client, n, src, dst="10.89.0.1", scale=1.0):
    return [{"src_ip": src, "dst_ip": f"{dst[:-1]}{i % 5 + 1}", "src_port": 40000 + i, "dst_port": 80 + i % 3,
             "protocol": 6, "features": {c: float(i % 7 + 1) * scale for c in client.svc.scaler.columns}}
            for i in range(n)]


def _send(client, flows):
    return client.post("/sensor/flows", json={"site": A.SITE, "flows": flows, "detail": True}).json()


def _labelled_range(client):
    """Normal range traffic marked Benign (ground truth) + one attacker's flows labelled with a class."""
    _send(client, _flows(client, 60, "10.89.0.21"))
    atk = _send(client, _flows(client, 40, A.ATTACKER, scale=50.0))
    assert client.post("/warroom/mark_normal", json={"minutes": 5}).json()["labelled"] >= 60
    cls = [c for c in client.get("/live/model").json()["classes"] if c != "Benign"][0]
    r = client.post("/live/label", json={"label": cls, "flow_ids": atk["flow_ids"], "only_unlabelled": False})
    assert r.json()["labelled"] == 40
    return cls


def test_meter_reports_every_old_attack_class(client):
    m = client.get("/warroom/meter").json()
    assert m["available"] and m["which"] == "live"
    classes = [c for c in client.get("/live/model").json()["classes"] if c != "Benign"]
    assert set(m["recall_per_category"]) <= set(classes) and m["recall_per_category"]
    assert 0 <= m["macro_f1"] <= 1
    assert client.get("/warroom/meter", params={"which": "shadow"}).json()["available"] is False
    assert client.get("/warroom/meter", params={"which": "hack"}).status_code == 422


def test_mark_normal_never_labels_attacker_traffic(client):
    _send(client, _flows(client, 20, A.ATTACKER))
    _send(client, _flows(client, 20, "10.89.0.22"))
    assert client.post("/warroom/mark_normal", json={"minutes": 5}).json()["labelled"] == 20


def test_snapshot_round_trip_and_name_check(client):
    assert client.post("/warroom/snapshot/save", json={"name": "../evil"}).status_code == 422
    assert client.post("/warroom/snapshot/load", json={"name": "missing"}).status_code == 404
    v0 = client.get("/live/model").json()["version"]
    assert client.post("/warroom/snapshot/save", json={"name": "demo-start"}).json()["saved"] == "demo-start"
    assert "demo-start" in client.get("/warroom/snapshots").json()["snapshots"]
    assert client.post("/warroom/snapshot/load", json={"name": "demo-start"}).json()["version"] > v0


def test_naive_shadow_is_measured_but_never_deployed(client):
    _labelled_range(client)
    v0 = client.get("/live/model").json()["version"]
    r = client.post("/warroom/naive", json={"minutes": 5, "epochs": 1}).json()
    assert r["which"] == "shadow" and r["available"] and r["info"]["deployed"] is False
    assert "no replay" in r["info"]["settings"] and r["recall_per_category"]
    assert client.get("/live/model").json()["version"] == v0           # live model untouched
    assert client.get("/warroom/meter", params={"which": "shadow"}).json()["available"]
    assert client.post("/warroom/naive/reset").json() == {"shadow": None}


def test_bad_update_gets_the_gate_verdict_and_is_never_deployed(client):
    _labelled_range(client)
    v0 = client.get("/live/model").json()["version"]
    r = client.post("/warroom/bad_update", json={"minutes": 5, "epochs": 1}).json()
    assert r["kind"] == "bad_update" and r["accepted"] is False
    assert r["gate_rejected"] == r["reason"].startswith("rolled back")
    assert client.get("/live/model").json()["version"] == v0
    last = client.get("/warroom/summary").json()["model"]["last_update"]
    assert last["status"] == "ROLLED BACK" and last["kind"] == "bad_update"


def test_teach_rollback_trigger(client):
    """A gate that tolerates no change at all must roll the real update back and keep the old model."""
    _labelled_range(client)
    client.svc.live.max_drop, client.svc.live.max_recall_drop, client.svc.live.max_fpr_rise = -1.0, -1.0, -1.0
    v0 = client.get("/live/model").json()["version"]
    r = client.post("/warroom/teach", json={"minutes": 5, "epochs": 1}).json()
    assert r["accepted"] is False and r["reason"].startswith("rolled back")
    assert client.get("/live/model").json()["version"] == v0
    assert client.get("/warroom/progress").json()["busy"] is False


def test_drift_and_summary(client):
    _labelled_range(client)
    d = client.get("/warroom/drift").json()
    assert d["available"] is True and d["labelled"] >= 100 and 0 <= d["error_rate"] <= 1
    s = client.get("/warroom/summary").json()
    assert {"range", "runs", "progress", "model"} <= set(s) and s["range"]["site"] == A.SITE
