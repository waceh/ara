"""Standard records and the Connector interface (P0 §4, §5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, ClassVar, Iterator, Literal, Protocol

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from ..net.egress import EgressGuard
    from ..net.git import GuardedGit
    from ..paths import WorkspacePaths


class RecordBase(BaseModel):
    schema_version: int = 1
    source_id: str
    external_id: str
    uri: str
    updated_at: datetime
    acl: list[str] = []
    deleted: bool = False


class RepoRecord(RecordBase):
    kind: Literal["repo"] = "repo"
    repo_key: str
    clone_url: str
    default_branch: str
    head_commit: str
    mirror_path: Path


class ChangedFile(BaseModel):
    path: str
    status: Literal["A", "M", "D", "R", "C", "T"]
    old_path: str | None = None
    additions: int | None = None
    deletions: int | None = None


class CommitRecord(RecordBase):
    kind: Literal["commit"] = "commit"
    repo_key: str
    sha: str
    parents: list[str]
    author_time: datetime
    message: str
    branch_hints: list[str] = []
    changed_files: list[ChangedFile] = []
    is_merge_to_default: bool = False
    merge_parent_sha: str | None = None


class DocumentRecord(RecordBase):
    kind: Literal["document"] = "document"
    title: str
    path: list[str] = []
    labels: list[str] = []
    body_markdown: str
    links: list[str] = []


class TicketLink(BaseModel):
    type: str
    target: str


class TicketRecord(RecordBase):
    kind: Literal["ticket"] = "ticket"
    key: str
    type: str | None = None
    status: str | None = None
    status_category: Literal["todo", "in_progress", "done", "unknown"] = "unknown"
    resolved_at: datetime | None = None
    summary: str
    description_markdown: str = ""
    acceptance_markdown: str | None = None
    components: list[str] = []
    labels: list[str] = []
    links: list[TicketLink] = []


class LinkRecord(RecordBase):
    kind: Literal["link"] = "link"
    ticket_key: str
    repo_key: str
    pr_number: int | None = None
    commit_shas: list[str] = []
    evidence: Literal["pr_issue_link", "pr_merge", "jira_dev_panel", "commit_message", "branch_name"]


Record = Annotated[RepoRecord | CommitRecord | DocumentRecord | TicketRecord | LinkRecord,
                   Field(discriminator="kind")]


class SyncCursor(BaseModel):
    source_id: str
    unit_id: str
    value: str | None = None
    updated_at: datetime


class SourceUnit(BaseModel):
    source_id: str
    unit_id: str          # repo_key, space key, folder path …
    label: str


class FetchBatch(BaseModel):
    records: list[Record]
    next_cursor: SyncCursor


class CheckResult(BaseModel):
    ok: bool
    message: str
    details: dict = {}


@dataclass
class ConnectorContext:
    paths: "WorkspacePaths"
    guard: "EgressGuard"
    git: "GuardedGit"
    log: object  # callable(str) -> None


class Connector(Protocol):
    type: ClassVar[str]

    def check(self) -> CheckResult: ...

    def discover(self) -> list[SourceUnit]: ...

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]: ...
