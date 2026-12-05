"""Session recording shared by all channels (P0 appendix E.7)."""

from __future__ import annotations

import json

from ..util import iso, new_id, utcnow


def start(state, *, channel: str, client: str | None = None, title: str | None = None,
          user_id: str | None = None) -> str:
    sid = new_id("ses")
    state.execute("INSERT INTO sessions(session_id, user_id, started_at, title, channel, client) VALUES (?,?,?,?,?,?)",
                  (sid, user_id, iso(utcnow()), (title or "")[:200] or None, channel, client))
    return sid


def add(state, session_id: str, role: str, content: str, *, run_id: str | None = None,
        context_ids: list[str] | None = None) -> int:
    cur = state.execute("INSERT INTO messages(session_id, role, content, run_id, created_at, context_ids) "
                        "VALUES (?,?,?,?,?,?)", (session_id, role, content, run_id, iso(utcnow()),
                                                 json.dumps(context_ids or [])))
    mid = cur.lastrowid
    state.execute("INSERT INTO messages_fts(rowid, content) VALUES (?,?)", (mid, content))
    return mid


def enabled(ws, channel: str) -> bool:
    return channel in ws.config.sessions.record_channels
