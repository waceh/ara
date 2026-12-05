"""Split conformal prediction over ranked candidates -> triage decision (plan §0.4, §6.2).

For each query the ranker scores are turned into probabilities with a softmax at temperature T.
Nonconformity of a labelled query = 1 - (highest probability among its gold candidates), or 1 when
no gold file is among the candidates at all (that miss is counted, not ignored).

    q_hat = the ceil((n + 1)(1 - alpha)) / n empirical quantile of calibration nonconformity
    set   = { candidates c : 1 - p(c) <= q_hat }

With exchangeable data the set contains at least one changed file with probability >= 1 - alpha.

Decision from the set size (P0 C.5):
    1            -> READY
    2 .. k       -> AMBIGUOUS     (human picks; k = max_set_size)
    0 or > k     -> NEEDS_INFO    (reason UNDERSPECIFIED: the evidence does not narrow it down)
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def softmax(scores: np.ndarray, temperature: float) -> np.ndarray:
    if len(scores) == 0:
        return scores
    z = (scores - scores.max()) / max(temperature, 1e-6)
    e = np.exp(z)
    return e / e.sum()


def nonconformity(scores: np.ndarray, labels: np.ndarray, temperature: float) -> float:
    if len(scores) == 0 or not labels.any():
        return 1.0
    p = softmax(scores, temperature)
    return float(1.0 - p[labels > 0].max())


def fit_temperature(groups: list[tuple[np.ndarray, np.ndarray]],
                    grid: tuple[float, ...] = (0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)) -> float:
    """Temperature maximising the likelihood of the best-ranked gold candidate (queries with a hit)."""
    best_t, best_ll = 1.0, -math.inf
    usable = [(s, y) for s, y in groups if len(s) and y.any()]
    if not usable:
        return 1.0
    for t in grid:
        ll = 0.0
        for s, y in usable:
            p = softmax(s, t)
            ll += math.log(max(p[y > 0].max(), 1e-12))
        if ll > best_ll:
            best_t, best_ll = t, ll
    return best_t


def quantile(nonconf: list[float], alpha: float) -> float:
    n = len(nonconf)
    if n == 0:
        return 1.0
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        return 1.0
    return float(sorted(nonconf)[k - 1])


@dataclass
class Calibration:
    alpha: float
    threshold: float
    temperature: float
    max_set_size: int
    n: int

    def candidate_set(self, scores: np.ndarray) -> list[int]:
        if len(scores) == 0:
            return []
        p = softmax(scores, self.temperature)
        idx = [i for i in np.argsort(-p) if 1.0 - p[i] <= self.threshold + 1e-12]
        return [int(i) for i in idx]

    def decide(self, scores: np.ndarray) -> tuple[str, list[int]]:
        s = self.candidate_set(scores)
        if len(s) == 1:
            return "READY", s
        if 2 <= len(s) <= self.max_set_size:
            return "AMBIGUOUS", s
        return "NEEDS_INFO", s


def calibrate(groups: list[tuple[np.ndarray, np.ndarray]], *, alpha: float, max_set_size: int,
              temperature: float | None = None) -> Calibration:
    t = temperature if temperature is not None else fit_temperature(groups)
    nc = [nonconformity(s, y, t) for s, y in groups]
    return Calibration(alpha=alpha, threshold=quantile(nc, alpha), temperature=t, max_set_size=max_set_size,
                       n=len(groups))


def evaluate(cal: Calibration, groups: list[tuple[np.ndarray, np.ndarray]]) -> dict:
    """Coverage, set sizes and decision quality on held-out labelled queries."""
    n = len(groups)
    if n == 0:
        return {"n": 0}
    covered, sizes = 0, []
    dec = {"READY": 0, "AMBIGUOUS": 0, "NEEDS_INFO": 0}
    ready_ok = amb_ok = 0
    for s, y in groups:
        d, idx = cal.decide(s)
        hit = any(y[i] > 0 for i in idx)
        covered += hit
        sizes.append(len(idx))
        dec[d] += 1
        if d == "READY" and hit:
            ready_ok += 1
        if d == "AMBIGUOUS" and hit:
            amb_ok += 1
    return {
        "n": n,
        "coverage": round(covered / n, 4),
        "mean_set_size": round(float(np.mean(sizes)), 2),
        "median_set_size": float(np.median(sizes)),
        "decisions": {k: round(v / n, 4) for k, v in dec.items()},
        "ready_precision": round(ready_ok / dec["READY"], 4) if dec["READY"] else None,
        "ambiguous_contains_gold": round(amb_ok / dec["AMBIGUOUS"], 4) if dec["AMBIGUOUS"] else None,
    }
