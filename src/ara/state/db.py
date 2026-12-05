"""State database (mutable, WAL). Migrations tracked with PRAGMA user_version."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path


def _migrations() -> list[tuple[int, str]]:
    out = []
    for entry in resources.files("ara.state.migrations").iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            out.append((int(name[:4]), entry.read_text(encoding="utf-8")))
    return sorted(out)


def connect(path: Path) -> sqlite3.Connection:
    # shared by `ara serve` worker threads; sqlite3.threadsafety == 3 (serialized) on supported builds
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=sqlite3.threadsafety != 3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, sql in _migrations():
        if version > current:
            conn.execute("BEGIN")
            try:
                for stmt in _split(sql):
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version={version}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            current = version
    return current


def _split(sql: str) -> list[str]:
    """Split a migration file into statements (no semicolons inside our DDL bodies)."""
    stmts, buf = [], []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        buf.append(line)
        if line.rstrip().endswith(";"):
            stmt = "\n".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
    tail = "\n".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts
