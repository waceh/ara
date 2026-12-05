"""Git connector: keeps a bare mirror per repository and reports its default-branch head.

File contents are not copied into records; the index builder reads blobs straight from the
mirror (P0 §4.3).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar, Iterator

from ..config.models import GitSource
from ..net.egress import host_of
from ..secrets import resolve
from ..util import utcnow
from .base import CheckResult, ConnectorContext, FetchBatch, RepoRecord, SourceUnit, SyncCursor


def repo_key_of(url: str) -> str:
    """git@github.com:acme/api.git -> github.com/acme/api ; /path/to/repo -> local/repo"""
    u = url.strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    host = host_of(url)
    if host is None:
        path = u[len("file://"):] if u.startswith("file://") else u
        return f"local/{Path(path).expanduser().name.lower()}"
    if "://" in u:
        rest = u.split("://", 1)[1]
        rest = rest.split("@", 1)[-1]
        hostport, _, path = rest.partition("/")
        return f"{host}/{path}".lower()
    path = u.split(":", 1)[1]
    return f"{host}/{path.lstrip('/')}".lower()


class GitConnector:
    type: ClassVar[str] = "git"

    def __init__(self, config: GitSource, ctx: ConnectorContext):
        self.cfg = config
        self.ctx = ctx
        self.repo_key = repo_key_of(config.url)
        self.mirror = ctx.paths.git_mirror(self.repo_key)

    # -------------------------------------------------------------- helpers

    def _url(self) -> str:
        u = self.cfg.url
        if host_of(u) is None and not u.startswith("file://"):
            return str(Path(u).expanduser().resolve())
        return u

    def _token(self) -> str | None:
        return resolve(self.cfg.auth) if self.cfg.auth else None

    def _remote(self, args: list[str], purpose: str, cwd: Path | None = None) -> bytes:
        return self.ctx.git.remote(args, url=self._url(), purpose=purpose, source_id=self.cfg.id,
                                   cwd=cwd, token=self._token(), user=self.cfg.auth_user)

    def _default_branch(self) -> str:
        if self.cfg.branch != "auto":
            return self.cfg.branch
        try:
            ref = self.ctx.git.run(["symbolic-ref", "HEAD"], cwd=self.mirror).decode().strip()
            branch = ref.removeprefix("refs/heads/")
            self.ctx.git.run(["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"], cwd=self.mirror)
            return branch
        except Exception:
            pass
        for cand in ("main", "master"):
            try:
                self.ctx.git.run(["rev-parse", "--verify", f"refs/heads/{cand}^{{commit}}"], cwd=self.mirror)
                return cand
            except Exception:
                continue
        raise RuntimeError(f"{self.repo_key}: cannot determine default branch; set 'branch' in ara.yaml")

    def ensure_mirror(self) -> None:
        """Bare mirror with branches and tags only (no refs/pull/*, which can be huge on GitHub)."""
        self.mirror.parent.mkdir(parents=True, exist_ok=True)
        fresh = not (self.mirror / "HEAD").exists()
        if fresh:
            self.ctx.log(f"cloning {self.repo_key} …")
            self.ctx.git.run(["init", "--bare", "--quiet", str(self.mirror)])
            self.ctx.git.run(["remote", "add", "origin", self._url()], cwd=self.mirror)
            self.ctx.git.run(["config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/heads/*"],
                             cwd=self.mirror)
            self.ctx.git.run(["config", "--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*"], cwd=self.mirror)
        else:
            self.ctx.log(f"fetching {self.repo_key} …")
            # always fetch from the configured URL (it may have been edited in ara.yaml)
            self.ctx.git.run(["remote", "set-url", "origin", self._url()], cwd=self.mirror)
        purpose = "git_clone" if fresh else "git_fetch"
        self._remote(["fetch", "--prune", "--quiet", "origin"], purpose=purpose, cwd=self.mirror)
        if fresh or self.cfg.branch == "auto":
            out = self._remote(["ls-remote", "--symref", "origin", "HEAD"], purpose="git_check", cwd=self.mirror)
            m = re.search(rb"ref: refs/heads/(\S+)\s+HEAD", out)
            if m:
                self.ctx.git.run(["symbolic-ref", "HEAD", f"refs/heads/{m.group(1).decode()}"], cwd=self.mirror)

    def ensure_commit(self, sha: str) -> None:
        """Make sure a commit exists in the mirror (fetch it directly if it is not on a branch)."""
        try:
            self.ctx.git.run(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=self.mirror)
        except Exception:
            self._remote(["fetch", "--quiet", "origin", sha], purpose="git_fetch", cwd=self.mirror)

    # -------------------------------------------------------------- interface

    def check(self) -> CheckResult:
        try:
            out = self._remote(["ls-remote", "--symref", self._url(), "HEAD"], purpose="git_check")
            m = re.search(rb"ref: refs/heads/(\S+)\s+HEAD", out)
            branch = m.group(1).decode() if m else None
            return CheckResult(ok=True, message=f"reachable (default branch: {branch or 'unknown'})",
                               details={"repo_key": self.repo_key, "default_branch": branch})
        except Exception as e:
            return CheckResult(ok=False, message=str(e))

    def discover(self) -> list[SourceUnit]:
        return [SourceUnit(source_id=self.cfg.id, unit_id=self.repo_key, label=self.repo_key)]

    def fetch(self, unit: SourceUnit, cursor: SyncCursor | None) -> Iterator[FetchBatch]:
        self.ensure_mirror()
        branch = self._default_branch()
        head = self.ctx.git.run(["rev-parse", f"refs/heads/{branch}^{{commit}}"], cwd=self.mirror).decode().strip()
        now = utcnow()
        record = RepoRecord(source_id=self.cfg.id, external_id=self.repo_key, uri=self.cfg.url,
                            updated_at=now, repo_key=self.repo_key, clone_url=self.cfg.url,
                            default_branch=branch, head_commit=head, mirror_path=self.mirror)
        yield FetchBatch(records=[record], next_cursor=SyncCursor(
            source_id=self.cfg.id, unit_id=unit.unit_id, value=head, updated_at=now))
