"""Continual learners: a uniform interface over every model in the comparison.

    learner.learn(graphs, tag)        train on a list of window graphs (one task
                                      or one drift-triggered adaptation cycle)
    learner.predict_proba(graph)      (n_edges, n_classes) probabilities

All learners consume the SAME cached window graphs. Tabular learners (XGBoost,
FFNN) read `graph.edge_attr` / `graph.y` directly, so every model is trained
and evaluated on exactly the same flows with exactly the same features.

Strategies
    xgboost_static   fit on the first call only, frozen afterwards
    *_naive          fine-tune on the newest data only (no safeguards)
    *_ewc            + EWC penalty
    *_replay         + replay
    *_ewc_replay     + both (our method for the GNN; ablation for the FFNN)
    *_joint          retrain on ALL data seen so far (non-continual upper bound, reference only)

Ordering: tasks are presented strictly in chronological order. Inside one
task, windows (GNN) or flows (FFNN) are shuffled between epochs — ordinary
SGD on that task's data. Nothing from a future task is ever visible.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass

import numpy as np
import torch
import torch.nn.functional as F
from torch_geometric.data import Batch, Data

from src.graph.sampling import iter_training_subgraphs
from src.graph.window_builder import edge_labels
from src.models.baseline_xgb import StaticXGBoost
from src.utils.safe_load import load_checkpoint
from src.models.egraphsage import EGraphSAGE
from src.models.ewc import EWC
from src.models.ffnn import FFNN
from src.models.replay_buffer import GraphReplayBuffer, TabularReplayBuffer
from src.utils.logging import get_logger

log = get_logger(__name__)

MODEL_SPECS = {
    "xgboost_static":   {"family": "xgb"},
    "gnn_naive":        {"family": "gnn", "ewc": False, "replay": False},
    "gnn_ewc":          {"family": "gnn", "ewc": True,  "replay": False},
    "gnn_replay":       {"family": "gnn", "ewc": False, "replay": True},
    "gnn_ewc_replay":   {"family": "gnn", "ewc": True,  "replay": True},
    "gnn_joint":        {"family": "gnn", "ewc": False, "replay": False, "joint": True},
    # improvement 7: identical to gnn_ewc_replay + topology augmentation during training
    "gnn_ewc_replay_topo": {"family": "gnn", "ewc": True, "replay": True, "topo_aug": True, "base": "gnn_ewc_replay"},
    "ffnn_naive":       {"family": "ffnn", "ewc": False, "replay": False},
    "ffnn_ewc":         {"family": "ffnn", "ewc": True,  "replay": False},
    "ffnn_replay":      {"family": "ffnn", "ewc": False, "replay": True},
    "ffnn_ewc_replay":  {"family": "ffnn", "ewc": True,  "replay": True},
    "ffnn_joint":       {"family": "ffnn", "ewc": False, "replay": False, "joint": True},
    # Review baselines. "ctx": the per-flow input also carries per-window host aggregates (src/graph/host_context.py):
    # if these match the GNN, the graph's advantage is "window context", not message passing.
    "ffnn_ctx_ewc_replay": {"family": "ffnn", "ewc": True, "replay": True, "ctx": True},
    "ffnn_ctx_naive":      {"family": "ffnn", "ewc": False, "replay": False, "ctx": True},   # leave-one-attack-out
    "xgboost_ctx_static":  {"family": "xgb", "ctx": True},                                   # leave-one-attack-out
    "ffnn_ctx_joint":      {"family": "ffnn", "ewc": False, "replay": False, "joint": True, "ctx": True},
    # XGBoost that keeps learning (the frozen-after-task-1 model is a strawman on its own): refit on the new task
    # plus a class-balanced reservoir of earlier flows (replay), or on everything seen so far (joint).
    # Standard continual-learning baselines on the same graph network (review point 3): distillation from the
    # previous model (LwF), and replay that also matches stored outputs (DER++). Hyper-parameters are the papers'
    # defaults (configs/default.yaml: cl), not tuned here.
    "gnn_lwf":             {"family": "gnn", "ewc": False, "replay": False, "lwf": True},
    "gnn_derpp":           {"family": "gnn", "ewc": False, "replay": True, "der": True},
    # A-GEM (Chaudhry et al., 2019): the replay buffer is a constraint, not extra loss. A step that would raise the
    # loss on stored windows is projected so it does not; no hyper-parameters of its own.
    "gnn_agem":            {"family": "gnn", "ewc": False, "replay": True, "agem": True},
    "xgboost_replay":      {"family": "xgb", "xgb_mode": "replay"},
    "xgboost_joint":       {"family": "xgb", "xgb_mode": "joint"},
    "xgboost_ctx_replay":  {"family": "xgb", "xgb_mode": "replay", "ctx": True},
}


def class_weights(labels: np.ndarray, num_classes: int, power: float, clip) -> torch.Tensor:
    """w_c = (N / (K_present * n_c)) ** power for classes present; 1.0 otherwise.

    Chosen over undersampling because undersampling benign traffic would delete
    edges and distort the graphs. power=0.5 (sqrt) tempers the weights so the
    rarest classes (WebAttack: ~100 flows) do not explode the false-positive rate.
    """
    counts = np.bincount(labels, minlength=num_classes).astype(np.float64)
    present = counts > 0
    w = np.ones(num_classes)
    if present.any():
        w[present] = (counts[present].sum() / (present.sum() * counts[present])) ** power
    w = np.clip(w, clip[0], clip[1])
    return torch.tensor(w, dtype=torch.float32)


@dataclass
class LearnStats:
    tag: str
    seconds: float
    steps: int
    final_loss: float
    extra: dict


class BaseLearner:
    name: str
    family: str

    def __init__(self, name: str, cfg: dict, n_features: int, num_classes: int, device: torch.device):
        self.name = name
        self.cfg = cfg
        self.spec = MODEL_SPECS[name]
        self.family = self.spec["family"]
        self.n_features = n_features
        self.num_classes = num_classes
        self.device = device
        self.label_mode = cfg["label_mode"]
        self.n_learn_calls = 0
        self.history: list[dict] = []

    def learn(self, graphs: list[Data], tag: str = "", epochs: int | None = None) -> LearnStats:
        raise NotImplementedError

    def predict_proba(self, g: Data) -> np.ndarray:
        raise NotImplementedError

    @property
    def adapts(self) -> bool:
        return self.family != "xgb"

    @staticmethod
    def _n_context() -> int:
        from src.graph.host_context import N_CONTEXT
        return N_CONTEXT

    def _x(self, g) -> torch.Tensor:
        """The per-flow input: the flow's own features, plus host context for the "ctx" baselines."""
        if self.spec.get("ctx"):
            from src.graph.host_context import flow_inputs
            return flow_inputs(g)
        return g.edge_attr


