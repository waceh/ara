"""Change-history signals: file history, ownership (commits + CODEOWNERS), co-change."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import combinations

from .commits import CommitInfo

CODEOWNERS_PATHS = ["CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS"]


@dataclass
class Signals:
    file_history: dict[str, dict] = field(default_factory=dict)
    owners: dict[str, Counter] = field(default_factory=dict)
    cochange: dict[tuple[str, str], int] = field(default_factory=dict)
    change_count: Counter = field(default_factory=Counter)


def eligible(c: CommitInfo, *, max_files: int, author_rx: list[re.Pattern], message_rx: list[re.Pattern]) -> bool:
    if not c.parents:  # root commit = bulk import, not a change
        return False
    if any(r.search(c.author_name) or r.search(c.author_email) for r in author_rx):
        return False
    if any(r.search(c.subject) for r in message_rx):
        return False
    return 0 < len(c.files) <= max_files


def author_id(name: str, email: str, hashed: bool) -> str:
    ident = name or email
    if hashed:
        return "author:" + hashlib.sha256(ident.encode()).hexdigest()[:12]
    return ident


def compute(commits: list[CommitInfo], indexed_paths: set[str], *, max_files: int,
            author_rx: list[re.Pattern], message_rx: list[re.Pattern], hash_authors: bool) -> Signals:
    sig = Signals()
    if not commits:
        return sig
    newest = max(c.author_time for c in commits)
    recent_cut = newest - timedelta(days=90)
    for c in commits:  # newest first (git log order)
        human = not any(r.search(c.author_name) or r.search(c.author_email) for r in author_rx)
        for f in c.files:
            if f.path not in indexed_paths:
                continue
            h = sig.file_history.setdefault(f.path, {"first": c.author_time, "last": c.author_time,
                                                     "count": 0, "count_90d": 0})
            h["first"] = min(h["first"], c.author_time)
            h["last"] = max(h["last"], c.author_time)
            h["count"] += 1
            if c.author_time >= recent_cut:
                h["count_90d"] += 1
            if human:
                sig.owners.setdefault(f.path, Counter())[author_id(c.author_name, c.author_email, hash_authors)] += 1
        if not eligible(c, max_files=max_files, author_rx=author_rx, message_rx=message_rx):
            continue
        paths = sorted({f.path for f in c.files if f.path in indexed_paths})
        for p in paths:
            sig.change_count[p] += 1
        for a, b in combinations(paths, 2):
            sig.cochange[(a, b)] = sig.cochange.get((a, b), 0) + 1
    return sig


def parse_codeowners(text: str) -> list[tuple[str, list[str]]]:
    rules = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("["):
            continue
        parts = line.split()
        if len(parts) >= 2:
            rules.append((parts[0], parts[1:]))
    return rules


def _owner_pattern(pattern: str) -> re.Pattern:
    """gitignore-style CODEOWNERS pattern -> regex over repo-relative POSIX paths."""
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    p = pattern.strip("/")
    out, i = [], 0
    while i < len(p):
        if p.startswith("**", i):
            out.append(".*")
            i += 2
            if i < len(p) and p[i] == "/":
                i += 1
        elif p[i] == "*":
            out.append("[^/]*")
            i += 1
        elif p[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(p[i]))
            i += 1
    body = "".join(out)
    prefix = "^" if anchored else "^(?:.*/)?"
    return re.compile(prefix + body + "(?:/.*)?$")


def codeowners_for(path: str, rules: list[tuple[str, list[str]]]) -> list[str]:
    """Last matching rule wins (GitHub/GitLab semantics)."""
    owners: list[str] = []
    for pattern, who in rules:
        if _owner_pattern(pattern).match(path):
            owners = who
    return owners


def cochange_rows(sig: Signals, min_support: int = 2):
    for (a, b), n in sig.cochange.items():
        if n < min_support:
            continue
        yield a, b, n, n / sig.change_count[a], n / sig.change_count[b]


def owner_rows(sig: Signals):
    for path, counter in sig.owners.items():
        total = sum(counter.values())
        for owner, n in counter.most_common(5):
            yield path, owner, n, n / total
