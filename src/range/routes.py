"""War Room range endpoints (mounted by src/api/app.py).

    GET  /range/status                 containers, streaming, flows/s, blocks
    POST /range/up | /range/down       start (fresh) or remove the isolated range
    GET  /range/attacks                the attack menu (with MITRE ATT&CK technique)
    POST /range/attacks/{id}/launch    run one scripted attack from its attacker container(s)
    GET  /range/runs[/{run_id}]        attack runs: stopwatch, detection, terminal output
    POST /range/enforce                apply an analyst-APPROVED action as a real rule inside the range
    POST /range/blocks/{id}/undo       remove that rule again

SAFETY: attacks and rules only ever touch the isolated range subnet (src/range/guard.py); every other
target is refused. The existing dry-run guarantee is unchanged: /actions/{id}/decision still only records
a decision. A rule is applied ONLY by /range/enforce, only for an action a human approved, only for an
incident of the War Room range site, and only inside range containers.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from src.range import attacks as A
from src.range import controller
from src.range.guard import RangeGuardError

router = APIRouter(prefix="/range", tags=["war room range"])


def _ctl():
    return controller.get()


@router.get("/status")
def range_status():
    return _ctl().status()


@router.post("/up")
async def range_up():
    try:
        return await run_in_threadpool(_ctl().up)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))


@router.post("/down")
async def range_down():
    return await run_in_threadpool(_ctl().down)


@router.get("/attacks")
def range_attacks():
    return {"attacks": [a.public() for a in A.CATALOG.values()], "site": A.SITE}


@router.post("/attacks/{attack_id}/launch")
def range_launch(attack_id: str):
    try:
        return _ctl().launch(attack_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except RangeGuardError as exc:
        raise HTTPException(403, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


@router.get("/runs")
def range_runs():
    return {"runs": _ctl().runs_view()}


@router.get("/runs/{run_id}")
def range_run(run_id: str, since: int = Query(0, ge=0)):
    try:
        return _ctl().run_view(run_id, since)
    except KeyError:
        raise HTTPException(404, f"no attack run {run_id}")


class EnforceIn(BaseModel):
    action_id: int
    analyst: str = Field(default="analyst", max_length=64)


@router.post("/enforce")
def range_enforce(body: EnforceIn):
    """Apply an APPROVED containment action as a real iptables rule inside the War Room range."""
    from src.api import app as appmod
    from src.db.models import ResponseAction
    with appmod.state.Session() as s:
        act = s.get(ResponseAction, body.action_id)
        if act is None:
            raise HTTPException(404, f"no action {body.action_id}")
        if act.status != "approved":
            raise HTTPException(409, f"action {body.action_id} is {act.status!r}; a human must approve it first")
        if act.site != A.SITE:
            raise HTTPException(403, f"refused: only War Room range incidents can be enforced (site {act.site!r})")
        action, target = act.action, act.target
    try:
        return _ctl().enforce(body.action_id, action, target, by=body.analyst)
    except RangeGuardError as exc:
        raise HTTPException(403, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


class UndoIn(BaseModel):
    analyst: str = Field(default="analyst", max_length=64)


@router.post("/blocks/{block_id}/undo")
def range_undo(block_id: str, body: UndoIn | None = None):
    try:
        return _ctl().unblock(block_id, by=(body.analyst if body else "analyst"))
    except KeyError:
        raise HTTPException(404, f"no block {block_id}")


@router.get("/blocks")
def range_blocks():
    return {"blocks": _ctl().status()["blocks"]}


class SettingsIn(BaseModel):
    alarm_min_confidence: float = Field(ge=0.0, le=1.0)


@router.post("/settings")
def range_settings(body: SettingsIn):
    """The War Room's alarm threshold (shown on screen): an attack verdict counts as an alarm for the
    stopwatch and the incident panel only at or above this confidence."""
    _ctl().alarm_min_confidence = body.alarm_min_confidence
    return {"alarm_min_confidence": body.alarm_min_confidence}