# ---------------------------------------------------------------------------
class XGBLearner(BaseLearner):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.mode = self.spec.get("xgb_mode", "static")
        self.model = StaticXGBoost(self.num_classes, self.cfg["xgboost"], seed=self.cfg["seed"],
                                   device="cuda" if self.device.type == "cuda" else "cpu",
                                   frozen=self.mode == "static")
        rcfg = self.cfg["replay"]
        self.buffer = TabularReplayBuffer(rcfg["flows_per_class"], rcfg["flows_per_step"], seed=self.cfg["seed"]) \
            if self.mode == "replay" else None
        self.joint_X: list[np.ndarray] = []
        self.joint_y: list[np.ndarray] = []

    def learn(self, graphs, tag="", epochs=None):
        t0 = time.time()
        if self.mode == "static" and self.model.trained:
            return LearnStats(tag, 0.0, 0, float("nan"), {"frozen": True})
        X_new = torch.cat([self._x(g) for g in graphs]).numpy()
        ycat_new = torch.cat([g.y for g in graphs]).numpy()
        if self.mode == "joint":                       # refit on everything seen so far
            self.joint_X.append(X_new)
            self.joint_y.append(ycat_new)
            X, ycat = np.concatenate(self.joint_X), np.concatenate(self.joint_y)
        elif self.mode == "replay" and self.buffer.categories:   # refit on the new task + stored earlier flows
            rX = np.concatenate([self.buffer.X[c] for c in self.buffer.categories])
            ry = np.concatenate([self.buffer.y_cat[c] for c in self.buffer.categories])
            X, ycat = np.concatenate([X_new, rX]), np.concatenate([ycat_new, ry])
        else:
            X, ycat = X_new, ycat_new
        y = (ycat > 0).astype(np.int64) if self.label_mode == "binary" else ycat.astype(np.int64)
        tcfg = self.cfg["train"]
        w = class_weights(y, self.num_classes, tcfg["class_weight_power"], tcfg["class_weight_clip"]).numpy()
        self.model.fit(X, y, sample_weight=w[y])
        if self.buffer is not None:
            self.buffer.add(X_new, ycat_new)
        self.n_learn_calls += 1
        return LearnStats(tag, time.time() - t0, 1, float("nan"), {"n_train": len(y)})

    def predict_proba(self, g):
        return self.model.predict_proba(self._x(g).numpy())

    @property
    def adapts(self) -> bool:
        return self.mode != "static"


