"""Secret / PII masking applied before anything is written to an index (P0 §7)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch

# Files that are never indexed at all.
SECRET_FILE_GLOBS = [
    "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*", "id_ed25519*",
    ".env", ".env.*", "*.env", ".npmrc", ".pypirc", ".netrc", "credentials", "credentials.*",
    "*secret*.yml", "*secret*.yaml", "*secrets*.json",
]

_SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("url_credentials", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
    ("assignment", re.compile(
        r"(?i)\b([A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|token|"
        r"client[_-]?secret)[A-Za-z0-9_.-]*)(\s*[:=]\s*|\"\s*:\s*\")(['\"]?)([^'\"\s,;}{]{6,})(\3)")),
]

_PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("phone_kr", re.compile(r"\b01[016789]-?\d{3,4}-?\d{4}\b")),
    ("rrn_kr", re.compile(r"\b\d{6}-?[1-4]\d{6}\b")),
    ("card", re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b")),
]

_IDENTIFIER_LIKE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*[.(\[].*|[A-Z_][A-Z0-9_]*|[a-z_]+\(.*)$")
_PLACEHOLDER_VALUES = re.compile(r"^(\$\{.*\}|<.*>|\{\{.*\}\}|x+|\*+|changeme|example|dummy|test|null|none)$", re.I)


@dataclass
class ScrubResult:
    text: str
    findings: dict[str, int] = field(default_factory=dict)


class Scrubber:
    def __init__(self, secrets: bool = True, pii: bool = False, custom_regex: list[str] | None = None):
        self.patterns = list(_SECRET_PATTERNS) if secrets else []
        if pii:
            self.patterns += _PII_PATTERNS
        for i, rx in enumerate(custom_regex or []):
            self.patterns.append((f"custom_{i}", re.compile(rx)))

    @staticmethod
    def is_secret_file(path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        return any(fnmatch(name, g) for g in SECRET_FILE_GLOBS)

    def scrub(self, text: str, *, code: bool = False) -> ScrubResult:
        """Mask secrets. In source code (code=True) only quoted literals count as secret values,
        so `token = make_token(x)` is left alone; in config/docs unquoted values count too."""
        findings: dict[str, int] = {}
        for name, rx in self.patterns:
            if name == "assignment":
                def repl(m: re.Match) -> str:
                    if _PLACEHOLDER_VALUES.match(m.group(4)):
                        return m.group(0)
                    if not m.group(3) and (code or _IDENTIFIER_LIKE.match(m.group(4))):
                        return m.group(0)
                    findings[name] = findings.get(name, 0) + 1
                    return f"{m.group(1)}{m.group(2)}{m.group(3)}[REDACTED:secret]{m.group(5)}"
                text = rx.sub(repl, text)
            else:
                def repl_keep_lines(m: re.Match, _name: str = name) -> str:
                    findings[_name] = findings.get(_name, 0) + 1
                    # keep line count so chunk line numbers stay valid
                    return f"[REDACTED:{_name}]" + "\n" * m.group(0).count("\n")
                text = rx.sub(repl_keep_lines, text)
        return ScrubResult(text, findings)
