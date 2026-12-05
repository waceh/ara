"""Jira connector (Cloud REST v3 and Server/Data Center REST v2).

Tickets come from JQL `project in (…) [AND <jql>] AND updated >= <cursor> ORDER BY updated ASC`.
- v3 (Cloud): GET /rest/api/3/search/jql, cursor pagination (nextPageToken), description in ADF
- v2 (Server/DC): GET /rest/api/2/search, startAt pagination, description in wiki markup

Ticket <-> commit links are not read from Jira (its development panel API is not public); they come
from commit messages / branch names that contain the issue key. The project keys configured here
are added to the key patterns automatically.
"""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar, Iterator

from ..config.models import JiraSource
from ..net.http import GuardedHttp
from ..text.markup import adf_to_md, jira_wiki_to_md
from ..util import utcnow
from .atlassian import AtlassianClient, parse_dt
from .base import CheckResult, ConnectorContext, FetchBatch, SourceUnit, SyncCursor, TicketLink, TicketRecord

FIELDS = ["summary", "description", "status", "issuetype", "resolutiondate", "updated", "labels", "components",
          "issuelinks", "parent"]
_CATEGORY = {"new": "todo", "indeterminate": "in_progress", "done": "done"}


class JiraConnector:
    type: ClassVar[str] = "jira"

    def __init__(self, config: JiraSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.api = AtlassianClient(GuardedHttp(ctx.guard), config.url, config.auth, config.auth_user, config.id)
        self.v = config.api_version

    def check(self) -> CheckResult:
        try:
            info = self.api.get(f"/rest/api/{self.v}/serverInfo", purpose="tickets_check")
            return CheckResult(ok=True, message=f"reachable ({info.get('deploymentType', 'server')} "
                                                f"{info.get('version', '')})")
        except Exception as e:
            return CheckResult(ok=False, message=str(e))

    def discover(self) -> list[SourceUnit]:
        label = ",".join(self.cfg.projects) or "jql"
        return [SourceUnit(source_id=self.cfg.id, unit_id=label, label=label)]

    def jql(self, since) -> str:
        parts = []
        if self.cfg.projects:
            parts.append("project in (" + ",".join(self.cfg.projects) + ")")
        if self.cfg.jql:
            parts.append(f"({self.cfg.jql})")
        parts.append(f'updated >= "{since.strftime("%Y-%m-%d %H:%M")}"')
        return " AND ".join(parts) + " ORDER BY updated ASC"

    def _issues(self, jql: str) -> Iterator[dict]:
        fields = ",".join(FIELDS + ([self.cfg.acceptance_field] if self.cfg.acceptance_field else []))
        seen = 0
        if self.v == "3":
            token = None
            while True:
                params = {"jql": jql, "fields": fields, "maxResults": 100}
                if token:
                    params["nextPageToken"] = token
                data = self.api.get("/rest/api/3/search/jql", params)
                for it in data.get("issues", []):
                    yield it
                    seen += 1
                    if seen >= self.cfg.max_items:
                        return
                token = data.get("nextPageToken")
                if not token or data.get("isLast"):
                    return
        else:
            start = 0
            while True:
                data = self.api.get("/rest/api/2/search", {"jql": jql, "fields": fields, "maxResults": 100,
                                                           "startAt": start})
                issues = data.get("issues", [])
                for it in issues:
                    yield it
                    seen += 1
                    if seen >= self.cfg.max_items:
                        return
                start += len(issues)
                if not issues or start >= int(data.get("total", 0)):
                    return

    def _text(self, value) -> str:
        if value is None:
            return ""
        if isinstance(value, dict):
            return adf_to_md(value)
        return jira_wiki_to_md(str(value))

    def to_record(self, it: dict) -> TicketRecord:
        f = it.get("fields", {}) or {}
        status = f.get("status") or {}
        cat = (status.get("statusCategory") or {}).get("key", "")
        links = []
        for ln in f.get("issuelinks", []) or []:
            typ = (ln.get("type") or {}).get("name", "relates")
            other = ln.get("outwardIssue") or ln.get("inwardIssue")
            if other and other.get("key"):
                links.append(TicketLink(type=typ, target=other["key"]))
        if (f.get("parent") or {}).get("key"):
            links.append(TicketLink(type="parent", target=f["parent"]["key"]))
        acc = f.get(self.cfg.acceptance_field) if self.cfg.acceptance_field else None
        return TicketRecord(
            source_id=self.cfg.id, external_id=str(it.get("id", it["key"])),
            uri=f"{self.cfg.url}/browse/{it['key']}", updated_at=parse_dt(f.get("updated")) or utcnow(),
            key=it["key"], type=(f.get("issuetype") or {}).get("name"), status=status.get("name"),
            status_category=_CATEGORY.get(cat, "unknown"), resolved_at=parse_dt(f.get("resolutiondate")),
            summary=f.get("summary") or "", description_markdown=self._text(f.get("description")),
            acceptance_markdown=self._text(acc) or None,
            components=[c.get("name", "") for c in f.get("components", []) or []],
            labels=list(f.get("labels", []) or []), links=links)

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        floor = utcnow() - timedelta(days=self.cfg.since_days)
        since = parse_dt(cursor.value) if cursor and cursor.value else floor
        newest = since
        tickets = []
        incremental = bool(cursor and cursor.value)
        for it in self._issues(self.jql(since)):
            rec = self.to_record(it)
            # JQL has minute resolution, so the last minute is read again: drop what is already indexed
            if incremental and rec.updated_at <= since:
                continue
            tickets.append(rec)
            newest = max(newest, rec.updated_at)
        yield FetchBatch(records=tickets, next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=newest.isoformat(), updated_at=utcnow()))
