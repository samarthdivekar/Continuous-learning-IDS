"""War Room endpoints of the public API (mounted by src/api/app.py). Built on the live path, adding only
what the Red-vs-Blue demo needs:

    GET  /warroom/summary          one poll for the War Room: range, model, drift, runs, blocks, progress
    GET  /warroom/meter            per-attack-class memory of the live model and of the naive shadow
    POST /warroom/mark_normal      label the range's normal traffic Benign (ground truth: not an attacker)
    POST /warroom/label_run        label one attack run's traffic with its class (ground truth: attacker ends)
    POST /warroom/teach            the real update: replay + EWC, gated (= POST /live/adapt for the range)
    POST /warroom/naive            the comparison: same labels, naive retraining, on a shadow never deployed
    POST /warroom/bad_update       sabotage: a naive, new-attack-only candidate offered to the safety gate
    GET  /warroom/drift            ADWIN over the stream of analyst labels vs what the model said
    POST /warroom/snapshot/{save|load}, GET /warroom/snapshots   the demo's starting model
    GET  /warroom/progress         what an update is doing right now

Ground truth on the range is exact by construction (as in demo/cyber_range.py): a flow is attack traffic
if and only if one of its two ends is an attacker address of a run that was active at the time.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update

from src.db.models import LiveFlow, LiveWindow
from src.range import attacks as A

router = APIRouter(prefix="/warroom", tags=["war room"])

ATTACKER_ADDRS = [A.ATTACKER, *A.BOTS, A.COMPROMISED]


def _app():
    from src.api import app as appmod
    return appmod


def _lab_call(method: str, path: str, body: dict | None = None, params: dict | None = None):
    """The ML service's War Room endpoints, or the in-process engine (tests / single process)."""
    a = _app()
    if a.state.ml_url:
        return a._remote(method, path, json=body, params=params, timeout=900)
    from src.live.engine import label_id
    from src.live.warroom import lab_of
    live = a.state.service.live
    lab = lab_of(live)
    win = lambda b: [(w["flows"], [label_id(live.names, x) for x in w["labels"]]) for w in b["windows"]]  # noqa: E731
    try:
        if path == "/live/meter":
            return lab.meter((params or {}).get("which", "live"))
        if path == "/live/shadow":
            return lab.train_shadow(win(body), epochs=body.get("epochs") or 3)
        if path == "/live/shadow/reset":
            return lab.reset_shadow()
        if path == "/live/bad_update":
            return lab.bad_update(win(body), epochs=body.get("epochs") or 3)
        if path == "/live/progress":
            return live.progress
        if path == "/live/snapshot/save":
            return live.save_snapshot(body["name"])
        if path == "/live/snapshot/load":
            return live.load_snapshot(body["name"])
        if path == "/live/snapshots":
            return {"snapshots": live.snapshots()}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    raise HTTPException(404, path)


def _windows(minutes: float, attack_only: bool = False) -> list[dict]:
    """The range's labelled flows of the last `minutes` as training windows (same grouping as /live/adapt).
    attack_only: only attack labels are kept (the sabotage candidate learns the new attack and nothing else)."""
    from src.live.routes import _training_groups
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    with _app().state.Session() as s:
        wids = select(LiveWindow.id).where(LiveWindow.site == A.SITE, LiveWindow.received_at >= since)
        rows = s.scalars(select(LiveFlow).where(LiveFlow.window_id.in_(wids))
                         .order_by(LiveFlow.id)).all()
    rows = [r for r in rows if r.window_id in {x.window_id for x in rows if x.analyst_label is not None}]
    out = []
    for part in _training_groups(rows):
        labels = [r.analyst_label if not (attack_only and r.analyst_label == "Benign") else None for r in part]
        if any(lab is not None for lab in labels):
            out.append({"flows": [{"src_ip": r.src_ip, "dst_ip": r.dst_ip, "features": r.features} for r in part],
                        "labels": labels})
    if not out:
        raise HTTPException(409, "no labelled range traffic in that period; label an attack run first")
    return out


# ------------------------------------------------------------------ labelling with range ground truth
class MarkNormalIn(BaseModel):
    minutes: float = Field(default=5, gt=0, le=240)


@router.post("/mark_normal")
def mark_normal(body: MarkNormalIn):
    """Label every range flow of the last N minutes that has no attacker address at either end Benign.
    On the range this is ground truth, so flagged flows (false alarms) are included on purpose."""
    since = datetime.now(timezone.utc) - timedelta(minutes=body.minutes)
    with _app().state.Session() as s:
        wids = select(LiveWindow.id).where(LiveWindow.site == A.SITE, LiveWindow.received_at >= since)
        n = s.execute(update(LiveFlow).where(LiveFlow.window_id.in_(wids), LiveFlow.analyst_label.is_(None),
                                             LiveFlow.src_ip.not_in(ATTACKER_ADDRS), LiveFlow.dst_ip.not_in(ATTACKER_ADDRS))
                      .values(analyst_label="Benign", labelled_by="war-room", labelled_at=datetime.now(timezone.utc))
                      ).rowcount
        s.commit()
    return {"labelled": int(n), "label": "Benign"}