# ---------------------------------------------------------------------------
class _TorchLearner(BaseLearner):
    """Shared optimiser / EWC / replay plumbing for GNN and FFNN learners."""

    # ---- snapshot / rollback (improvement 8: safe adaptation gate) ------------
    def snapshot_state(self) -> dict:
        """Everything learn() mutates: weights, optimiser moments, EWC anchors/Fisher,
        replay buffer contents and the per-learner RNG."""
        return {
            "model": {k: v.detach().clone() for k, v in self.model.state_dict().items()},
            "optimizer": copy.deepcopy(self.optimizer.state_dict()),
            "ewc": copy.deepcopy(self.ewc.state_dict()) if getattr(self, "ewc", None) is not None else None,
            "buffer": self.buffer.snapshot() if getattr(self, "buffer", None) is not None else None,
            "buffered_windows": set(getattr(self, "buffered_windows", set())),
            "rng": copy.deepcopy(self.rng.bit_generator.state),
            "n_learn_calls": self.n_learn_calls, "history_len": len(self.history),
        }

    def restore_state(self, st: dict) -> None:
        self.model.load_state_dict(st["model"])
        self.optimizer.load_state_dict(st["optimizer"])
        if st["ewc"] is not None:
            self.ewc.load_state_dict(st["ewc"], self.device)
        if st["buffer"] is not None:
            self.buffer.restore(st["buffer"])
        if hasattr(self, "buffered_windows"):
            self.buffered_windows = set(st["buffered_windows"])
        self.rng.bit_generator.state = st["rng"]
        self.n_learn_calls = st["n_learn_calls"]
        del self.history[st["history_len"]:]

    def _post_init(self, model: torch.nn.Module):
        self.model = model.to(self.device)
        tcfg = self.cfg["train"]
        self.lr = float(tcfg["lr"])
        self.optimizer = self._make_optimizer()
        ecfg = self.cfg["ewc"]
        self.ewc = EWC(self.model, ecfg["lambda"], ecfg["gamma"], ecfg["normalize"], ecfg["stability_warn"]) \
            if self.spec.get("ewc") else None
        self.rng = np.random.default_rng(self.cfg["seed"])
        self.joint_store: list[Data] = []

    def _make_optimizer(self):
        tcfg = self.cfg["train"]
        if tcfg["optimizer"] == "sgd":
            return torch.optim.SGD(self.model.parameters(), lr=self.lr, momentum=0.9,
                                   weight_decay=tcfg["weight_decay"])
        return torch.optim.Adam(self.model.parameters(), lr=self.lr, weight_decay=tcfg["weight_decay"])

    def _step(self, loss: torch.Tensor) -> None:
        self.optimizer.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(self.model.parameters(), self.cfg["train"]["grad_clip"])
        self.optimizer.step()

    def _agem_step(self, loss: torch.Tensor, ref_loss: torch.Tensor | None) -> bool:
        """A-GEM (Chaudhry et al., 2019): g = grad(loss), g_ref = grad(ref_loss) on replayed memory. If
        g . g_ref < 0 the step would raise the memory loss, so g is replaced by g - (g.g_ref / |g_ref|^2) g_ref.
        Returns True if the gradient was projected."""
        params = [p for p in self.model.parameters() if p.requires_grad]
        self.optimizer.zero_grad(set_to_none=True)
        g_ref = None
        if ref_loss is not None and ref_loss.requires_grad:
            g_ref = torch.autograd.grad(ref_loss, params, allow_unused=True)
        loss.backward()
        projected = False
        if g_ref is not None:
            pairs = [(p.grad, r) for p, r in zip(params, g_ref) if p.grad is not None and r is not None]
            dot = sum((g * r).sum() for g, r in pairs)
            ref2 = sum((r * r).sum() for _, r in pairs)
            if pairs and float(dot) < 0 and float(ref2) > 0:
                coef = dot / ref2
                for g, r in pairs:
                    g.sub_(coef * r)
                projected = True
        torch.nn.utils.clip_grad_norm_(self.model.parameters(), self.cfg["train"]["grad_clip"])
        self.optimizer.step()
        return projected

    def _check_finite(self, loss: torch.Tensor, tag: str) -> None:
        if not torch.isfinite(loss):
            raise FloatingPointError(
                f"{self.name}: non-finite loss during '{tag}'. If EWC is enabled check "
                f"lr*lambda*max(F) (currently {self.ewc.stability_ratio(self.lr) if self.ewc else 'n/a'}).")


