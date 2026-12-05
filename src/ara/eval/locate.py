"""Localization evaluation: "given a requirement, are the files that were actually changed ranked high?"

Items come from two places:
- the workspace's own history (tickets linked to landed commits), and
- external benchmarks (SWE-bench style: problem statement + gold patch), see ara.bench.

Modes
- as-of   (default): the repository is indexed at the commit right before the change
                     (merge_parent_sha / base_commit), so the answer is not in the index. No leakage.
- current          : search the active snapshot. Fast but leaky (the change is already in the code);
                     useful only for smoke tests.

Metrics are file-level: Hit@k (any gold file in top k), Recall@k, MRR, nDCG@k.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path

from ..config.models import GitSource
from ..connectors.base import RepoRecord
from ..index import snapshot as snap
from ..index.builder import SnapshotBuilder
from ..parse.languages import classify, language_of
from ..retrieve.search import SearchFilters, search
from ..text.tokenize import Tokenizer
from ..util import flatten_key, iso, new_id, utcnow

KS = (1, 5, 10)
ASOF_VERSION = 2          # bump when as-of snapshots need different content (v2: + history signals)
GOLD_KINDS = {"source", "config"}
MAX_QUERY_CHARS = 4000


@dataclass
class EvalItem:
    item_id: str
    query: str
    repo_key: str
    mirror_path: Path
    commit: str                       # tree to search ("as of" point)
    gold_files: list[str]
    source: str                       # ticket | bench
    meta: dict = field(default_factory=dict)


@dataclass
class ItemResult:
    item_id: str
    repo_key: str
    n_gold: int
    ranked: list[str]
    first_hit_rank: int | None
    metrics: dict
    languages: list[str]
    error: str | None = None


def gold_filter(paths: list[str]) -> list[str]:
    return sorted({p for p in paths if classify(p) in GOLD_KINDS})


# ----------------------------------------------------------------------------- metrics

def score(ranked: list[str], gold: set[str]) -> tuple[dict, int | None]:
    m: dict[str, float] = {}
    first = next((i + 1 for i, p in enumerate(ranked) if p in gold), None)
    for k in KS:
        top = ranked[:k]
        hits = [p for p in top if p in gold]
        m[f"hit@{k}"] = 1.0 if hits else 0.0
        m[f"recall@{k}"] = len(hits) / len(gold) if gold else 0.0
        dcg = sum(1 / math.log2(i + 2) for i, p in enumerate(top) if p in gold)
        idcg = sum(1 / math.log2(i + 2) for i in range(min(k, len(gold))))
        m[f"ndcg@{k}"] = dcg / idcg if idcg else 0.0
    m["mrr"] = 1 / first if first else 0.0
    return m, first


def aggregate(results: list[ItemResult]) -> dict:
    ok = [r for r in results if r.error is None]
    out: dict = {"n": len(ok), "errors": len(results) - len(ok)}
    if not ok:
        return out
    keys = ok[0].metrics.keys()
    out.update({k: round(sum(r.metrics[k] for r in ok) / len(ok), 4) for k in keys})
    by_lang: dict[str, list[ItemResult]] = defaultdict(list)
    for r in ok:
        by_lang[r.languages[0] if r.languages else "-"].append(r)
    out["by_language"] = {
        lang: {"n": len(rs), "hit@5": round(sum(r.metrics["hit@5"] for r in rs) / len(rs), 4),
               "recall@10": round(sum(r.metrics["recall@10"] for r in rs) / len(rs), 4)}
        for lang, rs in sorted(by_lang.items(), key=lambda kv: -len(kv[1]))}
    return out


# ----------------------------------------------------------------------------- as-of indexes

class AsOfIndexCache:
    """Snapshot DBs of a single repository at a given commit, cached under bench/asof/.

    History signals (file history, co-change) are included and only cover commits up to that
    commit, so they are as leakage-free as the code itself."""

    def __init__(self, ws, log=print):
        self.ws = ws
        self.log = log
        self.dir = ws.paths.root / "bench" / "asof"
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, repo_key: str, commit: str) -> Path:
        return self.dir / f"{flatten_key(repo_key)}@{commit[:12]}.v{ASOF_VERSION}.sqlite"

    def get(self, repo_key: str, mirror: Path, commit: str, source: GitSource | None = None) -> Path:
        target = self.path(repo_key, commit)
        if target.exists():
            return target
        tmp = target.with_suffix(".sqlite.building")
        conn = snap.create_empty(tmp)
        try:
            src = source or GitSource(id="asof", type="git", url=repo_key)
            builder = SnapshotBuilder(conn, self.ws.config, self.ws.git, self.log, with_history=True)
            conn.execute("BEGIN")
            rec = RepoRecord(source_id=src.id, external_id=repo_key, uri=repo_key, updated_at=utcnow(),
                             repo_key=repo_key, clone_url=repo_key, default_branch="(as-of)",
                             head_commit=commit, mirror_path=mirror)
            builder.index_repo(rec, src)
            builder.finalize_meta(f"asof_{commit[:12]}", None)
            conn.execute("COMMIT")
        except Exception:
            conn.close()
            tmp.unlink(missing_ok=True)
            raise
        conn.close()
        os.replace(tmp, target)
        return target


# ----------------------------------------------------------------------------- items from history

def items_from_history(ws, index: sqlite3.Connection, *, min_confidence: float = 0.8,
                       recent_days: int | None = None, limit: int | None = None) -> list[EvalItem]:
    rows = index.execute("""
        SELECT t.ticket_id, t.key, t.summary, t.resolved_at, tc.repo_key, tc.sha, c.author_time, c.merge_parent_sha,
               (SELECT body FROM chunks WHERE ticket_id = t.ticket_id LIMIT 1) AS body
        FROM tickets t
        JOIN ticket_commits tc ON tc.ticket_id = t.ticket_id AND tc.confidence >= ?
        JOIN commits c ON c.repo_key = tc.repo_key AND c.sha = tc.sha
        ORDER BY c.author_time""", (min_confidence,)).fetchall()
    by_ticket: dict[int, list] = defaultdict(list)
    for r in rows:
        by_ticket[r["ticket_id"]].append(r)
    cutoff = iso(utcnow() - timedelta(days=recent_days)) if recent_days else None
    items: list[EvalItem] = []
    for tid, rs in by_ticket.items():
        repos = {r["repo_key"] for r in rs}
        if len(repos) != 1:
            continue  # multi-repository tickets: repo-level evaluation comes with the ranker (P3)
        repo_key = rs[0]["repo_key"]
        earliest = min(rs, key=lambda r: r["author_time"])
        if not earliest["merge_parent_sha"]:
            continue
        if cutoff and earliest["author_time"] < cutoff:
            continue
        shas = sorted({r["sha"] for r in rs})
        q = ",".join("?" * len(shas))
        changed = [p for (p,) in index.execute(
            f"SELECT DISTINCT path FROM commit_files WHERE repo_key=? AND sha IN ({q}) AND status IN ('M','D')",
            (repo_key, *shas))]
        gold = gold_filter(changed)
        if not gold:
            continue
        query = (rs[0]["body"] or rs[0]["summary"] or "")[:MAX_QUERY_CHARS]
        if not query.strip():
            continue
        items.append(EvalItem(item_id=rs[0]["key"], query=query, repo_key=repo_key,
                              mirror_path=ws.paths.git_mirror(repo_key), commit=earliest["merge_parent_sha"],
                              gold_files=gold, source="ticket",
                              meta={"commits": shas, "resolved_at": rs[0]["resolved_at"]}))
    items.sort(key=lambda it: it.meta.get("resolved_at") or "")
    return items[-limit:] if limit else items


# ----------------------------------------------------------------------------- run

def rank_files(conn: sqlite3.Connection, item: EvalItem, tok: Tokenizer, depth: int = 100) -> list[str]:
    hits = search(conn, item.query, tokenizer=tok, limit=depth,
                  filters=SearchFilters(repo_keys=[item.repo_key], origins=["code"], kinds=sorted(GOLD_KINDS),
                                        include_tests=False))
    ranked: list[str] = []
    for h in hits:
        if h.path and h.path not in ranked:
            ranked.append(h.path)
    return ranked


def evaluate(ws, items: list[EvalItem], *, mode: str = "as-of", log=print,
             sources_by_repo: dict[str, GitSource] | None = None) -> tuple[dict, list[ItemResult]]:
    tok = Tokenizer(list(ws.config.language_packs))
    cache = AsOfIndexCache(ws, log)
    results: list[ItemResult] = []
    current = snap.open_readonly(snap.active_path(ws.paths)) if mode == "current" else None
    for i, item in enumerate(items, 1):
        langs = sorted({language_of(p) or "-" for p in item.gold_files})
        try:
            if mode == "current":
                conn = current
            else:
                log(f"[{i}/{len(items)}] {item.item_id}: indexing {item.repo_key}@{item.commit[:10]} (as-of) …")
                conn = snap.open_readonly(cache.get(item.repo_key, item.mirror_path, item.commit,
                                                    (sources_by_repo or {}).get(item.repo_key)))
            try:
                ranked = rank_files(conn, item, tok)
            finally:
                if conn is not current:
                    conn.close()
            metrics, first = score(ranked, set(item.gold_files))
            results.append(ItemResult(item.item_id, item.repo_key, len(item.gold_files), ranked[:20], first,
                                      metrics, langs))
        except Exception as e:
            log(f"[warn] {item.item_id}: {e}")
            results.append(ItemResult(item.item_id, item.repo_key, len(item.gold_files), [], None, {}, langs,
                                      error=str(e)))
    if current is not None:
        current.close()
    return aggregate(results), results


def save_run(ws, target: str, mode: str, summary: dict, results: list[ItemResult], items: list[EvalItem]) -> str:
    eval_id = new_id("evl")
    out_dir = ws.paths.root / "bench" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    gold = {it.item_id: it.gold_files for it in items}
    with (out_dir / f"{eval_id}.jsonl").open("w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps({**asdict(r), "gold": gold.get(r.item_id, [])}, ensure_ascii=False) + "\n")
    ws.state.execute("INSERT INTO eval_runs(eval_id, target, snapshot_id, holdout_ref, metrics, created_at) "
                     "VALUES (?,?,?,?,?,?)",
                     (eval_id, target, snap.active_snapshot_id(ws.paths) or "-", f"{mode}:{len(items)} items",
                      json.dumps(summary, ensure_ascii=False), iso()))
    return eval_id
