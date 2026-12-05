"""Citation checks: answers cite evidence as [e1] / [e1, e3]; ids that were never handed out are errors."""

from __future__ import annotations

import re

_CITE_RE = re.compile(r"\[(e\d+(?:\s*,\s*e\d+)*)\]")


def cited_ids(text: str) -> list[str]:
    out: list[str] = []
    for m in _CITE_RE.finditer(text or ""):
        for part in m.group(1).split(","):
            out.append(part.strip())
    return list(dict.fromkeys(out))


def invalid_ids(text: str, known) -> list[str]:
    return [i for i in cited_ids(text) if i not in known]


def strip_invalid(text: str, known) -> str:
    def repl(m: re.Match) -> str:
        keep = [p.strip() for p in m.group(1).split(",") if p.strip() in known]
        return f"[{', '.join(keep)}]" if keep else ""
    return _CITE_RE.sub(repl, text)