# ---------------------------------------------------------------------------
class GNNLearner(_TorchLearner):
    def __init__(self, *a, node_in: int = 3, **kw):
        super().__init__(*a, **kw)
        gcfg = self.cfg["graph"]
        self.node_in = node_in
        self._post_init(EGraphSAGE(node_in, self.n_features, self.num_classes, gcfg["hidden"],
                                   gcfg["layers"], gcfg["dropout"], gcfg["edge_skip"]))
        rcfg = self.cfg["replay"]
        self.buffer = GraphReplayBuffer(rcfg["graphs_per_class"], rcfg["graphs_per_step"],
                                        rcfg["min_class_edges"], seed=self.cfg["seed"]) \
            if self.spec.get("replay") else None
        self.der_logits: dict[int, torch.Tensor] = {}     # DER++: window id -> outputs when it was stored

    def _distill(self, sub: Data, teacher, T: float) -> torch.Tensor:
        """LwF (Li & Hoiem, 2017): keep the outputs on the new task's flows close to the previous model's."""
        sub = sub.to(self.device)
        m = sub.target_mask
        new = self.model(sub.x, sub.edge_index, sub.edge_attr)[m]
        with torch.no_grad():
            old = teacher(sub.x, sub.edge_index, sub.edge_attr)[m]
        return F.kl_div(F.log_softmax(new / T, dim=-1), F.softmax(old / T, dim=-1), reduction="batchmean") * T * T

    def _der_loss(self, stored: list, replayed: list) -> torch.Tensor:
        """DER++ (Buzzega et al., 2020): MSE between the outputs on replayed flows now and when they were stored."""
        losses = []
        for g, sub in zip(stored, replayed):
            target = self.der_logits.get(int(g.window_id))
            if target is None:
                continue
            sub = sub.to(self.device)
            m = sub.target_mask
            out = self.model(sub.x, sub.edge_index, sub.edge_attr)[m]
            losses.append(F.mse_loss(out, target[sub.e_id.cpu()[m.cpu()]].to(self.device)))
        return torch.stack(losses).mean() if losses else torch.zeros((), device=self.device)

    # -- loss helpers --------------------------------------------------------
    def _labels(self, g) -> torch.Tensor:
        return edge_labels(g, self.label_mode)

    def _augment(self, g: Data) -> Data:
        """Improvement 7 — topology augmentation. With probability p the window's
        source hosts are reassigned at random (as in the IP-remap test), so the
        attacker is no longer a single hub and the model must rely on behaviour."""
        if not self.spec.get("topo_aug"):
            return g
        acfg = self.cfg["graph"].get("topology_augment", {"prob": 0.5, "pool_size": 65536})
        if self.rng.random() >= float(acfg["prob"]):
            return g
        from src.graph.ip_remap import reassign_sources
        return reassign_sources(g, int(acfg["pool_size"]), int(self.rng.integers(2**31)),
                                self.cfg["graph"]["node_features"])

    def _loss_on(self, sub: Data, weight: torch.Tensor, category_balanced: bool = False) -> torch.Tensor:
        sub = sub.to(self.device)
        logits = self.model(sub.x, sub.edge_index, sub.edge_attr)
        mask = sub.target_mask & sub.label_mask if "label_mask" in sub else sub.target_mask
        if not bool(mask.any()):                 # no labelled target in this (sub)graph
            return logits.sum() * 0.0
        if not category_balanced:
            return F.cross_entropy(logits[mask], self._labels(sub)[mask], weight=weight)
        # Category-balanced replay loss: mean CE per category, then mean over
        # categories. A replayed WebAttack window holds a handful of attack
        # edges among ~5k benign ones; a plain edge-mean would let benign edges
        # swamp the very category the window was stored to preserve. The FFNN
        # buffer gets the same effect by sampling rows category-balanced, so
        # this keeps the FFNN-vs-GNN comparison symmetric.
        per_edge = F.cross_entropy(logits[mask], self._labels(sub)[mask], reduction="none")
        cats = sub.y[mask]
        present = torch.unique(cats)
        return torch.stack([per_edge[cats == c].mean() for c in present]).mean()

    def _raw_task_loss(self, model, g: Data) -> torch.Tensor:
        """Plain CE on one window — used for Fisher estimation (EWC TRAP 2: no penalty, no replay)."""
        sub = next(iter_training_subgraphs(g, self.cfg["graph"]["neighbor_sampling"], self.rng))
        sub = sub.to(self.device)
        logits = model(sub.x, sub.edge_index, sub.edge_attr)
        return F.cross_entropy(logits[sub.target_mask], self._labels(sub)[sub.target_mask])

    def learn(self, graphs: list[Data], tag: str = "", epochs: int | None = None, finalize: bool = True) -> LearnStats:
        """Train on `graphs`. With finalize=False only the gradient steps run: EWC consolidation and the
        replay-buffer update are left to finalize(), so a caller can train epoch by epoch, check each
        epoch, and consolidate once on the weights it keeps (live adaptation, src/live/engine.py)."""
        t0 = time.time()
        if not graphs:
            return LearnStats(tag, 0.0, 0, float("nan"), {"skipped": "no graphs"})
        tcfg, rcfg, ns = self.cfg["train"], self.cfg["replay"], self.cfg["graph"]["neighbor_sampling"]
        epochs = epochs or tcfg["gnn_epochs"]

        if self.spec.get("joint"):
            self.joint_store.extend(graphs)
            train_graphs = self.joint_store
        else:
            train_graphs = graphs

        # class weights from LABELLED flows only (active learning labels a few flows per window)
        labels = torch.cat([self._labels(g)[g.label_mask] if "label_mask" in g else self._labels(g)
                            for g in train_graphs]).numpy()
        weight = class_weights(labels, self.num_classes, tcfg["class_weight_power"],
                               tcfg["class_weight_clip"]).to(self.device)
        # LwF: the model as it was before this task is the teacher for the outputs on the new data
        teacher = None
        if self.spec.get("lwf") and self.n_learn_calls > 0:
            teacher = copy.deepcopy(self.model).eval()
            for p_ in teacher.parameters():
                p_.requires_grad_(False)
        ccfg = self.cfg.get("cl") or {}
        self.model.train()
        steps, last, n_projected = 0, float("nan"), 0
        agem = bool(self.spec.get("agem"))
        for _ in range(epochs):
            for gi in self.rng.permutation(len(train_graphs)):
                for sub in iter_training_subgraphs(self._augment(train_graphs[gi]), ns, self.rng):
                    loss = self._loss_on(sub, weight)
                    if teacher is not None:
                        loss = loss + float(ccfg.get("lwf_lambda", 1.0)) * self._distill(sub, teacher,
                                                                                      float(ccfg.get("lwf_T", 2.0)))
                    replay_loss = torch.zeros((), device=self.device)
                    if self.buffer is not None and self.buffer.categories:
                        # Fixed replay budget per step (see replay_buffer.py). Stored
                        # windows are batched into one disjoint-union graph.
                        stored = self.buffer.sample()
                        replayed = [next(iter_training_subgraphs(self._augment(r), ns, self.rng)) for r in stored]
                        if replayed:
                            rb = Batch.from_data_list(replayed)
                            replay_loss = self._loss_on(rb, weight,
                                                        category_balanced=rcfg.get("category_balanced_loss", False))
                            if self.spec.get("der"):     # DER++: also match the outputs recorded at storage time
                                replay_loss = replay_loss + float(ccfg.get("der_alpha", 0.5)) * self._der_loss(
                                    stored, replayed)
                    penalty = self.ewc.penalty() if self.ewc is not None else 0.0
                    if agem:                     # memory constrains the step instead of adding to the loss
                        total = loss + penalty
                        self._check_finite(total, tag)
                        n_projected += self._agem_step(total, replay_loss)
                    else:
                        total = loss + rcfg["replay_weight"] * replay_loss + penalty
                        self._check_finite(total, tag)
                        self._step(total)
                    steps += 1
                    last = float(total.detach())

        extra = self.finalize(graphs, tag) if finalize else {"finalized": False}
        if agem:
            extra["agem_projected_steps"] = n_projected
        stats = LearnStats(tag, time.time() - t0, steps, last, extra)
        self.history.append(stats.__dict__)
        return stats

    def finalize(self, graphs: list[Data], tag: str = "") -> dict:
        """End of a task: EWC consolidation (only AFTER training finished, EWC TRAP 1) and replay update."""
        extra = {}
        if self.ewc is not None:
            idx = self.rng.permutation(len(graphs))[: self.cfg["ewc"]["fisher_batches"]]
            extra["ewc"] = self.ewc.consolidate((graphs[i] for i in idx), self._raw_task_loss, lr=self.lr, tag=tag)
        if self.buffer is not None:
            if self.spec.get("der"):                  # DER++ stores each window's outputs as they are now
                self.model.eval()
                with torch.no_grad():
                    for g in graphs:
                        self.der_logits[int(g.window_id)] = self.model(
                            g.x.to(self.device), g.edge_index.to(self.device), g.edge_attr.to(self.device)).cpu()
                self.model.train()
            self.buffer.add_many(graphs)
            extra["buffer"] = self.buffer.summary()
        self.n_learn_calls += 1
        return extra

    @torch.no_grad()
    def predict_proba(self, g: Data) -> np.ndarray:
        self.model.eval()
        # NB: Data.to() is in-place in PyG; never call it on cached graphs.
        logits = self.model(g.x.to(self.device), g.edge_index.to(self.device), g.edge_attr.to(self.device))
        return torch.softmax(logits, dim=-1).cpu().numpy()

    @torch.no_grad()
    def predict_details(self, g: Data) -> tuple[np.ndarray, np.ndarray]:
        """(logits, embeddings) per flow — for novelty scoring and embedding drift."""
        self.model.eval()
        logits, z = self.model.forward_with_embedding(g.x.to(self.device), g.edge_index.to(self.device),
                                                      g.edge_attr.to(self.device))
        return logits.cpu().numpy(), z.cpu().numpy()


