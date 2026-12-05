"""Feature datasets, cross-validated training, promotion and conformal calibration (plan §6.1–6.2).

Datasets
    One row per labelled query: candidate files (Tier-0 search on the as-of index) with features and
    labels (1 = the file was actually changed). Stored as JSONL under bench/features/ so training
    and analysis do not re-run search.

Validation
    Grouped by repository (leave-one-repository-out): a query is always scored by a model that saw
    no query of its own repository. For a single organisation the same code runs with time-ordered
    folds (history items carry resolved_at).

Promotion
    A ranker is promoted only if its cross-validated MRR beats the rule order on the same candidates
    and Hit@5 is not worse. Otherwise the rule score stays in charge (plan §0.4 automatic switch).
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..eval.locate import AsOfIndexCache, EvalItem, aggregate, ItemResult, score
from ..index import snapshot as snap
from ..parse.languages import language_of
from ..text.tokenize import Tokenizer
from ..util import iso, new_id
from . import conformal
from .features import FEATURES, candidates
from .models import lgbm_available, make


@dataclass
class QueryData:
    item_id: str
    repo_key: str
    gold: list[str]
    paths: list[str]
    X: np.ndarray
    rule: np.ndarray
    language: str = "-"
    meta: dict = field(default_factory=dict)

    @property
    def y(self) -> np.ndarray:
        g = set(self.gold)
        return np.array([1.0 if p in g else 0.0 for p in self.paths])

    def to_json(self) -> str:
        return json.dumps({"item_id": self.item_id, "repo_key": self.repo_key, "gold": self.gold,
                           "paths": self.paths, "X": np.round(self.X, 5).tolist(), "rule": self.rule.tolist(),
                           "language": self.language, "meta": self.meta, "features": FEATURES},
                          ensure_ascii=False)

    @classmethod
    def from_json(cls, line: str) -> QueryData:
        d = json.loads(line)
        if d.get("features") != FEATURES:
            raise ValueError("feature dataset was built with a different feature set; rebuild it")
        X = np.array(d["X"], dtype=float).reshape(-1, len(FEATURES))
        return cls(d["item_id"], d["repo_key"], d["gold"], d["paths"], X, np.array(d["rule"], dtype=float),
                   d.get("language", "-"), d.get("meta", {}))


# ----------------------------------------------------------------------------- datasets

def features_dir(ws) -> Path:
    d = ws.paths.root / "bench" / "features"
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_dataset(ws, items: list[EvalItem], name: str, *, expansions_for=None, n_files: int | None = None,
                  log=print) -> list[QueryData]:
    """`expansions_for(item) -> dict` supplies lexicon expansions per item (None = no lexicon)."""
    tok = Tokenizer(list(ws.config.language_packs))
    cache = AsOfIndexCache(ws, log)
    n_files = n_files or ws.config.rank.candidates
    out: list[QueryData] = []
    path = features_dir(ws) / f"{name}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for i, it in enumerate(items, 1):
            try:
                conn = snap.open_readonly(cache.get(it.repo_key, it.mirror_path, it.commit))
                try:
                    exp = expansions_for(it) if expansions_for else None
                    cands = candidates(conn, it.query, it.repo_key, tok, n_files=n_files, expansions=exp)
                finally:
                    conn.close()
            except Exception as e:
                log(f"[warn] {it.item_id}: {e}")
                continue
            X = np.array([c.vector() for c in cands], dtype=float).reshape(-1, len(FEATURES))
            langs = sorted({language_of(p) or "-" for p in it.gold_files})
            qd = QueryData(it.item_id, it.repo_key, it.gold_files, [c.path for c in cands], X,
                           np.array([c.rule_score for c in cands]), langs[0] if langs else "-",
                           {"source": it.source, **{k: v for k, v in it.meta.items() if k in ("resolved_at",)}})
            out.append(qd)
            f.write(qd.to_json() + "\n")
            if i % 10 == 0:
                log(f"[{i}/{len(items)}] features …")
    return out


def load_dataset(ws, name: str) -> list[QueryData]:
    path = features_dir(ws) / f"{name}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"feature dataset '{name}' not built (ara rank features …)")
    return [QueryData.from_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ----------------------------------------------------------------------------- evaluation

def ranked_metrics(data: list[QueryData], scores: dict[str, np.ndarray] | None) -> dict:
    """Metrics of a ranking of each query's candidates (scores=None -> rule order)."""
    results = []
    for q in data:
        if scores is None:
            ranked = list(q.paths)
        else:
            s = scores[q.item_id]
            ranked = [q.paths[i] for i in np.argsort(-s, kind="stable")]
        m, first = score(ranked, set(q.gold))
        results.append(ItemResult(q.item_id, q.repo_key, len(q.gold), ranked[:20], first, m, [q.language]))
    return aggregate(results)


