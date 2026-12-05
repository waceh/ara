"""Candidate generation + per-file features for the learned ranker (plan §6.1).

Candidates are the files reached by the Tier-0 search (rule score), aggregated from chunk hits.
Every feature is computed from the index snapshot the query is run against, so as-of evaluation
stays leakage-free (history signals of an as-of index only contain commits before that point).

Features are per (query, file) and mostly normalised within the query so a model trained on one
repository transfers to another.
"""

from __future__ import annotations

import math
import posixpath
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from ..retrieve.search import SearchFilters, search
from ..text.tokenize import Tokenizer

# What a code change can be located in. Documentation in the repository (README, CHANGELOG, docs site)
# stays searchable for Q&A but is not a localization candidate (it is not a gold kind either).
LOCATE_KINDS = ("source", "config")

FEATURES = [
    "rule_norm",          # best chunk rule score / best in query
    "rule_top3_norm",     # sum of the file's 3 best chunk scores / best in query
    "rule_rank_inv",      # 1 / rank of the file in rule order
    "n_hits_log",         # chunk hits in the file (log1p)
    "bm25_norm",          # best chunk bm25 / best bm25 in query
    "coverage_max",       # best chunk term coverage
    "coverage_file",      # term coverage of the file's hit chunks + path, union
    "path_hits",          # query terms present in path sub-tokens
    "path_hits_frac",
    "stem_mention",       # the file's base name (identifier) occurs in the query
    "symbol_mentions",    # symbols defined in the file whose names occur in the query (len >= 4)
    "lexicon_hits",       # groups matched only through lexicon expansion (best chunk)
    "is_core",            # any hit chunk is a complex method
    "boilerplate_share",
    "is_config",
    "file_chunks_log",    # size of the file in chunks
    "change_log",         # commits touching the file in the history window
    "change_90d_log",
    "recency",            # 1 / (1 + days since last change, relative to the newest change in repo)
    "cochange_top",       # sum of co-change confidence from the top-5 rule files
    "call_top",           # call edges between this file and the top-5 rule files
    "dir_share_top10",    # share of the top-10 rule files in the same directory
    "depth",              # path depth
]


@dataclass
class Candidate:
    path: str
    features: dict[str, float]
    rule_score: float
    label: int = 0
    signals: dict = field(default_factory=dict)

    def vector(self) -> list[float]:
        return [float(self.features.get(f, 0.0)) for f in FEATURES]


def _log1p(x: float | int | None) -> float:
    return math.log1p(x or 0)


def _stem(path: str) -> str:
    base = posixpath.basename(path)
    return base.split(".", 1)[0].lower()


