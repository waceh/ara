"""Core read tools shared by every channel (plan §0.6): `ara ask`'s agent loop, the MCP server and
the gateway's context injection all call these functions — there is no channel-specific retrieval.

Every piece of text handed to a model is registered in an EvidenceSet and gets a stable id
(e1, e2 …). Answers cite these ids; citations of ids that were never handed out are rejected.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field

from ..index import snapshot as snap
from ..lexicon.lexicon import load_for_workspace
from ..retrieve.search import Hit, SearchFilters, search
from ..text.tokenize import Tokenizer


def approx_tokens(text: str) -> int:
    """Rough token count without a tokenizer: Hangul ~1 token/char, other text ~1 token/3.5 chars."""
    hangul = sum(1 for ch in text if "가" <= ch <= "힣")
    return hangul + (len(text) - hangul) // 3 + 1


@dataclass
class Evidence:
    evidence_id: str
    kind: str                     # code | document | ticket | vault | commit
    label: str                    # human/LLM-readable citation target, e.g. repo:path#L10-20
    repo_key: str | None = None
    path: str | None = None
    symbol: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    uri: str | None = None
    hash: str | None = None
    snippet: str = ""
    signals: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class EvidenceSet:
    def __init__(self):
        self.items: dict[str, Evidence] = {}
        self._by_key: dict[tuple, str] = {}

    def add(self, key: tuple, **kw) -> Evidence:
        if key in self._by_key:
            return self.items[self._by_key[key]]
        eid = f"e{len(self.items) + 1}"
        ev = Evidence(evidence_id=eid, **kw)
        self.items[eid] = ev
        self._by_key[key] = eid
        return ev

    def from_hit(self, h: Hit) -> Evidence:
        kind = h.origin
        if kind == "code":
            label = f"{h.repo_key}:{h.path}#L{h.start_line}-{h.end_line}"
        elif kind == "vault":
            label = f"vault:{h.path}" + (f"#{h.heading}" if h.heading else "")
        elif kind == "ticket":
            label = f"ticket:{(h.title or '').split(':', 1)[0]}"
        else:
            label = f"doc:{h.title}" + (f"#{h.heading}" if h.heading and h.heading != h.title else "")
        return self.add(("chunk", h.chunk_id), kind=kind, label=label, repo_key=h.repo_key, path=h.path,
                        symbol=h.symbol, start_line=h.start_line, end_line=h.end_line, uri=h.uri, hash=h.hash,
                        snippet=h.snippet, signals=h.signals)

    def __contains__(self, eid: str) -> bool:
        return eid in self.items

    def list(self) -> list[Evidence]:
        return list(self.items.values())


def _clip(text: str, max_lines: int) -> str:
    lines = text.split("\n")
    return "\n".join(lines[:max_lines]) + (f"\n… ({len(lines) - max_lines} more lines)" if len(lines) > max_lines else "")


class Core:
    """One read-only view of the active snapshot for one request/session."""

    def __init__(self, ws, conn: sqlite3.Connection | None = None):
        self.ws = ws
        path = snap.active_path(ws.paths)
        if conn is None and path is None:
            raise RuntimeError("no active snapshot; run `ara sync` first")
        self.conn = conn or snap.open_readonly(path)
        self.snapshot_id = snap.active_snapshot_id(ws.paths)
        self.tok = Tokenizer(list(ws.config.language_packs))
        self._lex = None
        self.evidence = EvidenceSet()

    @property
    def lexicon(self):
        if self._lex is None:
            self._lex = load_for_workspace(self.ws, self.tok)
        return self._lex

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ tools

    def search(self, query: str, *, origins: list[str] | None = None, repo_keys: list[str] | None = None,
               limit: int = 8, snippet_lines: int = 20) -> list[dict]:
        limit = max(1, min(int(limit), 20))
        hits = search(self.conn, query, tokenizer=self.tok, limit=limit,
                      expansions=self.lexicon.expansions(query),
                      filters=SearchFilters(repo_keys=repo_keys or [], origins=origins or []))
        out = []
        for h in hits:
            ev = self.evidence.from_hit(h)
            out.append({"id": ev.evidence_id, "source": ev.label, "symbol": h.symbol, "score": h.score,
                        "text": _clip(h.snippet, snippet_lines)})
        return out

    def read_code(self, repo_key: str, path: str, start_line: int = 1, end_line: int | None = None) -> dict:
        row = self.conn.execute("SELECT blob_sha FROM files WHERE repo_key=? AND path=?", (repo_key, path)).fetchone()
        if row is None:
            return {"error": f"file not in index: {repo_key}:{path}"}
        text = self.ws.git.run(["cat-file", "-p", row[0]], cwd=self.ws.paths.git_mirror(repo_key)).decode(
            "utf-8", "replace")
        lines = text.split("\n")
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or start + 199), start + 199)
        body = "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))
        from ..scrub.secrets import Scrubber
        sc = self.ws.config.scrub
        body = Scrubber(sc.secrets, sc.pii, sc.custom_regex).scrub(body, code=True).text
        ev = self.evidence.add(("file", repo_key, path, start, end), kind="code",
                               label=f"{repo_key}:{path}#L{start}-{end}", repo_key=repo_key, path=path,
                               start_line=start, end_line=end, snippet=body)
        return {"id": ev.evidence_id, "source": ev.label, "total_lines": len(lines), "text": body}

    def symbol_graph(self, symbol: str, direction: str = "both", depth: int = 1, limit: int = 20) -> dict:
        rows = self.conn.execute(
            "SELECT s.symbol_id, s.qualified_name, f.repo_key, f.path, s.start_line FROM symbols s "
            "JOIN files f USING(file_id) WHERE s.qualified_name=? OR s.name=? LIMIT 5", (symbol, symbol)).fetchall()
        if not rows:
            return {"error": f"symbol not found: {symbol}"}
        depth = max(1, min(int(depth), 2))
        nodes, edges = {}, []
        frontier = [r["symbol_id"] for r in rows]
        for r in rows:
            nodes[r["symbol_id"]] = f"{r['repo_key']}:{r['path']}#{r['qualified_name']}"
        for _ in range(depth):
            nxt = []
            for sid in frontier:
                q = []
                if direction in ("callees", "both"):
                    q += [("callee", r) for r in self.conn.execute(
                        "SELECT c.callee_symbol_id AS other, c.callee_text, c.kind FROM calls c "
                        "WHERE c.caller_symbol_id=? LIMIT ?", (sid, limit))]
                if direction in ("callers", "both"):
                    q += [("caller", r) for r in self.conn.execute(
                        "SELECT c.caller_symbol_id AS other, c.callee_text, c.kind FROM calls c "
                        "WHERE c.callee_symbol_id=? LIMIT ?", (sid, limit))]
                for rel, r in q:
                    other = r["other"]
                    if other is not None and other not in nodes:
                        o = self.conn.execute("SELECT s.qualified_name, f.repo_key, f.path FROM symbols s JOIN files f "
                                              "USING(file_id) WHERE symbol_id=?", (other,)).fetchone()
                        if o:
                            nodes[other] = f"{o['repo_key']}:{o['path']}#{o['qualified_name']}"
                            nxt.append(other)
                    a, b = (sid, other) if rel == "callee" else (other, sid)
                    edges.append({"from": nodes.get(a, r["callee_text"] if rel == "caller" else nodes.get(a)),
                                  "to": nodes.get(b, r["callee_text"]), "kind": r["kind"]})
            frontier = nxt
        return {"nodes": list(nodes.values())[:limit * 2], "edges": edges[:limit * 2]}

    def ticket_history(self, query: str | None = None, ticket_key: str | None = None, limit: int = 5) -> list[dict]:
        limit = max(1, min(int(limit), 10))
        if ticket_key:
            tids = [r[0] for r in self.conn.execute("SELECT ticket_id FROM tickets WHERE key=?", (ticket_key,))]
        else:
            hits = search(self.conn, query or "", tokenizer=self.tok, limit=limit * 2,
                          expansions=self.lexicon.expansions(query or ""), filters=SearchFilters(origins=["ticket"]))
            tids = [r[0] for h in hits for r in self.conn.execute("SELECT ticket_id FROM chunks WHERE chunk_id=?",
                                                                    (h.chunk_id,))]
        out = []
        for tid in list(dict.fromkeys(tids))[:limit]:
            t = self.conn.execute("SELECT key, summary, status, uri, resolved_at FROM tickets WHERE ticket_id=?",
                                  (tid,)).fetchone()
            files = [f"{r['repo_key']}:{r['path']}" for r in self.conn.execute(
                "SELECT DISTINCT cf.repo_key, cf.path FROM ticket_commits tc JOIN commit_files cf "
                "ON cf.repo_key=tc.repo_key AND cf.sha=tc.sha WHERE tc.ticket_id=? AND tc.confidence>=0.8 LIMIT 15",
                (tid,))]
            ev = self.evidence.add(("ticket", t["key"]), kind="ticket", label=f"ticket:{t['key']}", uri=t["uri"],
                                   snippet=f"{t['key']} {t['summary']} → {', '.join(files[:5])}")
            out.append({"id": ev.evidence_id, "key": t["key"], "summary": t["summary"], "status": t["status"],
                        "resolved_at": t["resolved_at"], "changed_files": files})
        return out

    def cochange(self, repo_key: str, path: str, limit: int = 10) -> list[dict]:
        rows = self.conn.execute(
            "SELECT repo_b AS repo, path_b AS path, support, confidence_ab AS conf FROM cochange "
            "WHERE repo_a=? AND path_a=? UNION ALL "
            "SELECT repo_a, path_a, support, confidence_ba FROM cochange WHERE repo_b=? AND path_b=? "
            "ORDER BY conf DESC, support DESC LIMIT ?", (repo_key, path, repo_key, path, max(1, min(limit, 10))))
        return [{"file": f"{r['repo']}:{r['path']}", "support": r["support"], "confidence": round(r["conf"], 2)}
                for r in rows]

    def owners(self, repo_key: str, path: str) -> list[dict]:
        rows = self.conn.execute("SELECT owner, source, commits, share FROM file_owners WHERE repo_key=? AND path=? "
                                 "ORDER BY source='codeowners' DESC, share DESC LIMIT 5", (repo_key, path))
        return [dict(r) for r in rows]

    def lexicon_lookup(self, term: str) -> dict:
        return {"term": term, "expansions": self.lexicon.expansions(term)}

    def get_policy(self, query: str | None = None, path: str | None = None, limit: int = 3) -> list[dict]:
        vault = self.ws.paths.vault
        paths: list[str] = []
        if path:
            paths = [path]
        else:
            hits = search(self.conn, query or "", tokenizer=self.tok, limit=limit * 3,
                          expansions=self.lexicon.expansions(query or ""), filters=SearchFilters(origins=["vault"]))
            paths = list(dict.fromkeys(h.path for h in hits if h.path))[:limit]
        out = []
        for rel in paths:
            p = (vault / rel).resolve()
            if not str(p).startswith(str(vault.resolve())) or not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            meta = {}
            m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
            if m:
                import yaml
                try:
                    meta = yaml.safe_load(m.group(1)) or {}
                except Exception:
                    meta = {}
            ev = self.evidence.add(("vault", rel), kind="vault", label=f"vault:{rel}", path=rel,
                                   snippet=_clip(text, 60))
            out.append({"id": ev.evidence_id, "source": ev.label, "status": meta.get("status"),
                        "version": meta.get("version"), "valid_from": str(meta.get("valid_from") or "") or None,
                        "needs_revalidation": bool(meta.get("needs_revalidation")), "text": _clip(text, 60)})
        return out

    def locate(self, requirement: str, repo_keys: list[str] | None = None, limit: int = 5) -> dict:
        from ..rank.triage import triage
        r = triage(self.ws, self.conn, requirement, repo_keys=repo_keys)
        files = []
        for c in r.ranked[:max(1, min(limit, 10))]:
            ev = self.evidence.add(("file", c.repo_key, c.path), kind="code", label=f"{c.repo_key}:{c.path}",
                                   repo_key=c.repo_key, path=c.path, signals=c.top_features)
            files.append({"id": ev.evidence_id, "file": f"{c.repo_key}:{c.path}", "score": c.score,
                          "in_candidate_set": c in r.candidate_set})
        return {"status": r.status, "reasons": r.reasons, "decision_method": r.decision_method, "files": files}


# ---------------------------------------------------------------------- tool specs (OpenAI format)

def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required}}}


AGENT_TOOLS = [
    _fn("search", "사내 코드·문서·티켓·정책을 검색한다. 결과마다 인용용 id가 있다.",
        {"query": {"type": "string"},
         "origins": {"type": "array", "items": {"type": "string", "enum": ["code", "document", "ticket", "vault"]}},
         "limit": {"type": "integer", "maximum": 20}}, ["query"]),
    _fn("read_code", "파일의 지정 줄 범위를 읽는다 (최대 200줄).",
        {"repo_key": {"type": "string"}, "path": {"type": "string"}, "start_line": {"type": "integer"},
         "end_line": {"type": "integer"}}, ["repo_key", "path"]),
    _fn("symbol_graph", "심볼의 호출자·피호출자를 본다.",
        {"symbol": {"type": "string"}, "direction": {"type": "string", "enum": ["callers", "callees", "both"]},
         "depth": {"type": "integer", "maximum": 2}}, ["symbol"]),
    _fn("ticket_history", "비슷한 과거 티켓과 그때 수정된 파일을 찾는다.",
        {"query": {"type": "string"}, "ticket_key": {"type": "string"}, "limit": {"type": "integer"}}, []),
    _fn("get_policy", "Vault의 사내 정책·결정 문서를 찾는다.",
        {"query": {"type": "string"}, "path": {"type": "string"}}, []),
]

AGENT_TOOL_NAMES = {t["function"]["name"] for t in AGENT_TOOLS}


def call_tool(core: Core, name: str, args: dict):
    if name == "search":
        return core.search(args.get("query", ""), origins=args.get("origins"), limit=args.get("limit", 8))
    if name == "read_code":
        return core.read_code(args["repo_key"], args["path"], args.get("start_line", 1), args.get("end_line"))
    if name == "symbol_graph":
        return core.symbol_graph(args["symbol"], args.get("direction", "both"), args.get("depth", 1))
    if name == "ticket_history":
        return core.ticket_history(args.get("query"), args.get("ticket_key"), args.get("limit", 5))
    if name == "get_policy":
        return core.get_policy(args.get("query"), args.get("path"))
    return {"error": f"unknown tool: {name}"}


def tool_result_text(result) -> str:
    return json.dumps(result, ensure_ascii=False)[:12000]