def folds_by_repo(data: list[QueryData]) -> list[str]:
    return sorted({q.repo_key for q in data})


MIN_REPO_FOLDS = 3
TIME_FOLDS = 5


def fold_of(data: list[QueryData]) -> dict[str, str]:
    """Fold id per query.

    - >= 3 repositories: leave-one-repository-out (strongest test of transfer).
    - otherwise (one organisation, one or two repositories): time-blocked k-fold — queries sorted by
      resolution time and cut into contiguous blocks, so a fold is a period, not a random sample.
    """
    repos = {q.repo_key for q in data}
    if len(repos) >= MIN_REPO_FOLDS:
        return {q.item_id: q.repo_key for q in data}
    ordered = sorted(data, key=lambda q: (q.meta.get("resolved_at") or "", q.item_id))
    k = max(1, min(TIME_FOLDS, len(ordered)))
    return {q.item_id: f"t{i * k // len(ordered)}" for i, q in enumerate(ordered)}


def cross_val_scores(kind: str, train: list[QueryData], test: list[QueryData] | None = None,
                     **params) -> dict[str, np.ndarray]:
    """Out-of-fold scores for `test` (default: `train`): a query is never scored by a model trained on
    its own fold (repository, or period when there are too few repositories)."""
    test = test if test is not None else train
    folds = fold_of(train)
    extra = [q for q in test if q.item_id not in folds]
    if extra:                    # test-only queries (e.g. a translated set): fold them on their own
        folds.update(fold_of(extra) if len({q.repo_key for q in train}) < MIN_REPO_FOLDS
                     else {q.item_id: q.repo_key for q in extra})
    out: dict[str, np.ndarray] = {}
    for fold in sorted({folds[q.item_id] for q in test}):
        held = {q.item_id for q in test if folds[q.item_id] == fold}
        held_repos = {q.repo_key for q in test if q.item_id in held} if fold in {q.repo_key for q in test} else set()
        tr = [(q.X, q.y) for q in train
              if folds[q.item_id] != fold and q.repo_key not in held_repos and q.item_id not in held and len(q.paths)]
        model = make(kind, **params).fit(tr)
        for q in test:
            if q.item_id in held:
                out[q.item_id] = model.predict(q.X) if len(q.paths) else np.array([])
    return out


def available_kinds(ws) -> list[str]:
    return [k for k in ws.config.rank.models if k != "lgbm" or lgbm_available()]


def compare(ws, train: list[QueryData], test: list[QueryData] | None = None) -> dict:
    test = test if test is not None else train
    report = {"rule": ranked_metrics(test, None)}
    for kind in available_kinds(ws):
        report[kind] = ranked_metrics(test, cross_val_scores(kind, train, test))
    return report


def ceiling(data: list[QueryData]) -> float:
    """Share of queries with at least one gold file among the candidates (upper bound of any reranker)."""
    return round(sum(1 for q in data if q.y.any()) / len(data), 4) if data else 0.0


# ----------------------------------------------------------------------------- conformal

