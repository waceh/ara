"""Outbound-connection guard and audit log (P0 §12.2).

Every network access ARA performs goes through EgressGuard.check(). In 'strict' mode a host that
is not a registered source host, an explicitly allowed host, or the local LLM host is refused
before any connection is attempted. Every decision is written to state.egress_log and to
audit/egress-YYYYMMDD.jsonl.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ..config.models import EgressConfig
from ..util import iso, utcnow


class EgressDenied(Exception):
    pass


_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)")


def host_of(url: str) -> str | None:
    """Return the network host of a git/http URL, or None for a local path / file:// URL."""
    if url.startswith("file://"):
        return None
    if "://" in url:
        return (urlparse(url).hostname or "").lower() or None
    m = _SCP_RE.match(url)  # git@github.com:owner/repo.git
    if m and not Path(url).expanduser().exists():
        return m.group(1).lower()
    return None


@dataclass
class EgressGuard:
    config: EgressConfig
    source_hosts: set[str] = field(default_factory=set)
    state: sqlite3.Connection | None = None
    audit_dir: Path | None = None

    def allowed_hosts(self) -> set[str]:
        hosts = {h.lower() for h in self.config.allow_hosts}
        hosts |= {h.lower() for h in self.config.llm_hosts}
        return hosts | {h.lower() for h in self.source_hosts}

    def check(self, host: str | None, *, purpose: str, method: str | None = None,
              source_id: str | None = None) -> None:
        if host is None:  # local filesystem access is not egress
            return
        host = host.lower()
        allowed = host in self.allowed_hosts()
        self._log(host, purpose, method, source_id, allowed or self.config.policy == "audit_only")
        if not allowed and self.config.policy == "strict":
            raise EgressDenied(
                f"outbound connection to '{host}' ({purpose}) blocked by egress policy 'strict'. "
                f"Register it as a source or add it to egress.allow_hosts."
            )

    def _log(self, host: str, purpose: str, method: str | None, source_id: str | None,
             allowed: bool) -> None:
        at = iso()
        if self.state is not None:
            self.state.execute(
                "INSERT INTO egress_log(at, host, method, purpose, allowed, source_id) "
                "VALUES (?,?,?,?,?,?)",
                (at, host, method, purpose, int(allowed), source_id),
            )
        if self.audit_dir is not None:
            self.audit_dir.mkdir(parents=True, exist_ok=True)
            path = self.audit_dir / f"egress-{utcnow().strftime('%Y%m%d')}.jsonl"
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": at, "host": host, "method": method, "purpose": purpose,
                                    "allowed": allowed, "source_id": source_id},
                                   ensure_ascii=False) + "\n")