# ---------------------------------------------------------------------------
class FFNNLearner(_TorchLearner):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        fcfg = self.cfg["ffnn"]
        n_in = self.n_features + (self._n_context() if self.spec.get("ctx") else 0)
        self._post_init(FFNN(n_in, self.num_classes, tuple(fcfg["hidden"]), fcfg["dropout"]))
        rcfg = self.cfg["replay"]
        self.buffer = TabularReplayBuffer(rcfg["flows_per_class"], rcfg["flows_per_step"], seed=self.cfg["seed"]) \
            if self.spec.get("replay") else None
        self.joint_X: list[np.ndarray] = []
        self.joint_y: list[np.ndarray] = []
        self.buffered_windows: set[int] = set()

    def _to_labels(self, y_cat: np.ndarray) -> np.ndarray:
        return (y_cat > 0).astype(np.int64) if self.label_mode == "binary" else y_cat.astype(np.int64)

    def _raw_task_loss(self, model, batch) -> torch.Tensor:
        xb, yb = batch
        return F.cross_entropy(model(xb), yb)   # EWC TRAP 2: raw task loss only

    def learn(self, graphs: list[Data], tag: str = "", epochs: int | None = None) -> LearnStats:
        t0 = time.time()
        if not graphs:
            return LearnStats(tag, 0.0, 0, float("nan"), {"skipped": "no graphs"})
        tcfg, rcfg = self.cfg["train"], self.cfg["replay"]
        epochs = epochs or tcfg["ffnn_epochs"]
        # only LABELLED flows train the per-flow model (active learning labels a few per window)
        X_new = torch.cat([self._x(g)[g.label_mask] if "label_mask" in g else self._x(g) for g in graphs]).numpy()
        ycat_new = torch.cat([g.y[g.label_mask] if "label_mask" in g else g.y for g in graphs]).numpy()
        if len(ycat_new) == 0:
            return LearnStats(tag, 0.0, 0, float("nan"), {"skipped": "no labelled flows"})
        if self.spec.get("joint"):
            self.joint_X.append(X_new)
            self.joint_y.append(ycat_new)
            X, ycat = np.concatenate(self.joint_X), np.concatenate(self.joint_y)
        else:
            X, ycat = X_new, ycat_new
        y = self._to_labels(ycat)
        weight = class_weights(y, self.num_classes, tcfg["class_weight_power"],
                               tcfg["class_weight_clip"]).to(self.device)

        # Small matrices live on the GPU; large ones (e.g. joint training on 2018,
        # ~2 GB) stay in host memory and only mini-batches are transferred.
        on_device = X.nbytes < 1_000_000_000
        store = self.device if on_device else torch.device("cpu")
        Xt = torch.from_numpy(X).to(store)
        yt = torch.from_numpy(y).to(store)
        bs = int(tcfg["ffnn_batch_size"])
        self.model.train()
        steps, last = 0, float("nan")
        for _ in range(epochs):
            perm = torch.from_numpy(self.rng.permutation(len(y))).to(store)
            for s in range(0, len(y), bs):
                idx = perm[s:s + bs]
                xb, yb = Xt[idx].to(self.device, non_blocking=True), yt[idx].to(self.device, non_blocking=True)
                loss = F.cross_entropy(self.model(xb), yb, weight=weight)
                replay_loss = torch.zeros((), device=self.device)
                if self.buffer is not None and self.buffer.categories:
                    rX, rcat = self.buffer.sample()
                    rX = torch.from_numpy(rX).to(self.device)
                    ry = torch.from_numpy(self._to_labels(rcat)).to(self.device)
                    replay_loss = F.cross_entropy(self.model(rX), ry, weight=weight)
                penalty = self.ewc.penalty() if self.ewc is not None else 0.0
                total = loss + rcfg["replay_weight"] * replay_loss + penalty
                self._check_finite(total, tag)
                self._step(total)
                steps += 1
                last = float(total.detach())

        extra = {}
        if self.ewc is not None:   # after training only (TRAP 1)
            n_new = len(X_new)
            Xn = torch.from_numpy(X_new).to(self.device)
            yn = torch.from_numpy(self._to_labels(ycat_new)).to(self.device)
            order = torch.from_numpy(self.rng.permutation(n_new)).to(self.device)
            batches = ((Xn[order[s:s + bs]], yn[order[s:s + bs]]) for s in range(0, n_new, bs))
            extra["ewc"] = self.ewc.consolidate(batches, self._raw_task_loss,
                                                max_batches=self.cfg["ewc"]["fisher_batches"], lr=self.lr, tag=tag)
        if self.buffer is not None:
            # Offer each window's flows to the reservoir once (drift adaptations overlap).
            fresh = [g for g in graphs if int(g.window_id) not in self.buffered_windows]
            if fresh:
                sel = lambda g, t: t[g.label_mask] if "label_mask" in g else t  # noqa: E731
                self.buffer.add(torch.cat([sel(g, self._x(g)) for g in fresh]).numpy(),
                                torch.cat([sel(g, g.y) for g in fresh]).numpy())
                self.buffered_windows.update(int(g.window_id) for g in fresh)
            extra["buffer"] = self.buffer.summary()
        self.n_learn_calls += 1
        stats = LearnStats(tag, time.time() - t0, steps, last, extra)
        self.history.append(stats.__dict__)
        return stats

    @torch.no_grad()
    def predict_proba(self, g: Data) -> np.ndarray:
        self.model.eval()
        out = []
        X = self._x(g)
        for s in range(0, len(X), 65536):
            out.append(torch.softmax(self.model(X[s:s + 65536].to(self.device)), dim=-1).cpu())
        return torch.cat(out).numpy()

    @torch.no_grad()
    def predict_details(self, g: Data) -> tuple[np.ndarray, np.ndarray]:
        """(logits, embeddings) per flow — for novelty scoring and embedding drift."""
        self.model.eval()
        L, Z = [], []
        X = self._x(g)
        for s in range(0, len(X), 65536):
            lo, z = self.model.forward_with_embedding(X[s:s + 65536].to(self.device))
            L.append(lo.cpu()); Z.append(z.cpu())
        return torch.cat(L).numpy(), torch.cat(Z).numpy()


