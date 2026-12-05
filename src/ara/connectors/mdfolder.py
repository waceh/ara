"""Local Markdown folder connector."""

from __future__ import annotations

from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import ClassVar, Iterator

from ..config.models import MdFolderSource
from ..parse.markdown import title_of
from ..util import sha256_text, utcnow
from .base import CheckResult, ConnectorContext, DocumentRecord, FetchBatch, SourceUnit, SyncCursor



def _match(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch(c, g) for g in patterns for c in (rel, "/" + rel))


class MdFolderConnector:
    type: ClassVar[str] = "mdfolder"

    def __init__(self, config: MdFolderSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.root = Path(config.path).expanduser().resolve()

    def check(self) -> CheckResult:
        if not self.root.is_dir():
            return CheckResult(ok=False, message=f"not a directory: {self.root}")
        n = sum(1 for _ in self._files())
        return CheckResult(ok=True, message=f"{n} markdown files", details={"files": n})

    def discover(self) -> list[SourceUnit]:
        return [SourceUnit(source_id=self.cfg.id, unit_id=str(self.root), label=str(self.root))]

    def _files(self) -> Iterator[Path]:
        for p in sorted(self.root.rglob("*")):
            if not p.is_file() or any(part.startswith(".") for part in p.relative_to(self.root).parts):
                continue
            rel = p.relative_to(self.root).as_posix()
            if _match(rel, self.cfg.include) and not _match(rel, self.cfg.exclude):
                yield p

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        batch: list[DocumentRecord] = []
        digest_parts = []
        for p in self._files():
            rel = p.relative_to(self.root).as_posix()
            text = p.read_text(encoding="utf-8", errors="replace")
            digest_parts.append(f"{rel}:{sha256_text(text)}")
            batch.append(DocumentRecord(
                source_id=self.cfg.id, external_id=rel, uri=str(p),
                updated_at=datetime.fromtimestamp(p.stat().st_mtime, UTC).replace(microsecond=0),
                title=title_of(text, p.stem), path=rel.split("/")[:-1], body_markdown=text))
        # A single batch: the folder is re-read as a whole; the cursor is the content digest.
        digest = sha256_text("\n".join(digest_parts))
        yield FetchBatch(records=batch, next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=digest, updated_at=utcnow()))
