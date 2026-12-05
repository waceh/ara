"""Requirement -> READY / AMBIGUOUS / NEEDS_INFO with a candidate set (plan §0.4, P0 §13 + C.5).

decision_method
- ltr_conformal: a promoted ranker with a calibration exists. The candidate set is the conformal set
  at 1 - alpha; its size decides (1 READY, 2..k AMBIGUOUS, otherwise NEEDS_INFO).
- rules        : no promoted ranker (D0-D1 or not enough history). Thresholds on the Tier-0 rule
  score: top >= ready.min_top_score and gap to the 2nd >= ready.min_gap_to_second -> READY,
  top < needs_info.max_top_score -> NEEDS_INFO, otherwise AMBIGUOUS.

Repositories are chosen first (lead repositories = those whose best files score within half of the
best repository), then files are ranked inside each lead repository, so "it could be done in A or B"
surfaces as an AMBIGUOUS set spanning repositories.

Not yet here (later phases): requirement decomposition / TOO_BROAD (needs the language layer, P5),
persistence into the lineage tables (P7).
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field

import numpy as np

from ..lexicon.lexicon import load_for_workspace
from ..retrieve.search import SearchFilters, search
from ..text.tokenize import Tokenizer
from . import conformal
from .features import FEATURES, LOCATE_KINDS, candidates
from .models import LinearRanker
from .train import active_ranker

RULE_DEFAULTS = {"ready_min_top": 55.0, "ready_min_gap": 8.0, "needs_info_max_top": 45.0, "max_set_size": 3}


@dataclass
class TriageCandidate:
    repo_key: str
    path: str
    score: float
    rule_score: float
    top_features: dict = field(default_factory=dict)


@dataclass
class TriageResult:
    status: str
    reasons: list[str]
    decision_method: str
    confidence_level: float | None
    ranker_id: str | None
    calibration_id: str | None
    lead_repos: list[str]
    candidate_set: list[TriageCandidate]
    ranked: list[TriageCandidate]
    expansions: dict

    def to_dict(self) -> dict:
        d = asdict(self)
        d["set_size"] = len(self.candidate_set)
        return d


def lead_repos(conn: sqlite3.Connection, query: str, tok: Tokenizer, expansions: dict, *,
               repo_keys: list[str] | None = None, max_repos: int = 3) -> tuple[list[str], tuple[float, float]]:
    """Lead repositories and the query-wide (best rule score, best bm25) used to normalise features."""
    hits = search(conn, query, tokenizer=tok, limit=150, expansions=expansions,
                  filters=SearchFilters(repo_keys=repo_keys or [], origins=["code"], kinds=list(LOCATE_KINDS),
                                        include_tests=False))
    best_file: dict[tuple[str, str], float] = {}
    for h in hits:
        if h.repo_key and h.path:
            k = (h.repo_key, h.path)
            best_file[k] = max(best_file.get(k, 0.0), h.score)
    per_repo: dict[str, list[float]] = defaultdict(list)
    for (repo, _), s in best_file.items():
        per_repo[repo].append(s)
    scored = sorted(((sum(sorted(v, reverse=True)[:3]), r) for r, v in per_repo.items()), reverse=True)
    if not scored:
        return [], (1.0, 1.0)
    top = scored[0][0]
    norm = (max(h.score for h in hits), max(h.signals.get("bm25", 0.0) for h in hits))
    return [r for s, r in scored[:max_repos] if s >= 0.5 * top], norm


def _contributions(model, x: np.ndarray) -> dict:
    if not isinstance(model, LinearRanker):
        return {}
    z = (x - model.mean) / model.std * model.w
    idx = np.argsort(-z)[:3]
    return {FEATURES[i]: round(float(z[i]), 3) for i in idx if z[i] > 0}


def triage(ws, conn: sqlite3.Connection, requirement: str, *, repo_keys: list[str] | None = None,
           n_files: int | None = None) -> TriageResult:
    tok = Tokenizer(list(ws.config.language_packs))
    lex = load_for_workspace(ws, tok)
    expansions = lex.expansions(requirement)
    repos, norm = lead_repos(conn, requirement, tok, expansions, repo_keys=repo_keys)
    if not repos:
        return TriageResult("NEEDS_INFO", ["UNDERSPECIFIED", "NO_EVIDENCE"], "rules", None, None, None, [], [], [],
                            expansions)

    ranker = active_ranker(ws)
    cands: list[TriageCandidate] = []
    scores: list[float] = []
    for repo in repos:
        cs = candidates(conn, requirement, repo, tok, n_files=n_files or ws.config.rank.candidates,
                        expansions=expansions, norm=norm if len(repos) > 1 else None)
        if not cs:
            continue
        X = np.array([c.vector() for c in cs])
        s = ranker[0].predict(X) if ranker else np.array([c.rule_score for c in cs])
        for c, sc, x in zip(cs, s, X):
            cands.append(TriageCandidate(repo, c.path, round(float(sc), 4), round(c.rule_score, 2),
                                         _contributions(ranker[0], x) if ranker else {}))
            scores.append(float(sc))
    order = np.argsort(-np.array(scores), kind="stable")
    ranked = [cands[i] for i in order]
    s_sorted = np.array([scores[i] for i in order])

    if ranker and ranker[1] is not None:
        model, cal, row = ranker
        status, idx = cal.decide(s_sorted)
        cset = [ranked[i] for i in idx]
        reasons = [] if status == "READY" else (
            ["CANDIDATES_CLOSE"] if status == "AMBIGUOUS" else
            ["UNDERSPECIFIED", "SET_TOO_LARGE" if len(idx) > cal.max_set_size else "NO_CONFIDENT_CANDIDATE"])
        if status == "AMBIGUOUS" and len({c.repo_key for c in cset}) > 1:
            reasons.append("MULTIPLE_REPOSITORIES")
        cal_id = ws.state.execute("SELECT calibration_id FROM calibrations WHERE ranker_id=? ORDER BY created_at "
                                  "DESC LIMIT 1", (row["ranker_id"],)).fetchone()[0]
        return TriageResult(status, reasons, "ltr_conformal", round(1 - cal.alpha, 3), row["ranker_id"], cal_id,
                            repos, cset, ranked[:20], expansions)

    # rules (D0-D1, or no calibrated ranker yet)
    cfg = {**RULE_DEFAULTS, **{k: v for k, v in (ws.config.triage or {}).items() if k in RULE_DEFAULTS}}
    top = ranked[0].rule_score if ranked else 0.0
    second = ranked[1].rule_score if len(ranked) > 1 else 0.0
    if top < cfg["needs_info_max_top"]:
        status, reasons, cset = "NEEDS_INFO", ["UNDERSPECIFIED", "WEAK_EVIDENCE"], ranked[:cfg["max_set_size"]]
    elif top >= cfg["ready_min_top"] and top - second >= cfg["ready_min_gap"]:
        status, reasons, cset = "READY", [], ranked[:1]
    else:
        close = [c for c in ranked if top - c.rule_score < cfg["ready_min_gap"]][:cfg["max_set_size"]]
        cset = close if len(close) > 1 else ranked[:2]
        status = "AMBIGUOUS"
        reasons = ["CLOSE_SCORES" if top - second < cfg["ready_min_gap"] else "MID_SCORE"]
        if len({c.repo_key for c in cset}) > 1:
            reasons.append("MULTIPLE_REPOSITORIES")
    return TriageResult(status, reasons, "rules", None, None, None, repos, cset, ranked[:20], expansions)