def load_learner_checkpoint(learner: BaseLearner, path) -> BaseLearner:
    """Restore model weights (and EWC state) from a run_continual checkpoint."""
    import pickle
    from pathlib import Path
    path = Path(path)
    if learner.family == "xgb":
        with open(path.with_suffix(".pkl"), "rb") as fh:
            learner.model = pickle.load(fh)
        return learner
    state = load_checkpoint(path, map_location=learner.device)
    learner.model.load_state_dict(state["model"])
    if getattr(learner, "ewc", None) is not None and "ewc" in state:
        learner.ewc.load_state_dict(state["ewc"], learner.device)
    return learner


def make_learner(name: str, cfg: dict, n_features: int, num_classes: int, device: torch.device,
                 node_in: int = 3) -> BaseLearner:
    """`cfg["model_overrides"][name]` (list of key=value) is applied for this model
    only, e.g. a λ selected separately for the GNN and the FFNN."""
    per_model = (cfg.get("model_overrides") or {}).get(name)
    if per_model:
        from src.utils.config import apply_overrides
        cfg = apply_overrides(cfg, per_model)
    fam = MODEL_SPECS[name]["family"]
    if fam == "xgb":
        return XGBLearner(name, cfg, n_features, num_classes, device)
    if fam == "gnn":
        return GNNLearner(name, cfg, n_features, num_classes, device, node_in=node_in)
    return FFNNLearner(name, cfg, n_features, num_classes, device)


def snapshot(learner: BaseLearner) -> BaseLearner:
    """Deep copy (used by the drift experiment to branch a learner)."""
    return copy.deepcopy(learner)
