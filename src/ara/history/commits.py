"""Default-branch commit history (first-parent) with per-commit changed files.

Every commit on the first-parent chain of the default branch is a change that *landed* there
(merge commit, squash commit or rebased commit). Its first parent is therefore the tree as it was
right before the change: `merge_parent_sha` (time-leakage-free "as of" point, P0 §4.2).
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..net.git import GuardedGit

_REC, _HDR_END, _SEP = "\x1e", "\x1d", "\x1f"
_FORMAT = f"{_REC}%H{_SEP}%P{_SEP}%at{_SEP}%an{_SEP}%ae{_SEP}%s{_SEP}%b{_HDR_END}"
_SUMMARY_RE = re.compile(r"^\s(create|delete) mode \d+ (.+)$")


@dataclass
class FileChange:
    path: str
    status: str = "M"            # A | M | D
    additions: int | None = None
    deletions: int | None = None


@dataclass
class CommitInfo:
    sha: str
    parents: list[str]
    author_time: datetime
    author_name: str
    author_email: str
    subject: str
    body: str
    files: list[FileChange] = field(default_factory=list)

    @property
    def merge_parent_sha(self) -> str | None:
        return self.parents[0] if self.parents else None

    @property
    def message(self) -> str:
        return f"{self.subject}\n\n{self.body}".strip()


def _unquote(path: str) -> str:
    """git quotes unusual paths as C strings: "dir/\\355\\225\\234.txt"."""
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        raw = codecs.escape_decode(path[1:-1].encode("utf-8"))[0]
        return raw.decode("utf-8", "replace")
    return path


def collect(git: GuardedGit, mirror: Path, head: str, *, window_months: int,
            max_commits: int) -> list[CommitInfo]:
    # The window is relative to the head commit, not to "now": an as-of index of an old commit must
    # see the history that preceded *that* commit.
    head_time = int(git.run(["show", "-s", "--format=%ct", head], cwd=mirror).decode().strip() or 0)
    anchor = datetime.fromtimestamp(head_time, UTC) if head_time else datetime.now(UTC)
    since = (anchor - timedelta(days=30 * window_months)).strftime("%Y-%m-%d")
    out = git.run(["log", "--first-parent", "--diff-merges=first-parent", "--no-renames", "--numstat",
                   "--summary", f"--since={since}", f"--max-count={max_commits}", f"--format={_FORMAT}",
                   head], cwd=mirror, timeout=1800).decode("utf-8", "replace")
    commits: list[CommitInfo] = []
    for rec in out.split(_REC):
        if not rec.strip():
            continue
        header, _, rest = rec.partition(_HDR_END)
        parts = header.split(_SEP)
        if len(parts) < 7:
            continue
        sha, parents, at, an, ae, subject, body = parts[:7]
        c = CommitInfo(sha=sha, parents=parents.split(), author_time=datetime.fromtimestamp(int(at), UTC),
                       author_name=an, author_email=ae, subject=subject, body=body.strip())
        by_path: dict[str, FileChange] = {}
        for line in rest.split("\n"):
            if not line.strip():
                continue
            m = _SUMMARY_RE.match(line)
            if m:
                path = _unquote(m.group(2).strip())
                if path in by_path:
                    by_path[path].status = "A" if m.group(1) == "create" else "D"
                continue
            cols = line.split("\t")
            if len(cols) == 3:
                add, dele, path = cols
                path = _unquote(path)
                by_path[path] = FileChange(path, "M", int(add) if add.isdigit() else None,
                                           int(dele) if dele.isdigit() else None)
        c.files = list(by_path.values())
        commits.append(c)
    return commits
