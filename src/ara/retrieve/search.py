"""Tier 0 search over the active snapshot (no LLM).

Scoring (P1, provisional — full triage scoring lands in P6):
    relevance  = 40 * bm25 / best_bm25_in_pool          (bm25 column weights 3.0 / 2.0 / 1.0)
    coverage   = 30 * share of distinct query terms present in the chunk
    core bonus = +8 for methods with CCN >= core_ccn
    boilerplate (DTO, trivial accessor) -> total capped at 12
    test files x0.5, generated files excluded
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field

from ..text.tokenize import Tokenizer, fts_match_expr

BOILERPLATE_CAP = 12.0
CORE_BONUS = 8.0


@dataclass
class SearchFilters:
    repo_keys: list[str] = field(default_factory=list)
    origins: list[str] = field(default_factory=list)       # code | document | vault | ticket
    kinds: list[str] = field(default_factory=list)         # source | test | config | doc
    include_tests: bool = True


@dataclass
class Hit:
    evidence_id: str
    chunk_id: int
    origin: str
    score: float
    repo_key: str | None
    path: str | None
    title: str | None
    uri: str | None
    symbol: str | None
    symbol_kind: str | None
    start_line: int | None
    end_line: int | None
    heading: str | None
    snippet: str
    hash: str
    signals: dict

    def to_dict(self) -> dict:
        return asdict(self)


def _snippet(body: str, terms: set[str], tok: Tokenizer, max_lines: int = 40) -> str:
    lines = body.split("\n")
    if len(lines) <= max_lines:
        return body
    best, best_i = -1, 0
    for i, line in enumerate(lines):
        n = len(terms.intersection(tok.tokens(line)))
        if n > best:
            best, best_i = n, i
    start = max(0, min(best_i - max_lines // 3, len(lines) - max_lines))
    return "\n".join(lines[start:start + max_lines])


def search(conn: sqlite3.Connection, query: str, *, tokenizer: Tokenizer, limit: int = 10,
           filters: SearchFilters | None = None, expansions: dict[str, list[str]] | None = None) -> list[Hit]:
    """`expansions` maps a query term to code-vocabulary alternatives (lexicon). A term counts as
    covered when it or any of its alternatives occurs; alternatives also feed the BM25 pool."""
    filters = filters or SearchFilters()
    terms = tokenizer.query_terms(query)
    expansions = expansions or {}
    groups = [[t, *[e for e in expansions.get(t, []) if e != t]] for t in terms]
    all_terms = list(dict.fromkeys(m for g in groups for m in g))
    expr = fts_match_expr(all_terms)
    if not expr:
        return []
    pool = max(100, limit * 15)
    rows = conn.execute(
        "SELECT rowid, bm25(search_fts, 3.0, 2.0, 1.0) AS r FROM search_fts WHERE search_fts MATCH ? "
        "ORDER BY r LIMIT ?", (expr, pool)).fetchall()
    if not rows:
        return []
    raw = {r[0]: -r[1] for r in rows}
    ids = list(raw)
    q = ",".join("?" * len(ids))
    details = conn.execute(f"""
        SELECT c.chunk_id, c.origin, c.start_line, c.end_line, c.heading, c.body, c.normalized_body_hash,
               c.vault_path, c.symbol_id,
               f.repo_key, f.path, f.kind AS file_kind,
               s.qualified_name, s.kind AS symbol_kind, s.ccn, s.is_core, s.is_boilerplate,
               d.title AS doc_title, d.uri AS doc_uri, d.source_id AS doc_source,
               t.key AS ticket_key, t.uri AS ticket_uri
        FROM chunks c
        LEFT JOIN files f ON f.file_id = c.file_id
        LEFT JOIN symbols s ON s.symbol_id = c.symbol_id
        LEFT JOIN documents d ON d.document_id = c.document_id
        LEFT JOIN tickets t ON t.ticket_id = c.ticket_id
        WHERE c.chunk_id IN ({q})""", ids).fetchall()

    best = max(raw.values()) or 1.0
    term_set = set(all_terms)
    scored: list[tuple[float, sqlite3.Row, dict]] = []
    for row in details:
        origin = row["origin"]
        if filters.origins and origin not in filters.origins:
            continue
        if filters.repo_keys and row["repo_key"] not in filters.repo_keys:
            continue
        file_kind = row["file_kind"]
        if filters.kinds and file_kind not in filters.kinds and origin == "code":
            continue
        if file_kind == "generated" or (file_kind == "test" and not filters.include_tests):
            continue
        chunk_tokens = set(tokenizer.tokens(" ".join(filter(None, [
            row["body"], row["path"], row["qualified_name"], row["heading"], row["doc_title"]]))))
        covered = via_lexicon = 0
        for g in groups:
            if g[0] in chunk_tokens:
                covered += 1
            elif any(m in chunk_tokens for m in g[1:]):
                covered += 1
                via_lexicon += 1
        coverage = covered / len(groups)
        relevance = 40.0 * raw[row["chunk_id"]] / best
        score = relevance + 30.0 * coverage
        signals = {"bm25": round(raw[row["chunk_id"]], 3), "coverage": round(coverage, 2)}
        if via_lexicon:
            signals["lexicon"] = via_lexicon
        if row["is_core"]:
            score += CORE_BONUS
            signals["is_core"] = True
        if row["is_boilerplate"]:
            score = min(score, BOILERPLATE_CAP)
            signals["is_boilerplate"] = True
        if file_kind == "test":
            score *= 0.5
            signals["test"] = True
        if row["ccn"] is not None:
            signals["ccn"] = row["ccn"]
        scored.append((score, row, signals))

    scored.sort(key=lambda x: x[0], reverse=True)
    hits: list[Hit] = []
    seen: set[tuple] = set()
    for score, row, signals in scored:
        key = (row["repo_key"], row["path"], row["symbol_id"]) if row["origin"] == "code" and row["symbol_id"] \
            else ("chunk", row["chunk_id"])
        if key in seen:
            continue
        seen.add(key)
        if row["origin"] == "vault":
            title, uri = row["heading"], f"vault/{row['vault_path']}"
        elif row["origin"] == "document":
            title, uri = row["doc_title"], row["doc_uri"]
        elif row["origin"] == "ticket":
            title, uri = f"{row['ticket_key']}: {row['heading']}", row["ticket_uri"]
        else:
            title, uri = None, None
        hits.append(Hit(
            evidence_id=f"e{len(hits) + 1}", chunk_id=row["chunk_id"], origin=row["origin"],
            score=round(score, 2), repo_key=row["repo_key"], path=row["path"] or row["vault_path"],
            title=title, uri=uri, symbol=row["qualified_name"], symbol_kind=row["symbol_kind"],
            start_line=row["start_line"], end_line=row["end_line"], heading=row["heading"],
            snippet=_snippet(row["body"], term_set, tokenizer), hash=row["normalized_body_hash"],
            signals=signals))
        if len(hits) >= limit:
            break
    return hits


def index_summary(conn: sqlite3.Connection) -> dict:
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    meta = {k: v for k, v in conn.execute("SELECT key, value FROM meta WHERE key NOT LIKE 'source_digest:%'")}
    return {
        "snapshot_id": meta.get("snapshot_id"),
        "built_at": meta.get("built_at"),
        "repos": one("SELECT count(*) FROM repos"),
        "files": one("SELECT count(*) FROM files"),
        "symbols": one("SELECT count(*) FROM symbols"),
        "chunks": one("SELECT count(*) FROM chunks"),
        "calls": one("SELECT count(*) FROM calls"),
        "http_edges": one("SELECT count(*) FROM calls WHERE kind='http'"),
        "documents": one("SELECT count(*) FROM documents"),
        "tickets": one("SELECT count(*) FROM tickets"),
        "ticket_commit_links": one("SELECT count(*) FROM ticket_commits"),
        "linked_tickets": one("SELECT count(DISTINCT ticket_id) FROM ticket_commits WHERE confidence >= 0.8"),
        "commits": one("SELECT count(*) FROM commits"),
        "cochange_pairs": one("SELECT count(*) FROM cochange"),
        "vault_chunks": one("SELECT count(*) FROM chunks WHERE origin='vault'"),
        "languages": {r[0] or "-": r[1] for r in conn.execute(
            "SELECT language, count(*) FROM files GROUP BY language ORDER BY 2 DESC")},
        "repos_detail": [dict(r) for r in conn.execute(
            "SELECT repo_key, source_id, default_branch, substr(commit_sha,1,10) AS commit_sha, layer FROM repos")],
        "language_packs": json.loads(meta.get("language_packs", "[]")),
    }


def data_level(summary: dict) -> str:
    """D0..D3 (plan §5.4). D3 requires enough linked tickets; threshold refined in P5."""
    if summary.get("linked_tickets", 0) >= 200:
        return "D3"
    if summary.get("linked_tickets", 0) > 0:
        return "D2"
    if summary.get("documents", 0) > 0:
        return "D1"
    return "D0"