def conformal_report(groups: list[tuple[np.ndarray, np.ndarray]], repos: list[str], *, alphas: list[float],
                     max_set_size: int, rounds: int = 50, seed: int = 0) -> dict:
    """Repeated repository-grouped split: half of the repositories calibrate, the other half test."""
    rng = random.Random(seed)
    uniq = sorted(set(repos))
    if len(uniq) < 2:          # single repository: split queries instead of repositories
        repos = [str(i) for i in range(len(groups))]
        uniq = sorted(set(repos))
    out = {}
    for alpha in alphas:
        acc = defaultdict(list)
        for _ in range(rounds):
            rng.shuffle(uniq)
            cal_repos = set(uniq[: len(uniq) // 2])
            cal = [g for g, r in zip(groups, repos) if r in cal_repos]
            tst = [g for g, r in zip(groups, repos) if r not in cal_repos]
            c = conformal.calibrate(cal, alpha=alpha, max_set_size=max_set_size)
            ev = conformal.evaluate(c, tst)
            acc["coverage"].append(ev["coverage"])
            acc["mean_set_size"].append(ev["mean_set_size"])
            for k, v in ev["decisions"].items():
                acc[k].append(v)
            if ev["ready_precision"] is not None:
                acc["ready_precision"].append(ev["ready_precision"])
        out[str(alpha)] = {k: round(float(np.mean(v)), 3) for k, v in acc.items()}
    return out


# ----------------------------------------------------------------------------- train + promote

def models_dir(ws) -> Path:
    d = ws.paths.root / "models" / "ranker"
    d.mkdir(parents=True, exist_ok=True)
    return d


def train_and_promote(ws, data: list[QueryData], dataset_ref: str, *, force: bool = False, log=print) -> dict:
    cfg = ws.config.rank
    kinds = available_kinds(ws)
    rule = ranked_metrics(data, None)
    cv = {}
    oof = {}
    for kind in kinds:
        oof[kind] = cross_val_scores(kind, data)
        cv[kind] = ranked_metrics(data, oof[kind])
        log(f"{kind}: MRR {cv[kind].get('mrr')}  Hit@5 {cv[kind].get('hit@5')}  (rule {rule.get('mrr')} / "
            f"{rule.get('hit@5')})")
    best = max(kinds, key=lambda k: (cv[k].get("mrr", 0), cv[k].get("hit@5", 0)))
    enough = len(data) >= cfg.min_examples
    better = cv[best].get("mrr", 0) > rule.get("mrr", 0) and cv[best].get("hit@5", 0) >= rule.get("hit@5", 0)
    status = "promoted" if better and (enough or force) else "rejected" if not better else "trained"

    model = make(best).fit([(q.X, q.y) for q in data if len(q.paths)])
    ranker_id = new_id("rnk")
    path = models_dir(ws) / ranker_id
    model.save(path)
    metrics = {"rule": rule, "cv": cv, "best": best, "ceiling": ceiling(data), "n_queries": len(data),
               "repos": len(folds_by_repo(data)), "enough_examples": enough,
               "validation": "leave-one-repository-out" if len(folds_by_repo(data)) >= MIN_REPO_FOLDS
               else f"time-blocked {TIME_FOLDS}-fold"}
    (path / "report.json").write_text(json.dumps(metrics, indent=1, ensure_ascii=False))

    cal_info = None
    if status == "promoted":
        ws.state.execute("UPDATE ranker_models SET status='retired' WHERE status='promoted'")
    ws.state.execute(
        "INSERT INTO ranker_models(ranker_id, model_type, dataset, status, n_train, metrics, feature_importance,"
        " path, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (ranker_id, best, dataset_ref, status, len(data), json.dumps(metrics, ensure_ascii=False),
         json.dumps(model.importance()), str(path), iso()))
    # Calibrate on out-of-fold scores (each query scored by a model that never saw its repository).
    groups = [(oof[best][q.item_id], q.y) for q in data]
    cal = conformal.calibrate(groups, alpha=cfg.calibration.alpha, max_set_size=cfg.calibration.max_set_size)
    folds = fold_of(data)
    held = conformal_report(groups, [folds[q.item_id] for q in data], alphas=[cfg.calibration.alpha],
                            max_set_size=cfg.calibration.max_set_size)[str(cfg.calibration.alpha)]
    cal_id = new_id("cal")
    ws.state.execute(
        "INSERT INTO calibrations(calibration_id, ranker_id, alpha, threshold, temperature, max_set_size,"
        " n_calibration, empirical_coverage, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (cal_id, ranker_id, cal.alpha, cal.threshold, cal.temperature, cal.max_set_size, cal.n,
         held.get("coverage"), iso()))
    cal_info = {"calibration_id": cal_id, "threshold": round(cal.threshold, 4), "temperature": cal.temperature,
                "held_out": held}
    return {"ranker_id": ranker_id, "status": status, "model": best, "metrics": metrics,
            "importance": model.importance(), "calibration": cal_info}


def active_ranker(ws):
    """(model, Calibration | None, ranker_row) of the promoted ranker, or None."""
    from .models import load

    if ws.config.rank.enabled == "off":
        return None
    row = ws.state.execute("SELECT * FROM ranker_models WHERE status='promoted' ORDER BY created_at DESC "
                           "LIMIT 1").fetchone()
    if row is None:
        return None
    model = load(Path(row["path"]))
    c = ws.state.execute("SELECT * FROM calibrations WHERE ranker_id=? ORDER BY created_at DESC LIMIT 1",
                         (row["ranker_id"],)).fetchone()
    cal = conformal.Calibration(alpha=c["alpha"], threshold=c["threshold"], temperature=c["temperature"],
                                max_set_size=c["max_set_size"], n=c["n_calibration"]) if c else None
    return model, cal, row
