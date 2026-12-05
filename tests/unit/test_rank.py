from __future__ import annotations

import numpy as np

from ara.rank import conformal
from ara.rank.features import FEATURES
from ara.rank.models import LinearRanker, load


def _groups(n: int, seed: int = 0, signal: float = 2.0):
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(n):
        X = rng.normal(size=(20, len(FEATURES)))
        y = np.zeros(20)
        g = rng.integers(0, 20)
        y[g] = 1
        X[g, 0] += signal          # feature 0 is informative
        out.append((X, y))
    return out


def test_linear_ranker_learns_and_roundtrips(tmp_path):
    m = LinearRanker(epochs=300).fit(_groups(60))
    assert max(m.importance(), key=lambda k: abs(m.importance()[k])) == FEATURES[0]
    test = _groups(40, seed=1)
    top1 = np.mean([y[np.argmax(m.predict(X))] for X, y in test])
    assert top1 > 0.5
    m.save(tmp_path / "r")
    m2 = load(tmp_path / "r")
    X, _ = test[0]
    assert np.allclose(m.predict(X), m2.predict(X))


def test_empty_training_gives_neutral_model():
    m = LinearRanker().fit([])
    assert np.all(m.predict(np.ones((3, len(FEATURES)))) == 0)


def test_conformal_quantile_and_decisions():
    assert conformal.quantile([0.1, 0.2, 0.3, 0.4], 0.5) == 0.3
    assert conformal.quantile([0.1], 0.1) == 1.0          # too few points -> trivial (full) set
    cal = conformal.Calibration(alpha=0.2, threshold=0.6, temperature=1.0, max_set_size=3, n=10)
    assert cal.decide(np.array([5.0, 0.0, 0.0]))[0] == "READY"
    assert cal.decide(np.array([1.0, 1.0, -5.0]))[0] == "AMBIGUOUS"
    assert cal.decide(np.array([0.0] * 10))[0] == "NEEDS_INFO"
    assert cal.decide(np.array([]))[0] == "NEEDS_INFO"


def test_conformal_coverage_holds_on_held_out_data():
    m = LinearRanker(epochs=200).fit(_groups(80, seed=2, signal=1.5))
    cal_groups = [(m.predict(X), y) for X, y in _groups(200, seed=3, signal=1.5)]
    test_groups = [(m.predict(X), y) for X, y in _groups(300, seed=4, signal=1.5)]
    for alpha in (0.1, 0.3):
        cal = conformal.calibrate(cal_groups, alpha=alpha, max_set_size=3)
        ev = conformal.evaluate(cal, test_groups)
        assert ev["coverage"] >= 1 - alpha - 0.06
