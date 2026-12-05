"""Markdown section splitting for documents and vault files."""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Section:
    heading: str | None        # "Parent > Child" breadcrumb
    start_line: int
    end_line: int
    body: str


def split_frontmatter(text: str) -> tuple[dict, str, int]:
    """Return (frontmatter dict, body, number of lines consumed by the frontmatter)."""
    if not text.startswith("---\n"):
        return {}, text, 0
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text, 0
    raw = text[4:end]
    try:
        meta = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        meta = {}
    after = text.find("\n", end + 4)
    body = text[after + 1:] if after != -1 else ""
    consumed = text[: (after + 1) if after != -1 else len(text)].count("\n")
    return (meta if isinstance(meta, dict) else {}), body, consumed


def sections(text: str, *, max_lines: int = 120, line_offset: int = 0) -> list[Section]:
    lines = text.split("\n")
    out: list[Section] = []
    stack: list[tuple[int, str]] = []
    cur_start, cur_heading = 1, None
    in_fence = False

    def flush(end: int) -> None:
        if end < cur_start:
            return
        body = "\n".join(lines[cur_start - 1:end])
        if not body.strip():
            return
        # split very long sections into windows
        s = cur_start
        while s <= end:
            e = min(end, s + max_lines - 1)
            part = "\n".join(lines[s - 1:e])
            if part.strip():
                out.append(Section(cur_heading, s + line_offset, e + line_offset, part))
            s = e + 1

    for i, line in enumerate(lines, start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if m:
            flush(i - 1)
            level, title = len(m.group(1)), m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            cur_start, cur_heading = i, " > ".join(t for _, t in stack)
    flush(len(lines))
    return out


def title_of(text: str, fallback: str) -> str:
    for line in text.split("\n"):
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            return m.group(2).strip()
    return fallback
