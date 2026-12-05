"""Learned rankers (plan §6.1).

- `linear`: pairwise logistic (RankNet-style) linear model in numpy. No native dependencies, robust
  with a few hundred queries, weights are directly interpretable. Default.
- `lgbm`  : LightGBM LambdaRank, used only when `lightgbm` is installed (`ara[lgbm]`; macOS needs
  libomp). Usually better once there are thousands of labelled queries.

Both are trained on groups (one group = the candidate files of one query) and saved as plain files
under `<workspace>/models/ranker/<ranker_id>/`.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .features import FEATURES

Group = tuple[np.ndarray, np.ndarray]   # (X: n_candidates x n_features, y: n_candidates)


def lgbm_available() -> bool:
    try:
        import lightgbm  # noqa: F401
    except Exception:
        return False
    return True


class LinearRanker:
    kind = "linear"

    def __init__(self, l2: float = 1e-2, epochs: int = 400, lr: float = 0.05, seed: int = 0):
        self.l2, self.epochs, self.lr, self.seed = l2, epochs, lr, seed
        self.mean = self.std = self.w = None

    def fit(self, groups: list[Group]) -> LinearRanker:
        groups = [(X, y) for X, y in groups if len(X)]
        if not groups:                       # nothing to learn from: neutral model
            self.mean, self.std, self.w = np.zeros(len(FEATURES)), np.ones(len(FEATURES)), np.zeros(len(FEATURES))
            return self
        X_all = np.vstack([X for X, _ in groups])
        self.mean = X_all.mean(axis=0)
        self.std = X_all.std(axis=0) + 1e-6
        diffs = []
        for X, y in groups:
            pos, neg = np.where(y > 0)[0], np.where(y <= 0)[0]
            if len(pos) == 0 or len(neg) == 0:
                continue
            Z = (X - self.mean) / self.std
            d = (Z[pos][:, None, :] - Z[neg][None, :, :]).reshape(-1, Z.shape[1])
            # each query contributes equally regardless of its number of pairs
            diffs.append((d, np.full(len(d), 1.0 / len(d))))
        if not diffs:
            self.w = np.zeros(X_all.shape[1])
            return self
        D = np.vstack([d for d, _ in diffs])
        W = np.concatenate([w for _, w in diffs])
        W = W / W.sum()
        w = np.zeros(D.shape[1])
        m = np.zeros_like(w)
        v = np.zeros_like(w)
        b1, b2, eps = 0.9, 0.999, 1e-8
        for t in range(1, self.epochs + 1):    # Adam on weighted logistic loss of score differences
            z = D @ w
            p = 1.0 / (1.0 + np.exp(np.clip(z, -30, 30)))     # = 1 - sigmoid(z)
            grad = -(D * (W * p)[:, None]).sum(axis=0) + self.l2 * w
            m = b1 * m + (1 - b1) * grad
            v = b2 * v + (1 - b2) * grad ** 2
            w -= self.lr * (m / (1 - b1 ** t)) / (np.sqrt(v / (1 - b2 ** t)) + eps)
        self.w = w
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return ((X - self.mean) / self.std) @ self.w

    def importance(self) -> dict[str, float]:
        return {f: round(float(x), 4) for f, x in sorted(zip(FEATURES, self.w), key=lambda kv: -abs(kv[1]))}

    def save(self, d: Path) -> None:
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.json").write_text(json.dumps({
            "kind": self.kind, "features": FEATURES, "mean": self.mean.tolist(), "std": self.std.tolist(),
            "w": self.w.tolist(), "params": {"l2": self.l2, "epochs": self.epochs, "lr": self.lr}}, indent=1))

    @classmethod
    def load(cls, d: Path) -> LinearRanker:
        data = json.loads((d / "model.json").read_text())
        _check_features(data["features"])
        r = cls(**data["params"])
        r.mean, r.std, r.w = (np.array(data[k]) for k in ("mean", "std", "w"))
        return r


class LGBMRanker:
    kind = "lgbm"

    def __init__(self, n_estimators: int = 200, num_leaves: int = 15, learning_rate: float = 0.05,
                 min_child_samples: int = 20, seed: int = 0):
        self.params = dict(n_estimators=n_estimators, num_leaves=num_leaves, learning_rate=learning_rate,
                           min_child_samples=min_child_samples, random_state=seed)
        self.model = None

    def fit(self, groups: list[Group]) -> LGBMRanker:
        import lightgbm as lgb

        groups = [(X, y) for X, y in groups if len(X)]
        X = np.vstack([g[0] for g in groups])
        y = np.concatenate([g[1] for g in groups]).astype(int)
        self.model = lgb.LGBMRanker(objective="lambdarank", verbose=-1, **self.params)
        self.model.fit(X, y, group=[len(g[0]) for g in groups])
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return self.model.predict(X)

    def importance(self) -> dict[str, float]:
        imp = self.model.booster_.feature_importance(importance_type="gain")
        total = float(imp.sum()) or 1.0
        return {f: round(float(x) / total, 4) for f, x in sorted(zip(FEATURES, imp), key=lambda kv: -kv[1])}

    def save(self, d: Path) -> None:
        d.mkdir(parents=True, exist_ok=True)
        self.model.booster_.save_model(str(d / "model.txt"))
        (d / "model.json").write_text(json.dumps({"kind": self.kind, "features": FEATURES, "params": self.params}))

    @classmethod
    def load(cls, d: Path) -> LGBMRanker:
        import lightgbm as lgb

        data = json.loads((d / "model.json").read_text())
        _check_features(data["features"])
        r = cls(**{k: v for k, v in data["params"].items() if k != "random_state"})
        booster = lgb.Booster(model_file=str(d / "model.txt"))
        r.model = type("_M", (), {"predict": staticmethod(booster.predict), "booster_": booster})()
        return r


def _check_features(saved: list[str]) -> None:
    if saved != FEATURES:
        raise ValueError("ranker was trained with a different feature set; retrain (ara rank train)")


def make(kind: str, **kw):
    if kind == "linear":
        return LinearRanker(**kw)
    if kind == "lgbm":
        return LGBMRanker(**kw)
    raise ValueError(kind)


def load(d: Path):
    kind = json.loads((d / "model.json").read_text())["kind"]
    return LinearRanker.load(d) if kind == "linear" else LGBMRanker.load(d)
