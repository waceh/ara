"""Small shared helpers: time, ids, hashing (P0 §1)."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime

from ulid import ULID


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{ULID()}"


def new_snapshot_id() -> str:
    return f"snap_{utcnow().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_body(text: str) -> str:
    """Normalisation used for normalized_body_hash: unify newlines, strip trailing spaces."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def body_hash(text: str) -> str:
    return sha256_text(normalize_body(text))


_FLAT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def flatten_key(key: str) -> str:
    """Turn a repo_key like github.com/acme/api into a filesystem-safe name."""
    return _FLAT_RE.sub("__", key).strip("_")
