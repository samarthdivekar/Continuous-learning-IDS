"""War Room learning acts on the ML side: the memory meter, the naive-retraining shadow model and the
deliberately bad update. Every number comes from the same held-out test windows the safety gate uses.

  meter          per-attack-class recall (+ macro-F1, false-alarm rate) of the live model or the shadow on
                 the held-out TEST windows of every training task: "does it still remember each attack?"
  shadow         NAIVE retraining for comparison: the same labelled range traffic, ordinary fine-tuning
                 (full learning rate, no replay, no EWC, no safety gate), starting from the same weights the
                 last real update started from. It is never deployed and never scores live traffic.
  bad update     a candidate trained the naive way and offered to the safety gate as if it were a real
                 update. The gate's verdict is reported as it is. Even if the gate passed it, a sabotage
                 candidate is never deployed - the result says so.
"""
from __future__ import annotations

import time

from src.training.learners import make_learner
from src.utils.config import num_classes

NAIVE_EPOCHS = 3          # ordinary fine-tuning for a few epochs at the normal learning rate


class WarRoomLab:
    def __init__(self, engine):
        self.engine = engine
        self.shadow = None
        self.shadow_info: dict | None = None
        self._meter_cache: dict = {}

    # ------------------------------------------------------------------ meter
    def meter(self, which: str = "live") -> dict:
        eng = self.engine
        if which == "shadow":
            if self.shadow is None:
                return {"which": "shadow", "available": False}
            key = ("shadow", id(self.shadow), self.shadow_info.get("trained_at"))
            learner = self.shadow
        else:
            with eng.svc.lock:
                learner = eng.ensure()
            key = ("live", eng.version)
        if key not in self._meter_cache:
            t0 = time.time()
            m = eng._old_attack_metrics(learner)
            self._meter_cache = {k: v for k, v in self._meter_cache.items() if k[0] != key[0]}
            self._meter_cache[key] = {**m, "seconds": round(time.time() - t0, 1)}
        out = {"which": which, "available": True, **self._meter_cache[key],
               "version": eng.version if which == "live" else None}
        if which == "shadow":
            out["info"] = self.shadow_info
        return out

    # ------------------------------------------------------------------ naive copy
    def _naive_candidate(self, windows, base_model: dict, epochs: int):
        eng, svc = self.engine, self.engine.svc
        node_in = 3 if svc.cfg["graph"]["node_features"] == "degree" else 1
        naive = make_learner("gnn_naive", svc.cfg, svc.data.meta["n_features"], num_classes(svc.cfg), svc.device,
                             node_in=node_in)
        naive.model.load_state_dict(base_model)
        graphs = [eng.graph(f, labs, window_id=eng.version * 1000 + i + 20_000_000) for i, (f, labs) in enumerate(windows)]
        graphs = [g for g in graphs if bool(g.label_mask.any())]
        if not graphs:
            raise ValueError("no labelled flows to learn from")
        for e in range(1, epochs + 1):
            eng.progress.update(phase=f"naive training, epoch {e} of {epochs}", epoch=e, epochs_max=epochs)
            naive.learn(graphs, tag=f"naive_e{e}", epochs=1, finalize=False)
        return naive, sum(int(g.label_mask.sum()) for g in graphs)

    def train_shadow(self, windows, epochs: int = NAIVE_EPOCHS) -> dict:
        eng = self.engine
        t0 = time.time()
        with eng.svc.lock:
            eng.ensure()
            base = eng.last_base_model or {k: v.detach().clone() for k, v in eng.learner.model.state_dict().items()}
            started_from = "the weights the last update started from" if eng.last_base_model else "the live model now"
        eng.progress = {"busy": True, "kind": "naive", "phase": "starting", "epoch": 0, "epochs_max": epochs,
                        "started": t0}
        try:
            self.shadow, n = self._naive_candidate(windows, base, epochs)
            self.shadow_info = {"trained_at": time.time(), "labelled_flows": n, "epochs": epochs,
                                "settings": "full learning rate, no replay, no EWC, no safety gate",
                                "started_from": started_from, "deployed": False}
            eng.progress.update(phase="measuring the naive copy's memory")
            m = self.meter("shadow")
            self.shadow_info["seconds"] = round(time.time() - t0, 1)
            return {**m, "info": self.shadow_info}
        finally:
            eng.progress = {"busy": False, "kind": "naive", "phase": "done", "seconds": round(time.time() - t0, 1)}

    def reset_shadow(self) -> dict:
        self.shadow, self.shadow_info = None, None
        self._meter_cache = {k: v for k, v in self._meter_cache.items() if k[0] != "shadow"}
        return {"shadow": None}

    # ------------------------------------------------------------------ sabotage
    def bad_update(self, windows, epochs: int = NAIVE_EPOCHS) -> dict:
        """Offer a naively trained candidate to the safety gate. Never deployed, whatever the gate says."""
        eng = self.engine
        t0 = time.time()
        with eng.svc.lock:
            live = eng.ensure()
            base = {k: v.detach().clone() for k, v in live.model.state_dict().items()}
        eng.progress = {"busy": True, "kind": "bad_update", "phase": "starting", "epoch": 0, "epochs_max": epochs,
                        "started": t0}
        try:
            cand, n = self._naive_candidate(windows, base, epochs)
            eng.progress.update(phase="safety check")
            before = self.meter("live")
            after = eng._old_attack_metrics(cand)
            reasons = eng._gate(before, None, after, None, 0)
            forgotten = sorted(c for c, r0 in before["recall_per_category"].items()
                               if r0 - after["recall_per_category"].get(c, 0.0) > eng.max_recall_drop)
            from datetime import datetime, timezone
            rec = {"accepted": False, "kind": "bad_update", "version": eng.version, "labelled_flows": n,
                   "at": datetime.now(timezone.utc).isoformat(),
                   "seconds": round(time.time() - t0, 1), "epochs_kept": 0, "epochs_max": epochs,
                   "old_attacks_before": {k: before[k] for k in ("macro_f1", "fpr", "attack_recall", "recall_per_category")},
                   "old_attacks_after": after, "forgotten": forgotten, "gate_rejected": bool(reasons),
                   "reason": ("rolled back: " + "; ".join(reasons)) if reasons else
                             "the safety gate did NOT reject this candidate; it was not deployed anyway (sabotage test)",
                   "settings": "full learning rate, new attack only, no replay, no EWC"}
            with eng.svc.lock:
                eng.history.append(rec)
            return rec
        finally:
            eng.progress = {"busy": False, "kind": "bad_update", "phase": "done", "seconds": round(time.time() - t0, 1)}


def lab_of(engine) -> WarRoomLab:
    lab = getattr(engine, "_warroom_lab", None)
    if lab is None:
        lab = engine._warroom_lab = WarRoomLab(engine)
    return lab
