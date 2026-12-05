"""Offline ticket export connector (JSON array or JSONL). Useful for air-gapped Jira exports."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, Iterator

from ..config.models import TicketFileSource
from ..util import sha256_text, utcnow
from .base import CheckResult, ConnectorContext, FetchBatch, SourceUnit, SyncCursor, TicketRecord

_DONE = {"done", "closed", "close", "resolved", "approved", "released", "fixed", "merged", "완료", "종료"}


def _dt(v) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


class TicketFileConnector:
    type: ClassVar[str] = "ticketfile"

    def __init__(self, config: TicketFileSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.path = Path(config.path).expanduser().resolve()

    def _rows(self) -> tuple[list[dict], str]:
        text = self.path.read_text(encoding="utf-8")
        stripped = text.lstrip()
        if stripped.startswith("["):
            rows = json.loads(text)
        else:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return rows, sha256_text(text)

    def check(self) -> CheckResult:
        try:
            rows, _ = self._rows()
            return CheckResult(ok=True, message=f"{len(rows)} tickets")
        except Exception as e:
            return CheckResult(ok=False, message=str(e))

    def discover(self) -> list[SourceUnit]:
        return [SourceUnit(source_id=self.cfg.id, unit_id=str(self.path), label=str(self.path))]

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        rows, digest = self._rows()
        c = self.cfg
        tickets = []
        for r in rows:
            key = str(r.get(c.key_field) or "").strip()
            if not key:
                continue
            status = str(r.get(c.status_field) or "")
            resolved = _dt(r.get(c.resolved_field))
            tickets.append(TicketRecord(
                source_id=c.id, external_id=key,
                uri=c.url_template.format(key=key) if c.url_template else f"ticket:{key}",
                updated_at=resolved or utcnow(), key=key, type=r.get("type"), status=status or None,
                status_category="done" if status.lower() in _DONE or resolved else "unknown",
                resolved_at=resolved, summary=str(r.get(c.summary_field) or ""),
                description_markdown=str(r.get(c.description_field) or ""),
                labels=list(r.get("labels") or [])))
        yield FetchBatch(records=tickets, next_cursor=SyncCursor(
            source_id=c.id, unit_id=unit.unit_id, value=digest, updated_at=utcnow()))
