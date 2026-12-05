"""GitHub issues + merged pull requests connector (REST v3, works with GitHub Enterprise).

Tickets:  every closed issue and every merged PR  (key = owner/name#N, lower-case path)
Links:    merged PR  -> its merge_commit_sha                       (evidence pr_merge, 0.95)
          issue      -> merge_commit_sha of a PR that closes it    (evidence pr_issue_link, 1.0)
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import ClassVar, Iterator
from urllib.parse import urlencode, urlparse

from ..config.models import GitHubIssuesSource
from ..history.linking import github_ref
from ..net.http import GuardedHttp, next_link
from ..secrets import resolve
from ..util import utcnow
from .base import CheckResult, ConnectorContext, FetchBatch, LinkRecord, SourceUnit, SyncCursor, TicketRecord

_CLOSES_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:([\w.-]+/[\w.-]+))?#(\d+)")


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def api_host(api_url: str) -> str | None:
    return urlparse(api_url).hostname


class GitHubIssuesConnector:
    type: ClassVar[str] = "github_issues"

    def __init__(self, config: GitHubIssuesSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.http = GuardedHttp(ctx.guard)
        web_host = "github.com" if "api.github.com" in config.api_url else (api_host(config.api_url) or "github")
        self.repo_key = f"{web_host}/{config.repo}".lower()

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        token = resolve(self.cfg.auth) if self.cfg.auth else None
        if token:
            h["Authorization"] = f"Bearer {token}"
        return h

    def _get(self, path: str, params: dict | None = None):
        url = f"{self.cfg.api_url.rstrip('/')}{path}"
        if params:
            url += "?" + urlencode(params)
        return self.http.get_json(url, headers=self._headers(), purpose="tickets_fetch", source_id=self.cfg.id)

    def _pages(self, path: str, params: dict) -> Iterator[list[dict]]:
        """Follow the Link: rel="next" header (works for large repos where ?page=N is rejected)."""
        url: str | None = f"{self.cfg.api_url.rstrip('/')}{path}?{urlencode(params)}"
        while url:
            data, headers = self.http.get_json_with_headers(url, headers=self._headers(), purpose="tickets_fetch",
                                                            source_id=self.cfg.id)
            if not data:
                return
            yield data
            url = next_link(headers)

    def check(self) -> CheckResult:
        try:
            info = self._get(f"/repos/{self.cfg.repo}")
            return CheckResult(ok=True, message=f"reachable ({info.get('full_name')}, "
                                                f"default branch {info.get('default_branch')})")
        except Exception as e:
            return CheckResult(ok=False, message=str(e))

    def discover(self) -> list[SourceUnit]:
        return [SourceUnit(source_id=self.cfg.id, unit_id=self.cfg.repo.lower(), label=self.cfg.repo)]

    def _key(self, number: int) -> str:
        return github_ref(self.repo_key, number)

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        floor = utcnow() - timedelta(days=self.cfg.since_days)
        since = _dt(cursor.value) if cursor and cursor.value else floor
        newest = since
        tickets: list[TicketRecord] = []
        links: list[LinkRecord] = []
        prs: dict[int, dict] = {}

        # 1) merged pull requests (sorted by update time, newest first; stop at the cursor)
        seen = 0
        for batch in self._pages(f"/repos/{self.cfg.repo}/pulls",
                                 {"state": "closed", "sort": "updated", "direction": "desc", "per_page": 100}):
            stop = False
            for pr in batch:
                updated = _dt(pr.get("updated_at"))
                if updated and updated < since:
                    stop = True
                    break
                seen += 1
                newest = max(newest, updated or newest)
                if pr.get("merged_at") and pr.get("merge_commit_sha"):
                    prs[pr["number"]] = pr
            if stop or seen >= self.cfg.max_items:
                break

        for n, pr in prs.items():
            body = pr.get("body") or ""
            tickets.append(TicketRecord(
                source_id=self.cfg.id, external_id=str(pr["id"]), uri=pr["html_url"],
                updated_at=_dt(pr["updated_at"]), key=self._key(n), type="pull_request", status="merged",
                status_category="done", resolved_at=_dt(pr["merged_at"]), summary=pr.get("title") or "",
                description_markdown=body, labels=[lb["name"] for lb in pr.get("labels", [])]))
            links.append(LinkRecord(source_id=self.cfg.id, external_id=f"pr{n}", uri=pr["html_url"],
                                    updated_at=_dt(pr["updated_at"]), ticket_key=self._key(n), repo_key=self.repo_key,
                                    pr_number=n, commit_shas=[pr["merge_commit_sha"]], evidence="pr_merge"))
            for m in _CLOSES_RE.finditer(f"{pr.get('title') or ''}\n{body}"):
                other_repo, num = m.group(1), int(m.group(2))
                if other_repo and other_repo.lower() != self.cfg.repo.lower():
                    continue
                links.append(LinkRecord(source_id=self.cfg.id, external_id=f"pr{n}-i{num}", uri=pr["html_url"],
                                        updated_at=_dt(pr["updated_at"]), ticket_key=self._key(num),
                                        repo_key=self.repo_key, pr_number=n,
                                        commit_shas=[pr["merge_commit_sha"]], evidence="pr_issue_link"))

        # 2) closed issues (the issues endpoint also lists PRs; skip those)
        seen = 0
        for batch in self._pages(f"/repos/{self.cfg.repo}/issues", {
                "state": "closed", "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "per_page": 100}):
            for it in batch:
                seen += 1
                if "pull_request" in it:
                    continue
                newest = max(newest, _dt(it.get("updated_at")) or newest)
                tickets.append(TicketRecord(
                    source_id=self.cfg.id, external_id=str(it["id"]), uri=it["html_url"],
                    updated_at=_dt(it["updated_at"]), key=self._key(it["number"]), type="issue",
                    status=it.get("state_reason") or "closed", status_category="done",
                    resolved_at=_dt(it.get("closed_at")), summary=it.get("title") or "",
                    description_markdown=it.get("body") or "", labels=[lb["name"] for lb in it.get("labels", [])]))
            if seen >= self.cfg.max_items:
                break

        yield FetchBatch(records=[*tickets, *links], next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=newest.strftime("%Y-%m-%dT%H:%M:%SZ"),
            updated_at=utcnow()))
