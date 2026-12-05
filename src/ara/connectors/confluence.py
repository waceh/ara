"""Confluence connector: pages of the configured spaces, storage format converted to Markdown.

Uses GET /rest/api/content?spaceKey=…&type=page&expand=body.storage,version,ancestors,metadata.labels
and follows `_links.next` (works on Cloud — url ends with /wiki — and on Server/Data Center).
The whole space set is re-read each sync; the cursor is a digest of (page id, version) so an
unchanged wiki does not rebuild the snapshot.
"""

from __future__ import annotations

from typing import ClassVar, Iterator

from ..config.models import ConfluenceSource
from ..net.http import GuardedHttp
from ..text.markup import storage_to_md
from ..util import sha256_text, utcnow
from .atlassian import AtlassianClient, parse_dt
from .base import CheckResult, ConnectorContext, DocumentRecord, FetchBatch, SourceUnit, SyncCursor

EXPAND = "body.storage,version,ancestors,metadata.labels"


class ConfluenceConnector:
    type: ClassVar[str] = "confluence"

    def __init__(self, config: ConfluenceSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.api = AtlassianClient(GuardedHttp(ctx.guard), config.url, config.auth, config.auth_user, config.id)

    def check(self) -> CheckResult:
        try:
            for s in self.cfg.spaces:
                self.api.get(f"/rest/api/space/{s}", purpose="docs_check")
            return CheckResult(ok=True, message=f"reachable ({len(self.cfg.spaces)} spaces)")
        except Exception as e:
            return CheckResult(ok=False, message=str(e))

    def discover(self) -> list[SourceUnit]:
        label = ",".join(self.cfg.spaces)
        return [SourceUnit(source_id=self.cfg.id, unit_id=label, label=label)]

    def _pages(self, space: str) -> Iterator[dict]:
        data = self.api.get("/rest/api/content", {"spaceKey": space, "type": "page", "expand": EXPAND,
                                                  "limit": 50, "start": 0}, purpose="docs_fetch")
        while True:
            yield from data.get("results", [])
            nxt = (data.get("_links") or {}).get("next")
            if not nxt:
                return
            base = (data.get("_links") or {}).get("base") or self.cfg.url
            url = nxt if nxt.startswith("http") else base.rstrip("/") + nxt
            if not nxt.startswith("http") and base.rstrip("/").endswith("/wiki") and nxt.startswith("/wiki/"):
                url = base.rstrip("/")[: -len("/wiki")] + nxt
            data = self.api.get(url, purpose="docs_fetch")

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        docs: list[DocumentRecord] = []
        digest_parts = []
        for space in self.cfg.spaces:
            for pg in self._pages(space):
                if len(docs) >= self.cfg.max_pages:
                    break
                version = pg.get("version") or {}
                body = ((pg.get("body") or {}).get("storage") or {}).get("value", "")
                webui = (pg.get("_links") or {}).get("webui", "")
                labels = [lb.get("name", "") for lb in
                          ((pg.get("metadata") or {}).get("labels") or {}).get("results", [])]
                digest_parts.append(f"{pg['id']}:{version.get('number', 0)}")
                docs.append(DocumentRecord(
                    source_id=self.cfg.id, external_id=f"{space}/{pg['id']}",
                    uri=(self.cfg.url + webui) if webui else f"{self.cfg.url}/pages/{pg['id']}",
                    updated_at=parse_dt(version.get("when")) or utcnow(), title=pg.get("title", ""),
                    path=[space, *[a.get("title", "") for a in pg.get("ancestors", []) or []]],
                    labels=labels, body_markdown=f"# {pg.get('title', '')}\n\n{storage_to_md(body)}"))
        yield FetchBatch(records=docs, next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=sha256_text("\n".join(sorted(digest_parts))),
            updated_at=utcnow()))