class LabelRunIn(BaseModel):
    run_id: str
    label: str | None = Field(default=None, max_length=32)    # default: the attack's class
    # an analyst labels a sample, not every flow: a few hundred labels teach the attack without pushing the
    # model so far that it forgets an old class (5,000 scan labels at once cost Botnet 18 recall points)
    max_flows: int | None = Field(default=400, ge=1, le=200_000)


@router.post("/label_run")
def label_run(body: LabelRunIn):
    """Label all traffic of one attack run (flows with one of its attacker addresses at either end, from
    launch until 60 s after it ended) with the attack's class."""
    from src.range import controller
    try:
        run = controller.get().run_view(body.run_id)
    except KeyError:
        raise HTTPException(404, f"no attack run {body.run_id}")
    label = body.label or run["category"]
    start = datetime.fromisoformat(run["launched_at"])
    end = (datetime.fromisoformat(run["ended_at"]) if run["ended_at"] else datetime.now(timezone.utc)) + timedelta(seconds=60)
    srcs = run["sources"]
    import random
    from src.live.routes import _chunks
    with _app().state.Session() as s:
        wids = select(LiveWindow.id).where(LiveWindow.site == A.SITE, LiveWindow.received_at >= start,
                                           LiveWindow.received_at <= end)
        ids = s.scalars(select(LiveFlow.id).where(LiveFlow.window_id.in_(wids),
                                                  or_(LiveFlow.src_ip.in_(srcs), LiveFlow.dst_ip.in_(srcs)))).all()
        total = len(ids)
        if body.max_flows and total > body.max_flows:
            ids = sorted(random.Random(0).sample(list(ids), body.max_flows))   # an even sample over the whole run
        n = 0
        for part in _chunks(list(ids)):
            n += s.execute(update(LiveFlow).where(LiveFlow.id.in_(part))
                           .values(analyst_label=label, labelled_by="war-room", labelled_at=datetime.now(timezone.utc),
                                   used_for_learning=False)).rowcount
        s.commit()
    return {"labelled": int(n), "of": total, "label": label, "run_id": body.run_id}


# ------------------------------------------------------------------ learning acts
class LearnIn(BaseModel):
    minutes: float = Field(default=30, gt=0, le=240)
    epochs: int | None = Field(default=None, ge=1, le=20)
    lr_scale: float | None = Field(default=None, gt=0, le=1)


@router.post("/teach")
def teach(body: LearnIn):
    from src.live.routes import AdaptIn, live_adapt
    return live_adapt(AdaptIn(site=A.SITE, epochs=body.epochs, lr_scale=body.lr_scale))


@router.post("/naive")
def naive(body: LearnIn):
    return _lab_call("POST", "/live/shadow", {"windows": _windows(body.minutes), "epochs": body.epochs or 3})


@router.post("/naive/reset")
def naive_reset():
    return _lab_call("POST", "/live/shadow/reset")


@router.post("/bad_update")
def bad_update(body: LearnIn):
    return _lab_call("POST", "/live/bad_update",
                     {"windows": _windows(body.minutes, attack_only=True), "epochs": body.epochs or 3})


@router.get("/meter")
def meter(which: str = Query("live", pattern="^(live|shadow)$")):
    return _lab_call("GET", "/live/meter", params={"which": which})


@router.get("/progress")
def progress():
    return _lab_call("GET", "/live/progress")


class SnapIn(BaseModel):
    name: str = Field(default="demo-start", max_length=40)


@router.post("/snapshot/save")
def snapshot_save(body: SnapIn):
    return _lab_call("POST", "/live/snapshot/save", {"name": body.name})


@router.post("/snapshot/load")
def snapshot_load(body: SnapIn):
    return _lab_call("POST", "/live/snapshot/load", {"name": body.name})


@router.get("/snapshots")
def snapshots():
    return _lab_call("GET", "/live/snapshots")


