"""Snapshot lifecycle: create, copy, validate, activate, retain (P0 §6.2, §7)."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

from .. import SCHEMA_VERSION
from ..paths import WorkspacePaths
from ..util import iso


class SnapshotError(Exception):
    pass


class IndexBusy(SnapshotError):
    pass


@contextmanager
def index_lock(paths: WorkspacePaths):
    paths.index_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.index_lock, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise IndexBusy("another sync is already running for this workspace") from e
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def schema_sql() -> str:
    return resources.files("ara.index").joinpath("schema.sql").read_text(encoding="utf-8")


def _tune(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA cache_size=-65536")


def create_empty(path: Path) -> sqlite3.Connection:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path, isolation_level=None)
    _tune(conn)
    conn.executescript(schema_sql())
    return conn


def copy_from(parent: Path, path: Path) -> sqlite3.Connection:
    """Copy the active snapshot into a new building DB with the SQLite online backup API."""
    if path.exists():
        path.unlink()
    src = open_readonly(parent)
    dst = sqlite3.connect(path, isolation_level=None)
    try:
        src.backup(dst)
    finally:
        src.close()
    _tune(dst)
    return dst


def open_readonly(path: Path) -> sqlite3.Connection:
    real = os.path.realpath(path)  # pin the concrete snapshot file, not the symlink
    conn = sqlite3.connect(f"file:{real}?mode=ro", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def active_path(paths: WorkspacePaths) -> Path | None:
    p = paths.current_index
    return p if p.exists() else None


def active_snapshot_id(paths: WorkspacePaths) -> str | None:
    p = active_path(paths)
    if p is None:
        return None
    return Path(os.path.realpath(p)).stem


def validate(conn: sqlite3.Connection, parent: sqlite3.Connection | None, *,
             min_ratio: float, force: bool = False) -> dict:
    """The four mandatory checks before a snapshot may become active."""
    results: dict[str, object] = {}
    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
    results["integrity"] = ok
    if ok != "ok":
        raise SnapshotError(f"integrity_check failed: {ok}")

    version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    results["schema_version"] = version[0] if version else None
    if not version or int(version[0]) != SCHEMA_VERSION:
        raise SnapshotError(f"schema_version mismatch: {version and version[0]} != {SCHEMA_VERSION}")

    n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    n_fts = conn.execute("SELECT count(*) FROM search_fts").fetchone()[0]
    results["chunks"], results["fts_rows"] = n_chunks, n_fts
    if n_chunks != n_fts:
        raise SnapshotError(f"FTS rows ({n_fts}) do not match chunks ({n_chunks})")

    shrink = []
    if parent is not None:
        def per_source(c: sqlite3.Connection) -> dict[str, int]:
            out: dict[str, int] = {}
            for sid, n in c.execute("SELECT r.source_id, count(*) FROM files f JOIN repos r USING(repo_key) "
                                    "GROUP BY r.source_id"):
                out[sid] = n
            for sid, n in c.execute("SELECT source_id, count(*) FROM documents GROUP BY source_id"):
                out[sid] = out.get(sid, 0) + n
            return out

        before, after = per_source(parent), per_source(conn)
        for sid, n_before in before.items():
            if sid in after and n_before > 0 and after[sid] < n_before * min_ratio:
                shrink.append({"source_id": sid, "before": n_before, "after": after[sid]})
    results["shrink"] = shrink
    if shrink and not force:
        raise SnapshotError(
            "index shrank sharply compared with the active snapshot "
            f"({json.dumps(shrink)}); this usually means a source was unreachable. "
            "Re-run with --force if the shrink is expected.")
    return results


def activate(paths: WorkspacePaths, building_file: Path, snapshot_id: str) -> Path:
    final = paths.snapshots_dir / f"{snapshot_id}.sqlite"
    paths.snapshots_dir.mkdir(parents=True, exist_ok=True)
    os.replace(building_file, final)
    tmp_link = paths.index_dir / "current.sqlite.tmp"
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    os.symlink(os.path.relpath(final, paths.index_dir), tmp_link)
    os.replace(tmp_link, paths.current_index)  # atomic swap
    return final


def retain(paths: WorkspacePaths, state: sqlite3.Connection, keep: int) -> list[str]:
    """Keep the newest `keep` snapshot files; compress older retired ones to .zst."""
    import zstandard

    active = active_snapshot_id(paths)
    # newest first by build time (ids only have second precision)
    files = sorted(paths.snapshots_dir.glob("snap_*.sqlite"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    compressed = []
    for f in files[keep:]:
        if f.stem == active:
            continue
        target = f.with_suffix(".sqlite.zst")
        cctx = zstandard.ZstdCompressor(level=10)
        with f.open("rb") as src, target.open("wb") as dst:
            cctx.copy_stream(src, dst)
        f.unlink()
        compressed.append(f.stem)
        state.execute("UPDATE snapshots SET status='retired' WHERE snapshot_id=? AND status!='failed'", (f.stem,))
    return compressed


def record_status(state: sqlite3.Connection, snapshot_id: str, status: str, *, parent: str | None = None,
                  stats: dict | None = None, error: str | None = None) -> None:
    row = state.execute("SELECT 1 FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    if row is None:
        state.execute("INSERT INTO snapshots(snapshot_id, status, parent_snapshot_id, started_at) "
                      "VALUES (?,?,?,?)", (snapshot_id, status, parent, iso()))
    else:
        fields, args = ["status=?"], [status]
        if status in {"active", "failed", "validated"}:
            fields.append("finished_at=?")
            args.append(iso())
        if stats is not None:
            fields.append("stats=?")
            args.append(json.dumps(stats, ensure_ascii=False))
        if error is not None:
            fields.append("error=?")
            args.append(error)
        state.execute(f"UPDATE snapshots SET {', '.join(fields)} WHERE snapshot_id=?", (*args, snapshot_id))
    if status == "active":
        state.execute("UPDATE snapshots SET status='retired' WHERE status='active' AND snapshot_id!=?",
                      (snapshot_id,))
