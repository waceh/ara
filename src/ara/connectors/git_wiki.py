"""Git-backed wiki (GitHub / GitLab / Gitea `<repo>.wiki.git`): Markdown pages at the default branch.

Reuses the guarded bare-mirror logic of the git connector; pages are read straight from the mirror.
The cursor is the head commit, so an unchanged wiki does not rebuild the snapshot.
"""

from __future__ import annotations

from fnmatch import fnmatch
from typing import ClassVar, Iterator

from ..config.models import GitSource, GitWikiSource
from ..parse.markdown import title_of
from ..util import utcnow
from .base import CheckResult, ConnectorContext, DocumentRecord, FetchBatch, SourceUnit, SyncCursor
from .git import GitConnector


class GitWikiConnector:
    type: ClassVar[str] = "git_wiki"

    def __init__(self, config: GitWikiSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.git = GitConnector(GitSource(id=config.id, type="git", url=config.url, auth=config.auth,
                                          auth_user=config.auth_user), ctx)

    def check(self) -> CheckResult:
        return self.git.check()

    def discover(self) -> list[SourceUnit]:
        return [SourceUnit(source_id=self.cfg.id, unit_id=self.git.repo_key, label=self.git.repo_key)]

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        self.git.ensure_mirror()
        branch = self.git._default_branch()
        mirror = self.git.mirror
        run = self.ctx.git.run
        head = run(["rev-parse", f"refs/heads/{branch}^{{commit}}"], cwd=mirror).decode().strip()
        docs = []
        names = run(["ls-tree", "-r", "-z", "--name-only", head], cwd=mirror).decode("utf-8", "replace")
        web = self.cfg.url[:-4] if self.cfg.url.endswith(".git") else self.cfg.url
        for rel in filter(None, names.split("\0")):
            if not any(fnmatch(c, g) for g in self.cfg.include for c in (rel, "/" + rel)):
                continue
            text = run(["show", f"{head}:{rel}"], cwd=mirror).decode("utf-8", "replace")
            stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            docs.append(DocumentRecord(
                source_id=self.cfg.id, external_id=rel, uri=f"{web}/{stem}", updated_at=utcnow(),
                title=title_of(text, stem.replace("-", " ")), path=rel.split("/")[:-1], body_markdown=text))
        yield FetchBatch(records=docs, next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=head, updated_at=utcnow()))