# ------------------------------------------------------------------ ADWIN drift
@router.get("/drift")
def drift(minutes: float = Query(60, gt=0, le=1440), delta: float = Query(0.002, gt=0, lt=1)):
    """ADWIN (Bifet & Gavalda 2007) over the range's labelled flows in label order: 1 if the analyst's label
    differs from what the model said when it scored the flow, else 0 - the same signal the drift experiment
    watches (README section 4). A detection after the last accepted update means the model is out of date."""
    from src.drift.adwin_monitor import river_available
    ok, why = river_available()
    if not ok:
        return {"available": False, "reason": why}
    from river import drift as rdrift
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    with _app().state.Session() as s:
        rows = s.execute(select(LiveFlow.labelled_at, LiveFlow.analyst_label, LiveFlow.predicted)
                         .where(LiveFlow.site == A.SITE, LiveFlow.analyst_label.is_not(None),
                                LiveFlow.labelled_at >= since)
                         .order_by(LiveFlow.labelled_at, LiveFlow.id).limit(200_000)).all()
    adwin = rdrift.ADWIN(delta=delta)
    detections, errs = [], 0
    for i, (at, lab, pred) in enumerate(rows):
        e = int(lab != pred)
        errs += e
        before = adwin.estimation
        adwin.update(e)
        if adwin.drift_detected:
            detections.append({"index": i, "at": at.isoformat() if at else None,
                               "from": round(before, 3), "to": round(adwin.estimation, 3)})
    model = _app()._remote("GET", "/live/model") if _app().state.ml_url else _app().state.service.live.describe()
    accepted = [h for h in model.get("history", []) if h.get("accepted")]
    last_up = (accepted[-1].get("at") if accepted else None)
    rising = [d for d in detections if d["to"] > d["from"]]
    # drift is "active" when the error rate rose AFTER the last accepted update (an update handles it)
    active = [d for d in rising if not last_up or (d["at"] and d["at"] > last_up)]
    return {"available": True, "delta": delta, "labelled": len(rows),
            "error_rate": round(errs / len(rows), 3) if rows else None, "detections": detections[-10:],
            "drift": bool(active), "last_detection": rising[-1] if rising else None, "model_version": model["version"],
            "last_update": last_up}


@router.get("/summary")
def summary():
    """Everything the War Room shows except the graph and the meter, in one poll."""
    from src.range import controller
    ctl = controller.get()
    st = ctl.status()
    a = _app()
    model = a._remote("GET", "/live/model") if a.state.ml_url else a.state.service.live.describe()
    last = None
    for h in reversed(model.get("history", [])):     # the newest update since the last reset / snapshot load
        if h.get("reset") or h.get("restored_snapshot"):
            break
        last = h
        break
    try:
        prog = progress()
    except HTTPException:
        prog = {"busy": False}
    return {"range": st, "runs": ctl.runs_view()[:12], "progress": prog,
            "model": {"version": model["version"], "classes": model.get("classes"),
                      "started_from": next((h.get("restored_snapshot") or "trained model" for h in reversed(model.get("history", []))
                                            if h.get("reset") or h.get("restored_snapshot")), None),
                      "last_update": None if not last else {
                          "status": "ACCEPTED" if last.get("accepted") else "ROLLED BACK",
                          "kind": last.get("kind", "teach"), "at": last.get("at"), "reason": last.get("reason"),
                          "seconds": last.get("seconds"), "forgotten": last.get("forgotten"),
                          "version": last.get("version")}}}


class ResetIn(BaseModel):
    snapshot: str | None = Field(default="demo-start", max_length=40)
    restart_range: bool = True


@router.post("/reset")
def reset(body: ResetIn):
    """Back to the start of the show: fresh range containers (so no iptables rule survives), the range's
    flows / incidents / events / proposed actions deleted, attack runs and the naive shadow cleared, and
    the starting model loaded. Only data of the War Room site is touched."""
    from src.db.models import LiveEvent, LiveIncident, ResponseAction
    from src.live.routes import _RECENT, _RECENT_LOCK
    from src.range import controller
    ctl = controller.get()
    out = {}
    if body.restart_range:
        out["range"] = {k: ctl.up()[k] for k in ("up", "containers")}
    ctl.clear_runs()
    with _app().state.Session() as s:
        wids = select(LiveWindow.id).where(LiveWindow.site == A.SITE)
        out["deleted_flows"] = s.execute(LiveFlow.__table__.delete().where(LiveFlow.window_id.in_(wids))).rowcount
        out["deleted_windows"] = s.execute(LiveWindow.__table__.delete().where(LiveWindow.site == A.SITE)).rowcount
        s.execute(LiveEvent.__table__.delete().where(LiveEvent.site == A.SITE))
        s.execute(LiveIncident.__table__.delete().where(LiveIncident.site == A.SITE))
        s.execute(ResponseAction.__table__.delete().where(ResponseAction.site == A.SITE))
        s.commit()
    with _RECENT_LOCK:
        _RECENT.pop(A.SITE, None)
    out["shadow"] = _lab_call("POST", "/live/shadow/reset")
    if body.snapshot:
        try:
            out["model"] = _lab_call("POST", "/live/snapshot/load", {"name": body.snapshot})
        except HTTPException as exc:
            out["model"] = {"error": exc.detail}
    return out
