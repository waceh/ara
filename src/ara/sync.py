"""`ara sync`: fetch every source, build a snapshot, validate, activate (P0 §5.1, §7)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import SCHEMA_VERSION
from .connectors.base import ConnectorContext, DocumentRecord, LinkRecord, RepoRecord, TicketRecord
from .config.models import DOC_SOURCE_TYPES, TICKET_SOURCE_TYPES
from .connectors.registry import make_connector
from .index import snapshot as snap
from .index.builder import SnapshotBuilder
from .util import iso, new_snapshot_id
from .workspace import Workspace


@dataclass
class SyncResult:
    snapshot_id: str | None
    stats: dict
    validation: dict = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    unchanged: bool = False


def sync(ws: Workspace, *, full: bool = False, force: bool = False, log=print) -> SyncResult:
    ws.register_sources()
    with snap.index_lock(ws.paths):
        ctx = ConnectorContext(paths=ws.paths, guard=ws.guard, git=ws.git, log=log)
        repos: list[tuple[RepoRecord, object]] = []
        doc_records: dict[str, list[DocumentRecord]] = {}
        doc_digests: dict[str, str] = {}
        ticket_records: dict[str, list[TicketRecord]] = {}
        link_records: dict[str, list[LinkRecord]] = {}
        cursors = []
        errors: dict[str, str] = {}

        parent_path = snap.active_path(ws.paths)
        if parent_path is not None and not full and _schema_version(parent_path) != SCHEMA_VERSION:
            log("index schema changed — rebuilding the whole snapshot")
            full = True
        # without a parent to copy from, incremental cursors would lose history
        reset_cursors = full or parent_path is None

        # ---------------------------------------------------------------- fetch
        for source in ws.config.sources:
            try:
                conn = make_connector(source, ctx)
                for unit in conn.discover():
                    cursor = None if reset_cursors else _cursor(ws, source.id, unit.unit_id)
                    for batch in conn.fetch(unit, cursor):
                        for rec in batch.records:
                            if isinstance(rec, RepoRecord):
                                repos.append((rec, source))
                            elif isinstance(rec, DocumentRecord):
                                doc_records.setdefault(source.id, []).append(rec)
                            elif isinstance(rec, TicketRecord):
                                ticket_records.setdefault(source.id, []).append(rec)
                            elif isinstance(rec, LinkRecord):
                                link_records.setdefault(source.id, []).append(rec)
                        if source.type in DOC_SOURCE_TYPES or source.type == "ticketfile":
                            doc_digests[source.id] = batch.next_cursor.value or ""
                        cursors.append(batch.next_cursor)
            except Exception as e:  # keep going; the failing source keeps its previous index
                errors[source.id] = str(e)
                log(f"[error] {source.id}: {e}")

        docs = {sid: (digest, doc_records.get(sid, [])) for sid, digest in doc_digests.items()
                if ws.config.source(sid).type in DOC_SOURCE_TYPES}

        # ---------------------------------------------------------------- build
        parent_id = snap.active_snapshot_id(ws.paths)
        snapshot_id = new_snapshot_id()
        building = ws.paths.building_dir / f"{snapshot_id}.sqlite.building"
        ws.paths.building_dir.mkdir(parents=True, exist_ok=True)
        snap.record_status(ws.state, snapshot_id, "building", parent=parent_id)
        conn = snap.copy_from(parent_path, building) if (parent_path and not full) else snap.create_empty(building)
        builder = SnapshotBuilder(conn, ws.config, ws.git, log)
        failed_sources = set(errors)
        try:
            conn.execute("BEGIN")
            configured_git = {s.id for s in ws.config.sources if s.type == "git"}
            keep = {r.repo_key for r, _ in repos}
            # repos of sources that failed to fetch keep their previous index
            keep |= {k for (k, sid) in conn.execute("SELECT repo_key, source_id FROM repos")
                     if sid in failed_sources and sid in configured_git}
            builder.drop_repos_not_in(keep)
            changed = False
            for rec, source in repos:
                if not full and builder.existing_repo_commit(rec.repo_key) == rec.head_commit:
                    builder.stats.repos_kept.append(rec.repo_key)
                    continue
                log(f"indexing {rec.repo_key}@{rec.head_commit[:10]} …")
                builder.index_repo(rec, source)
                changed = True

            configured_docs = {s.id for s in ws.config.sources if s.type in DOC_SOURCE_TYPES}
            # a doc source that failed to fetch keeps its previous pages
            configured_docs |= {sid for sid in failed_sources}
            builder.drop_doc_sources_not_in(configured_docs)
            for sid, (digest, records) in docs.items():
                if not full and builder.doc_source_digest(sid) == digest:
                    continue
                log(f"indexing documents of {sid} ({len(records)} files) …")
                builder.index_documents(sid, digest, records)
                changed = True

            ticket_types = TICKET_SOURCE_TYPES
            builder.drop_ticket_sources_not_in({s.id for s in ws.config.sources if s.type in ticket_types})
            for source in ws.config.sources:
                if source.type not in ticket_types or source.id in failed_sources:
                    continue
                tickets, links = ticket_records.get(source.id, []), link_records.get(source.id, [])
                if source.type == "ticketfile":  # whole-file replace when the export changed
                    digest = doc_digests.get(source.id, "")
                    if not full and builder.doc_source_digest(source.id) == digest:
                        continue
                    builder.drop_ticket_source(source.id)
                    builder.meta_set(f"source_digest:{source.id}", digest)
                elif not tickets and not links:
                    continue
                log(f"indexing tickets of {source.id} ({len(tickets)} tickets, {len(links)} links) …")
                builder.upsert_tickets(source.id, tickets, links)
                changed = True

            if builder.index_vault(ws.paths.vault, force=full):
                changed = True
            changed = changed or bool(builder.stats.repos_removed) or full or parent_path is None
            if not changed:
                conn.execute("ROLLBACK")
                conn.close()
                os.unlink(building)
                ws.state.execute("DELETE FROM snapshots WHERE snapshot_id=?", (snapshot_id,))
                _save_cursors(ws, cursors, errors)
                return SyncResult(parent_id, builder.stats.as_dict(), errors=errors, unchanged=True)
            builder.link_http()
            builder.link_tickets()
            builder.finalize_meta(snapshot_id, parent_id)
            conn.execute("COMMIT")

            parent_conn = snap.open_readonly(parent_path) if parent_path else None
            try:
                validation = snap.validate(conn, parent_conn, min_ratio=ws.config.indexing.min_file_ratio,
                                           force=force)
            finally:
                if parent_conn is not None:
                    parent_conn.close()
            conn.close()
            snap.record_status(ws.state, snapshot_id, "validated")
            snap.activate(ws.paths, building, snapshot_id)
            snap.record_status(ws.state, snapshot_id, "active", stats=builder.stats.as_dict())
            _save_cursors(ws, cursors, errors)
            snap.retain(ws.paths, ws.state, ws.config.snapshot_retention)
            return SyncResult(snapshot_id, builder.stats.as_dict(), validation, errors)
        except Exception as e:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            conn.close()
            if building.exists():
                os.unlink(building)
            snap.record_status(ws.state, snapshot_id, "failed", error=str(e))
            raise


def _schema_version(path) -> int | None:
    try:
        c = snap.open_readonly(path)
        try:
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            return int(row[0]) if row else None
        finally:
            c.close()
    except Exception:
        return None


def _save_cursors(ws: Workspace, cursors: list, errors: dict[str, str]) -> None:
    for c in cursors:
        ws.state.execute(
            "INSERT INTO sync_cursors(source_id, unit_id, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(source_id, unit_id) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (c.source_id, c.unit_id, c.value, iso(c.updated_at)))
    for sid in {s.id for s in ws.config.sources}:
        ws.state.execute("UPDATE sources SET last_check=?, last_error=? WHERE source_id=?",
                         (iso(), errors.get(sid), sid))


def _cursor(ws: Workspace, source_id: str, unit_id: str):
    from .connectors.base import SyncCursor

    row = ws.state.execute("SELECT value, updated_at FROM sync_cursors WHERE source_id=? AND unit_id=?",
                           (source_id, unit_id)).fetchone()
    if row is None:
        return None
    return SyncCursor(source_id=source_id, unit_id=unit_id, value=row["value"], updated_at=row["updated_at"])