def candidates(conn: sqlite3.Connection, query: str, repo_key: str, tok: Tokenizer, *,
               n_files: int = 50, expansions: dict[str, list[str]] | None = None,
               chunk_depth: int = 300, norm: tuple[float, float] | None = None) -> list[Candidate]:
    """`norm` = (best rule score, best bm25) of the whole query across repositories. Pass it when
    candidates of several repositories are merged, so a weak repository's best file is not scored as
    if it were the best match overall."""
    hits = search(conn, query, tokenizer=tok, limit=chunk_depth, expansions=expansions,
                  filters=SearchFilters(repo_keys=[repo_key], origins=["code"], kinds=list(LOCATE_KINDS),
                                        include_tests=False))
    if not hits:
        return []
    terms = tok.query_terms(query)
    expansions = expansions or {}
    groups = [[t, *expansions.get(t, [])] for t in terms]
    term_set = set(terms)

    by_file: dict[str, list] = defaultdict(list)
    order: list[str] = []
    for h in hits:
        if not h.path:
            continue
        if h.path not in by_file:
            order.append(h.path)
        by_file[h.path].append(h)
    order = order[:n_files]
    best_rule = max(h.score for h in hits) or 1.0
    best_bm25 = max(h.signals.get("bm25", 0.0) for h in hits) or 1.0
    if norm:
        best_rule, best_bm25 = max(best_rule, norm[0]), max(best_bm25, norm[1])

    q = ",".join("?" * len(order))
    file_rows = {r["path"]: r for r in conn.execute(
        f"SELECT file_id, path, kind FROM files WHERE repo_key=? AND path IN ({q})", (repo_key, *order))}
    file_ids = {p: r["file_id"] for p, r in file_rows.items()}
    id_to_path = {v: k for k, v in file_ids.items()}
    fq = ",".join("?" * len(file_ids)) or "NULL"
    n_chunks = dict(conn.execute(
        f"SELECT file_id, count(*) FROM chunks WHERE file_id IN ({fq}) GROUP BY file_id", list(file_ids.values())))
    sym_names: dict[int, list[str]] = defaultdict(list)
    for fid, name in conn.execute(f"SELECT file_id, name FROM symbols WHERE file_id IN ({fq})",
                                  list(file_ids.values())):
        sym_names[fid].append(name)

    hist = {r[0]: r for r in conn.execute(
        f"SELECT path, change_count, change_count_90d, last_changed_at FROM file_history "
        f"WHERE repo_key=? AND path IN ({q})", (repo_key, *order))}
    newest = conn.execute("SELECT max(last_changed_at) FROM file_history WHERE repo_key=?",
                          (repo_key,)).fetchone()[0]
    newest_dt = datetime.fromisoformat(newest) if newest else None

    top5 = order[:5]
    cochange: dict[str, float] = defaultdict(float)
    if len(order) > 1:
        t5 = ",".join("?" * len(top5))
        for a, b, cab, cba in conn.execute(
                f"SELECT path_a, path_b, confidence_ab, confidence_ba FROM cochange WHERE repo_a=? AND repo_b=? "
                f"AND ((path_a IN ({t5}) AND path_b IN ({q})) OR (path_b IN ({t5}) AND path_a IN ({q})))",
                (repo_key, repo_key, *top5, *order, *top5, *order)):
            if a in top5 and b != a:
                cochange[b] += cab
            if b in top5 and a != b:
                cochange[a] += cba
    calls: dict[str, int] = defaultdict(int)
    top_ids = [file_ids[p] for p in top5 if p in file_ids]
    if top_ids and file_ids:
        tq = ",".join("?" * len(top_ids))
        for fa, fb in conn.execute(
                f"SELECT sa.file_id, sb.file_id FROM calls c JOIN symbols sa ON sa.symbol_id=c.caller_symbol_id "
                f"JOIN symbols sb ON sb.symbol_id=c.callee_symbol_id "
                f"WHERE c.callee_symbol_id IS NOT NULL AND sa.file_id != sb.file_id AND "
                f"((sa.file_id IN ({tq}) AND sb.file_id IN ({fq})) OR (sb.file_id IN ({tq}) AND sa.file_id IN ({fq})))",
                (*top_ids, *file_ids.values(), *top_ids, *file_ids.values())):
            if fa in top_ids and fb in id_to_path:
                calls[id_to_path[fb]] += 1
            if fb in top_ids and fa in id_to_path:
                calls[id_to_path[fa]] += 1
    top10_dirs = [posixpath.dirname(p) for p in order[:10]]

    out: list[Candidate] = []
    for rank, path in enumerate(order, 1):
        hs = by_file[path]
        scores = sorted((h.score for h in hs), reverse=True)
        path_tokens = set(tok.tokens(path.replace("/", " ").replace(".", " ")))
        file_tokens = set(path_tokens)
        for h in hs:
            file_tokens.update(tok.tokens(" ".join(filter(None, [h.snippet, h.symbol]))))
        covered = sum(1 for g in groups if any(m in file_tokens for m in g))
        fid = file_ids.get(path)
        names = {n.lower() for n in sym_names.get(fid, []) if len(n) >= 4}
        h_row = hist.get(path)
        recency = 0.0
        if h_row and h_row[3] and newest_dt:
            days = max(0.0, (newest_dt - datetime.fromisoformat(h_row[3])).total_seconds() / 86400)
            recency = 1.0 / (1.0 + days / 30.0)
        path_hits = len(term_set & path_tokens)
        d = posixpath.dirname(path)
        f = {
            "rule_norm": scores[0] / best_rule,
            "rule_top3_norm": sum(scores[:3]) / best_rule,
            "rule_rank_inv": 1.0 / rank,
            "n_hits_log": _log1p(len(hs)),
            "bm25_norm": max(h.signals.get("bm25", 0.0) for h in hs) / best_bm25,
            "coverage_max": max(h.signals.get("coverage", 0.0) for h in hs),
            "coverage_file": covered / len(groups) if groups else 0.0,
            "path_hits": float(path_hits),
            "path_hits_frac": path_hits / len(term_set) if term_set else 0.0,
            "stem_mention": 1.0 if _stem(path) in term_set and len(_stem(path)) >= 3 else 0.0,
            "symbol_mentions": _log1p(len(names & term_set)),
            "lexicon_hits": float(max(h.signals.get("lexicon", 0) for h in hs)),
            "is_core": 1.0 if any(h.signals.get("is_core") for h in hs) else 0.0,
            "boilerplate_share": sum(1 for h in hs if h.signals.get("is_boilerplate")) / len(hs),
            "is_config": 1.0 if (file_rows.get(path) and file_rows[path]["kind"] == "config") else 0.0,
            "file_chunks_log": _log1p(n_chunks.get(fid, 0)),
            "change_log": _log1p(h_row[1]) if h_row else 0.0,
            "change_90d_log": _log1p(h_row[2]) if h_row else 0.0,
            "recency": recency,
            "cochange_top": cochange.get(path, 0.0),
            "call_top": _log1p(calls.get(path, 0)),
            "dir_share_top10": sum(1 for x in top10_dirs if x == d) / len(top10_dirs),
            "depth": float(path.count("/")),
        }
        out.append(Candidate(path=path, features=f, rule_score=scores[0]))
    return out
