"""Snapshot builder: turns connector records into an index snapshot (P0 §6.1, §7).

Incremental strategy (P1): the active snapshot is copied with the backup API and then
- git repositories whose head commit changed are dropped and re-indexed as a whole,
- document sources whose content digest changed are dropped and re-indexed,
- the vault is always re-indexed (it is small),
- cross-repository HTTP edges are recomputed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

from .. import SCHEMA_VERSION, __version__
from ..config.models import GitSource, WorkspaceConfig
from ..connectors.base import DocumentRecord, LinkRecord, RepoRecord, TicketRecord
from ..history import commits as hist_commits
from ..history import linking as hist_linking
from ..history import signals as hist_signals
from ..net.git import GuardedGit
from ..parse.code import CodeAnalyzer
from ..parse.languages import classify, language_of
from ..parse.markdown import sections, split_frontmatter
from ..scrub.secrets import Scrubber
from ..text.tokenize import Tokenizer
from ..util import body_hash, iso, sha256_text

DEFAULT_LAYER_RULES = [
    ("frontend", r"(^|[-_/])(web|fo|ui|front|frontend|app|admin-web|bo-web)$"),
    ("api", r"(^|[-_/])(bff|gateway|edge)$"),
    ("batch", r"(^|[-_/])(batch|worker|job|jobs|scheduler)$"),
    ("infra", r"(^|[-_/])(infra|deploy|terraform|helm|k8s|ops)$"),
    ("lib", r"(^|[-_/])(lib|libs|common|sdk|shared|core-lib)$"),
    ("domain", r"(^|[-_/])(api|service|svc|core|server|bfb|backend)$"),
]


@dataclass
class BuildStats:
    repos_indexed: list[str] = field(default_factory=list)
    repos_kept: list[str] = field(default_factory=list)
    repos_removed: list[str] = field(default_factory=list)
    doc_sources_indexed: list[str] = field(default_factory=list)
    files: int = 0
    files_skipped: dict[str, int] = field(default_factory=dict)
    chunks: int = 0
    symbols: int = 0
    calls: int = 0
    http_edges: int = 0
    documents: int = 0
    vault_files: int = 0
    commits: int = 0
    commit_refs: int = 0
    cochange_pairs: int = 0
    tickets: int = 0
    ticket_commit_links: int = 0
    redactions: dict[str, int] = field(default_factory=dict)
    unparsed_languages: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.files_skipped[reason] = self.files_skipped.get(reason, 0) + 1

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _glob_match(path: str, patterns: list[str]) -> bool:
    candidates = (path, "/" + path)
    return any(fnmatch(c, p) for p in patterns for c in candidates)


class SnapshotBuilder:
    def __init__(self, conn: sqlite3.Connection, config: WorkspaceConfig, git: GuardedGit, log=print,
                 with_history: bool = True):
        self.conn = conn
        self.with_history = with_history
        self.cfg = config
        self.git = git
        self.log = log
        self.stats = BuildStats()
        ix = config.indexing
        self.tok = Tokenizer(list(config.language_packs))
        self.scrubber = Scrubber(config.scrub.secrets, config.scrub.pii, config.scrub.custom_regex)
        self.analyzer = CodeAnalyzer(
            core_ccn=ix.complexity.core_ccn, trivial_ccn=ix.complexity.trivial_ccn,
            boilerplate_class_regex=ix.boilerplate.class_name_regex,
            accessor_regex=ix.boilerplate.accessor_regex,
            fallback_lines=ix.chunking.fallback_lines, overlap_lines=ix.chunking.overlap_lines,
            max_symbol_lines=ix.chunking.max_symbol_lines, use_ast=ix.chunking.strategy == "ast")

    # ================================================================ meta

    def meta_get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO meta(key, value) VALUES (?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def finalize_meta(self, snapshot_id: str, parent_id: str | None) -> None:
        self.meta_set("schema_version", str(SCHEMA_VERSION))
        self.meta_set("snapshot_id", snapshot_id)
        self.meta_set("parent_snapshot_id", parent_id or "")
        self.meta_set("built_at", iso())
        self.meta_set("builder_version", __version__)
        self.meta_set("language_packs", json.dumps(list(self.cfg.language_packs)))

    # ================================================================ helpers

    def _layer(self, repo_key: str) -> str | None:
        for rule in self.cfg.layers.rules:
            if rule.match.repo_regex and re.search(rule.match.repo_regex, repo_key):
                return rule.layer
        if self.cfg.layers.preset == "default":
            name = repo_key.rsplit("/", 1)[-1]
            for layer, rx in DEFAULT_LAYER_RULES:
                if re.search(rx, name):
                    return layer
        return None

    def _insert_chunk(self, *, origin: str, body: str, symbol_tokens: str, path_tokens: str,
                      file_id: int | None = None, symbol_id: int | None = None,
                      document_id: int | None = None, vault_path: str | None = None,
                      ticket_id: int | None = None,
                      start_line: int | None = None, end_line: int | None = None,
                      heading: str | None = None, extra_body_tokens: str = "") -> int:
        body_tokens = self.tok.text(body)
        if extra_body_tokens:
            body_tokens = f"{body_tokens} {extra_body_tokens}"
        cur = self.conn.execute(
            "INSERT INTO chunks(origin, file_id, symbol_id, document_id, ticket_id, vault_path, start_line, end_line,"
            " heading, body, normalized_body_hash, token_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (origin, file_id, symbol_id, document_id, ticket_id, vault_path, start_line, end_line, heading, body,
             body_hash(body), body_tokens.count(" ") + 1 if body_tokens else 0))
        chunk_id = cur.lastrowid
        self.conn.execute("INSERT INTO search_fts(rowid, symbol_tokens, path_tokens, body_tokens) "
                          "VALUES (?,?,?,?)", (chunk_id, symbol_tokens, path_tokens, body_tokens))
        self.stats.chunks += 1
        return chunk_id

    def _delete_chunks(self, where: str, args: tuple) -> None:
        ids = [r[0] for r in self.conn.execute(f"SELECT chunk_id FROM chunks WHERE {where}", args)]
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            q = ",".join("?" * len(part))
            self.conn.execute(f"DELETE FROM search_fts WHERE rowid IN ({q})", part)
            self.conn.execute(f"DELETE FROM chunks WHERE chunk_id IN ({q})", part)

    # ================================================================ repositories

    def existing_repo_commit(self, repo_key: str) -> str | None:
        row = self.conn.execute("SELECT commit_sha FROM repos WHERE repo_key=?", (repo_key,)).fetchone()
        return row[0] if row else None

    def drop_repo(self, repo_key: str) -> None:
        file_ids = "SELECT file_id FROM files WHERE repo_key=?"
        sym_ids = f"SELECT symbol_id FROM symbols WHERE file_id IN ({file_ids})"
        self._delete_chunks(f"file_id IN ({file_ids})", (repo_key,))
        self.conn.execute(f"DELETE FROM endpoints WHERE symbol_id IN ({sym_ids})", (repo_key,))
        self.conn.execute(f"DELETE FROM calls WHERE caller_symbol_id IN ({sym_ids}) "
                          f"OR callee_symbol_id IN ({sym_ids})", (repo_key, repo_key))
        self.conn.execute(f"UPDATE symbols SET parent_symbol_id=NULL WHERE file_id IN ({file_ids})", (repo_key,))
        self.conn.execute(f"DELETE FROM symbols WHERE file_id IN ({file_ids})", (repo_key,))
        self.conn.execute("DELETE FROM files WHERE repo_key=?", (repo_key,))
        self.conn.execute("DELETE FROM repos WHERE repo_key=?", (repo_key,))
        for table in ("commits", "commit_files", "commit_refs", "file_history", "file_owners"):
            self.conn.execute(f"DELETE FROM {table} WHERE repo_key=?", (repo_key,))
        self.conn.execute("DELETE FROM cochange WHERE repo_a=? OR repo_b=?", (repo_key, repo_key))

    def drop_repos_not_in(self, keep: set[str]) -> None:
        for (repo_key,) in self.conn.execute("SELECT repo_key FROM repos").fetchall():
            if repo_key not in keep:
                self.drop_repo(repo_key)
                self.stats.repos_removed.append(repo_key)

    def _ls_tree(self, mirror: Path, commit: str) -> list[tuple[str, int, str]]:
        out = self.git.run(["ls-tree", "-r", "-l", "-z", "--full-tree", commit], cwd=mirror)
        entries = []
        for rec in out.split(b"\0"):
            if not rec:
                continue
            meta, _, path = rec.partition(b"\t")
            parts = meta.split()
            if len(parts) < 4 or parts[1] != b"blob":
                continue
            size = int(parts[3]) if parts[3] != b"-" else 0
            entries.append((parts[2].decode(), size, path.decode("utf-8", "replace")))
        return entries

    def _cat_blobs(self, mirror: Path, shas: list[str]) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for i in range(0, len(shas), 400):
            part = shas[i:i + 400]
            raw = self.git.run(["cat-file", "--batch"], cwd=mirror, input=("\n".join(part) + "\n").encode())
            pos = 0
            for sha in part:
                nl = raw.index(b"\n", pos)
                header = raw[pos:nl].split()
                if len(header) < 3 or header[1] == b"missing":
                    pos = nl + 1
                    continue
                size = int(header[2])
                out[sha] = raw[nl + 1: nl + 1 + size]
                pos = nl + 1 + size + 1
        return out

    def index_repo(self, rec: RepoRecord, source: GitSource) -> None:
        self.drop_repo(rec.repo_key)
        self.conn.execute("INSERT INTO repos(repo_key, source_id, default_branch, commit_sha, layer, acl) "
                          "VALUES (?,?,?,?,?,?)",
                          (rec.repo_key, rec.source_id, rec.default_branch, rec.head_commit,
                           self._layer(rec.repo_key), json.dumps(rec.acl)))
        entries = []
        for sha, size, path in self._ls_tree(rec.mirror_path, rec.head_commit):
            if not _glob_match(path, source.include) or _glob_match(path, source.exclude):
                self.stats.skip("excluded")
                continue
            if Scrubber.is_secret_file(path):
                self.stats.skip("secret_file")
                continue
            kind = classify(path)
            if kind is None:
                self.stats.skip("unsupported_type")
                continue
            if size > self.cfg.indexing.max_file_bytes:
                self.stats.skip("too_large")
                continue
            entries.append((sha, size, path, kind))

        repo_symbols: list[tuple[int, int, str, list[str]]] = []  # (symbol_id, file_id, name, calls)
        for start in range(0, len(entries), 400):  # bounded memory: read blobs batch by batch
            batch = entries[start:start + 400]
            blobs = self._cat_blobs(rec.mirror_path, sorted({e[0] for e in batch}))
            for entry in batch:
                repo_symbols.extend(self._index_entry(rec.repo_key, entry, blobs))
        self._resolve_calls(repo_symbols)
        if self.cfg.history.enabled and self.with_history:
            self.index_history(rec)
        self.stats.repos_indexed.append(rec.repo_key)

    def _index_entry(self, repo_key: str, entry: tuple[str, int, str, str],
                     blobs: dict[str, bytes]) -> list[tuple[int, int, str, list[str]]]:
        sha, size, path, kind = entry
        data = blobs.get(sha)
        if data is None:
            self.stats.skip("missing_blob")
            return []
        if b"\0" in data[:8000]:
            self.stats.skip("binary")
            return []
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            self.stats.skip("not_utf8")
            return []
        return self._index_file(repo_key, path, kind, sha, size, text)

    def _index_file(self, repo_key: str, path: str, kind: str, sha: str, size: int,
                    text: str) -> list[tuple[int, int, str, list[str]]]:
        scrubbed = self.scrubber.scrub(text, code=kind in {"source", "test"})
        for k, n in scrubbed.findings.items():
            self.stats.redactions[k] = self.stats.redactions.get(k, 0) + n
        text = scrubbed.text
        lang = language_of(path)
        path_tokens = self.tok.text(path)
        cur = self.conn.execute(
            "INSERT INTO files(repo_key, path, language, kind, blob_sha, bytes, parsed) VALUES (?,?,?,?,?,?,0)",
            (repo_key, path, lang, kind, sha, size))
        file_id = cur.lastrowid
        self.stats.files += 1
        out: list[tuple[int, int, str, list[str]]] = []

        if kind == "generated":
            return out
        if kind == "doc" and path.lower().endswith((".md", ".markdown")):
            _, body, offset = split_frontmatter(text)
            for sec in sections(body, line_offset=offset):
                self._insert_chunk(origin="code", body=sec.body, symbol_tokens="",
                                   path_tokens=f"{path_tokens} {self.tok.text(sec.heading or '')}",
                                   file_id=file_id, start_line=sec.start_line, end_line=sec.end_line,
                                   heading=sec.heading)
            return out
        if kind in {"config", "doc"}:
            for ch in self.analyzer.windows(text):
                self._insert_chunk(origin="code", body=ch.body, symbol_tokens="", path_tokens=path_tokens,
                                   file_id=file_id, start_line=ch.start_line, end_line=ch.end_line)
            return out

        analysis = self.analyzer.analyze(path, text, lang)
        if analysis.parsed:
            self.conn.execute("UPDATE files SET parsed=1 WHERE file_id=?", (file_id,))
        elif lang:
            self.stats.unparsed_languages[lang] = self.stats.unparsed_languages.get(lang, 0) + 1

        sym_ids: list[int] = []
        for s in analysis.symbols:
            parent_id = sym_ids[s.parent] if s.parent is not None else None
            cur = self.conn.execute(
                "INSERT INTO symbols(file_id, kind, name, qualified_name, parent_symbol_id, start_line, end_line,"
                " ccn, nloc, params, is_core, is_boilerplate, throws) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (file_id, s.kind, s.name, s.qualified_name, parent_id, s.start_line, s.end_line, s.ccn, s.nloc,
                 s.params, int(s.is_core), int(s.is_boilerplate), json.dumps(s.throws)))
            sid = cur.lastrowid
            sym_ids.append(sid)
            self.stats.symbols += 1
            for ekind, value in s.endpoints:
                self.conn.execute("INSERT INTO endpoints(symbol_id, kind, value) VALUES (?,?,?)", (sid, ekind, value))
            if s.kind != "class":
                out.append((sid, file_id, s.name, s.calls))

        first_chunk: dict[int, int] = {}
        for ch in analysis.chunks:
            sym = analysis.symbols[ch.symbol] if ch.symbol is not None else None
            sid = sym_ids[ch.symbol] if ch.symbol is not None else None
            symbol_tokens = self.tok.text(f"{sym.name} {sym.qualified_name}") if sym else ""
            extra = " ".join(self.tok.text(v) for _, v in sym.endpoints) if sym else ""
            if sym and sym.throws:
                extra += " " + self.tok.text(" ".join(sym.throws))
            cid = self._insert_chunk(origin="code", body=ch.body, symbol_tokens=symbol_tokens,
                                     path_tokens=path_tokens, file_id=file_id, symbol_id=sid,
                                     start_line=ch.start_line, end_line=ch.end_line, extra_body_tokens=extra)
            if sid is not None and sid not in first_chunk:
                first_chunk[sid] = cid
        for sid, cid in first_chunk.items():
            self.conn.execute("UPDATE symbols SET chunk_id=? WHERE symbol_id=?", (cid, sid))
        return out

    def _resolve_calls(self, repo_symbols: list[tuple[int, int, str, list[str]]]) -> None:
        """Resolve call names to symbols of the same repository. Only resolved edges are stored."""
        by_name: dict[str, list[tuple[int, int]]] = {}
        for sid, fid, name, _ in repo_symbols:
            short = name.split(".")[-1]
            by_name.setdefault(short, []).append((sid, fid))
        for sid, fid, _, calls in repo_symbols:
            for callee in calls:
                targets = by_name.get(callee, [])
                if not targets:
                    continue
                same_file = [t for t in targets if t[1] == fid and t[0] != sid]
                if same_file:
                    chosen, conf = same_file[:1], 0.9
                elif len(targets) == 1:
                    chosen, conf = targets, 0.7
                elif len(targets) <= 3:
                    chosen, conf = targets, 0.3
                else:
                    continue
                for tid, _ in chosen:
                    if tid == sid:
                        continue
                    self.conn.execute("INSERT INTO calls(caller_symbol_id, callee_symbol_id, callee_text, kind,"
                                      " confidence) VALUES (?,?,?,?,?)", (sid, tid, callee, "direct", conf))
                    self.stats.calls += 1

    def link_http(self) -> None:
        """Cross-repository edges: http_client path -> http_route path (exact, then suffix match)."""
        self.conn.execute("DELETE FROM calls WHERE kind='http'")
        routes: dict[str, list[int]] = {}
        for sid, value in self.conn.execute("SELECT symbol_id, value FROM endpoints WHERE kind='http_route'"):
            routes.setdefault(value, []).append(sid)
        if not routes:
            return
        for sid, value in self.conn.execute("SELECT symbol_id, value FROM endpoints WHERE kind='http_client'").fetchall():
            matches: list[tuple[int, float]] = [(r, 0.8) for r in routes.get(value, [])]
            if not matches and value.count("/") >= 2:
                for route, rsids in routes.items():
                    if route.count("/") >= 2 and (value.endswith(route) or route.endswith(value)):
                        matches.extend((r, 0.6) for r in rsids)
            for rsid, conf in matches[:5]:
                if rsid == sid:
                    continue
                self.conn.execute("INSERT INTO calls(caller_symbol_id, callee_symbol_id, callee_text, kind, confidence)"
                                  " VALUES (?,?,?,?,?)", (sid, rsid, value, "http", conf))
                self.stats.http_edges += 1

    # ================================================================ history (P2)

    def _key_patterns(self) -> list[re.Pattern]:
        pats = list(self.cfg.linking.ticket_key_patterns)
        # Jira project keys configured as sources are ticket keys too (SHOP -> SHOP-\d+)
        for s in self.cfg.sources:
            for key in getattr(s, "projects", []) if s.type == "jira" else []:
                pat = rf"{key}-\d+"
                if pat not in pats:
                    pats.append(pat)
        return [re.compile(rf"(?<![A-Za-z0-9])({p})(?![0-9])") for p in pats]

    def index_history(self, rec: RepoRecord) -> None:
        h = self.cfg.history
        try:
            commits = hist_commits.collect(self.git, rec.mirror_path, rec.head_commit,
                                           window_months=h.window_months, max_commits=h.max_commits)
        except Exception as e:  # history is an enhancement; never fail the index for it
            self.log(f"[warn] history of {rec.repo_key} skipped: {e}")
            return
        patterns = self._key_patterns()
        for c in commits:
            author = hist_signals.author_id(c.author_name, c.author_email, h.hash_authors)
            self.conn.execute(
                "INSERT OR REPLACE INTO commits(repo_key, sha, author_time, author, message, is_merge_to_default,"
                " merge_parent_sha, n_files) VALUES (?,?,?,?,?,?,?,?)",
                (rec.repo_key, c.sha, iso(c.author_time), author, c.message[:4000], 1, c.merge_parent_sha,
                 len(c.files)))
            self.conn.executemany(
                "INSERT OR REPLACE INTO commit_files(repo_key, sha, path, status, old_path, additions, deletions)"
                " VALUES (?,?,?,?,NULL,?,?)",
                [(rec.repo_key, c.sha, f.path, f.status, f.additions, f.deletions) for f in c.files])
            for ref in hist_linking.refs_for(c, rec.repo_key, patterns):
                self.conn.execute("INSERT OR REPLACE INTO commit_refs(repo_key, sha, ref_key, evidence, confidence)"
                                  " VALUES (?,?,?,?,?)", (rec.repo_key, c.sha, ref.ref_key, ref.evidence,
                                                         ref.confidence))
                self.stats.commit_refs += 1
        self.stats.commits += len(commits)

        indexed = {r[0] for r in self.conn.execute("SELECT path FROM files WHERE repo_key=?", (rec.repo_key,))}
        sig = hist_signals.compute(
            commits, indexed, max_files=h.max_files_per_commit,
            author_rx=[re.compile(r) for r in h.exclude_authors_regex],
            message_rx=[re.compile(r) for r in h.exclude_message_regex], hash_authors=h.hash_authors)
        self.conn.executemany(
            "INSERT INTO file_history(repo_key, path, first_seen_at, last_changed_at, change_count, change_count_90d)"
            " VALUES (?,?,?,?,?,?)",
            [(rec.repo_key, path, iso(v["first"]), iso(v["last"]), v["count"], v["count_90d"])
             for path, v in sig.file_history.items()])
        self.conn.executemany(
            "INSERT INTO file_owners(repo_key, path, owner, source, commits, share) VALUES (?,?,?,'commits',?,?)",
            [(rec.repo_key, path, owner, n, round(share, 4)) for path, owner, n, share in hist_signals.owner_rows(sig)])
        rows = list(hist_signals.cochange_rows(sig))
        self.conn.executemany(
            "INSERT INTO cochange(repo_a, path_a, repo_b, path_b, support, confidence_ab, confidence_ba, unit)"
            " VALUES (?,?,?,?,?,?,?,'commit')",
            [(rec.repo_key, a, rec.repo_key, b, n, round(cab, 4), round(cba, 4)) for a, b, n, cab, cba in rows])
        self.stats.cochange_pairs += len(rows)

        for path in hist_signals.CODEOWNERS_PATHS:
            try:
                text = self.git.run(["show", f"{rec.head_commit}:{path}"], cwd=rec.mirror_path).decode("utf-8", "replace")
            except Exception:
                continue
            rules = hist_signals.parse_codeowners(text)
            for fpath in indexed:
                owners = hist_signals.codeowners_for(fpath, rules)
                for o in owners:
                    self.conn.execute("INSERT OR REPLACE INTO file_owners(repo_key, path, owner, source, commits, share)"
                                      " VALUES (?,?,?,'codeowners',0,?)", (rec.repo_key, fpath, o, 1 / len(owners)))
            break

    # ================================================================ tickets (P2)

    def drop_ticket_source(self, source_id: str) -> None:
        q = "SELECT ticket_id FROM tickets WHERE source_id=?"
        self._delete_chunks(f"ticket_id IN ({q})", (source_id,))
        self.conn.execute(f"DELETE FROM ticket_commits WHERE ticket_id IN ({q})", (source_id,))
        self.conn.execute("DELETE FROM tickets WHERE source_id=?", (source_id,))
        self.conn.execute("DELETE FROM ticket_links_raw WHERE source_id=?", (source_id,))
        self.conn.execute("DELETE FROM meta WHERE key=?", (f"source_digest:{source_id}",))

    def drop_ticket_sources_not_in(self, keep: set[str]) -> None:
        for (sid,) in self.conn.execute("SELECT DISTINCT source_id FROM tickets").fetchall():
            if sid not in keep:
                self.drop_ticket_source(sid)

    def upsert_tickets(self, source_id: str, tickets: list[TicketRecord], links: list[LinkRecord]) -> None:
        for t in tickets:
            old = self.conn.execute("SELECT ticket_id FROM tickets WHERE source_id=? AND key=?",
                                    (source_id, t.key)).fetchone()
            if old is not None:
                self._delete_chunks("ticket_id=?", (old[0],))
                self.conn.execute("DELETE FROM ticket_commits WHERE ticket_id=?", (old[0],))
                self.conn.execute("DELETE FROM tickets WHERE ticket_id=?", (old[0],))
            if t.deleted:
                continue
            cur = self.conn.execute(
                "INSERT INTO tickets(source_id, key, uri, type, status, status_category, resolved_at, summary, acl)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (source_id, t.key, t.uri, t.type, t.status, t.status_category,
                 iso(t.resolved_at) if t.resolved_at else None, t.summary, json.dumps(t.acl)))
            tid = cur.lastrowid
            text = self.scrubber.scrub(f"{t.summary}\n\n{t.description_markdown}"
                                       + (f"\n\n{t.acceptance_markdown}" if t.acceptance_markdown else "")).text
            self._insert_chunk(origin="ticket", body=text[:20000], symbol_tokens=self.tok.text(t.key),
                               path_tokens=self.tok.text(t.summary), ticket_id=tid, heading=t.summary)
            self.stats.tickets += 1
        for link in links:
            for sha in link.commit_shas:
                conf = {"pr_issue_link": 1.0, "jira_dev_panel": 1.0, "pr_merge": 0.95}.get(link.evidence, 0.8)
                self.conn.execute(
                    "INSERT OR REPLACE INTO ticket_links_raw(source_id, ticket_key, repo_key, sha, evidence, confidence)"
                    " VALUES (?,?,?,?,?,?)", (source_id, link.ticket_key, link.repo_key, sha, link.evidence, conf))

    def link_tickets(self) -> None:
        """Recompute ticket_commits from connector links and commit-message references."""
        self.conn.execute("DELETE FROM ticket_commits")
        self.conn.execute("""
            INSERT OR REPLACE INTO ticket_commits(ticket_id, repo_key, sha, evidence, confidence)
            SELECT t.ticket_id, r.repo_key, r.sha, r.evidence, max(r.confidence)
            FROM ticket_links_raw r JOIN tickets t ON t.key = r.ticket_key
            JOIN commits c ON c.repo_key = r.repo_key AND c.sha = r.sha
            GROUP BY t.ticket_id, r.repo_key, r.sha""")
        self.conn.execute("""
            INSERT INTO ticket_commits(ticket_id, repo_key, sha, evidence, confidence)
            SELECT t.ticket_id, cr.repo_key, cr.sha, cr.evidence, max(cr.confidence)
            FROM commit_refs cr JOIN tickets t ON t.key = cr.ref_key
            WHERE true
            GROUP BY t.ticket_id, cr.repo_key, cr.sha
            ON CONFLICT(ticket_id, repo_key, sha) DO UPDATE SET
              confidence = max(confidence, excluded.confidence)""")
        self.stats.ticket_commit_links = self.conn.execute("SELECT count(*) FROM ticket_commits").fetchone()[0]

    # ================================================================ documents

    def doc_source_digest(self, source_id: str) -> str | None:
        return self.meta_get(f"source_digest:{source_id}")

    def drop_doc_source(self, source_id: str) -> None:
        q = "SELECT document_id FROM documents WHERE source_id=?"
        self._delete_chunks(f"document_id IN ({q})", (source_id,))
        self.conn.execute("DELETE FROM documents WHERE source_id=?", (source_id,))
        self.conn.execute("DELETE FROM meta WHERE key=?", (f"source_digest:{source_id}",))

    def drop_doc_sources_not_in(self, keep: set[str]) -> None:
        for (sid,) in self.conn.execute("SELECT DISTINCT source_id FROM documents").fetchall():
            if sid not in keep:
                self.drop_doc_source(sid)

    def index_documents(self, source_id: str, digest: str, docs: list[DocumentRecord]) -> None:
        self.drop_doc_source(source_id)
        for d in docs:
            if d.deleted:
                continue
            scrubbed = self.scrubber.scrub(d.body_markdown)
            for k, n in scrubbed.findings.items():
                self.stats.redactions[k] = self.stats.redactions.get(k, 0) + n
            cur = self.conn.execute(
                "INSERT INTO documents(source_id, external_id, uri, title, path, labels, updated_at, acl)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (source_id, d.external_id, d.uri, d.title, json.dumps(d.path, ensure_ascii=False),
                 json.dumps(d.labels, ensure_ascii=False), iso(d.updated_at), json.dumps(d.acl)))
            doc_id = cur.lastrowid
            self.stats.documents += 1
            _, body, offset = split_frontmatter(scrubbed.text)
            title_tokens = self.tok.text(f"{d.title} {' '.join(d.path)} {d.external_id}")
            for sec in sections(body, line_offset=offset):
                self._insert_chunk(origin="document", body=sec.body, symbol_tokens="",
                                   path_tokens=f"{title_tokens} {self.tok.text(sec.heading or '')}",
                                   document_id=doc_id, start_line=sec.start_line, end_line=sec.end_line,
                                   heading=sec.heading)
        self.meta_set(f"source_digest:{source_id}", digest)
        self.stats.doc_sources_indexed.append(source_id)

    # ================================================================ vault

    def index_vault(self, vault: Path, force: bool = False) -> bool:
        """Re-index the vault if its content changed. Returns True when the index changed."""
        files = []
        if vault.is_dir():
            for p in sorted(vault.rglob("*.md")):
                rel = p.relative_to(vault).as_posix()
                if not (rel.startswith(".") or "/." in rel):
                    files.append((rel, p.read_text(encoding="utf-8", errors="replace")))
        digest = sha256_text("\n".join(f"{rel}:{sha256_text(t)}" for rel, t in files))
        if not force and self.meta_get("vault_digest") == digest:
            return False
        self._delete_chunks("origin='vault'", ())
        self.meta_set("vault_digest", digest)
        for rel, raw in files:
            text = self.scrubber.scrub(raw).text
            meta, body, offset = split_frontmatter(text)
            title = str(meta.get("title") or Path(rel).stem)
            title_tokens = self.tok.text(f"{title} {rel}")
            for sec in sections(body, line_offset=offset):
                self._insert_chunk(origin="vault", body=sec.body, symbol_tokens="",
                                   path_tokens=f"{title_tokens} {self.tok.text(sec.heading or '')}",
                                   vault_path=rel, start_line=sec.start_line, end_line=sec.end_line,
                                   heading=sec.heading or title)
            self.stats.vault_files += 1
        return True
