"""Ticket references found in commits (P0 §4.4).

Evidence and confidence:
  merge commit "Merge pull request #12 …"          -> PR #12                 0.95
  squash subject "Fix cancel (#12)"                 -> PR #12                 0.9
  ticket key in subject of a landed commit           -> KEY                    0.9
  ticket key in the merged branch name               -> KEY                    0.8
  closing keyword in body "fixes #34"                 -> issue #34              0.8
  ticket key elsewhere in the message                -> KEY                    0.6
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .commits import CommitInfo

_MERGE_PR_RE = re.compile(r"^Merge pull request #(\d+) from (\S+)")
_MERGE_BRANCH_RE = re.compile(r"^Merge (?:remote-tracking )?branch '([^']+)'")
_GITLAB_MR_RE = re.compile(r"See merge request [^!\s]+!(\d+)")
_SQUASH_PR_RE = re.compile(r"\(#(\d+)\)\s*$")
_CLOSING_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)")
_KEY_CANDIDATE_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,6})\b")


@dataclass(frozen=True)
class CommitRef:
    ref_key: str
    evidence: str       # commit_message | branch_name | pr_merge
    confidence: float


def github_ref(repo_key: str, number: int | str) -> str:
    """Ticket key format for GitHub/GitLab issues and PRs: owner/name#N (lower-case path)."""
    path = repo_key.split("/", 1)[1] if "/" in repo_key else repo_key
    return f"{path.lower()}#{number}"


def branch_of(commit: CommitInfo) -> str | None:
    m = _MERGE_PR_RE.match(commit.subject)
    if m:
        return m.group(2).split(":", 1)[-1]
    m = _MERGE_BRANCH_RE.match(commit.subject)
    return m.group(1) if m else None


def refs_for(commit: CommitInfo, repo_key: str, key_patterns: list[re.Pattern]) -> list[CommitRef]:
    found: dict[str, CommitRef] = {}

    def add(key: str, evidence: str, conf: float) -> None:
        cur = found.get(key)
        if cur is None or cur.confidence < conf:
            found[key] = CommitRef(key, evidence, conf)

    m = _MERGE_PR_RE.match(commit.subject)
    if m:
        add(github_ref(repo_key, m.group(1)), "pr_merge", 0.95)
    m = _GITLAB_MR_RE.search(commit.body)
    if m:
        add(github_ref(repo_key, m.group(1)), "pr_merge", 0.95)
    m = _SQUASH_PR_RE.search(commit.subject)
    if m:
        add(github_ref(repo_key, m.group(1)), "pr_merge", 0.9)
    for m in _CLOSING_RE.finditer(commit.message):
        add(github_ref(repo_key, m.group(1)), "commit_message", 0.8)

    branch = branch_of(commit)
    for rx in key_patterns:
        if not branch:  # a merge subject only repeats the branch name; that is branch evidence (0.8)
            for k in rx.findall(commit.subject):
                add(k, "commit_message", 0.9)
        if branch:
            for k in rx.findall(branch):
                add(k, "branch_name", 0.8)
        for k in rx.findall(commit.body):
            add(k, "commit_message", 0.6)
    return list(found.values())


def suggest_key_patterns(commits: list[CommitInfo], top: int = 5) -> list[tuple[str, int]]:
    """Most frequent Jira-like project prefixes in commit subjects/branches → regex suggestions."""
    counter: Counter[str] = Counter()
    for c in commits:
        text = c.subject + " " + (branch_of(c) or "")
        for k in set(_KEY_CANDIDATE_RE.findall(text)):
            counter[k.split("-")[0]] += 1
    return [(f"{prefix}-\\d+", n) for prefix, n in counter.most_common(top) if n >= 2]
