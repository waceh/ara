"""Filesystem layout (P0 §2)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .util import flatten_key


def ara_home() -> Path:
    return Path(os.environ.get("ARA_HOME", Path.home() / ".ara")).expanduser()


@dataclass(frozen=True)
class WorkspacePaths:
    root: Path

    @classmethod
    def for_id(cls, workspace_id: str) -> "WorkspacePaths":
        return cls(ara_home() / "workspaces" / workspace_id)

    @property
    def config(self) -> Path:
        return self.root / "ara.yaml"

    @property
    def state_db(self) -> Path:
        return self.root / "state.sqlite"

    @property
    def index_dir(self) -> Path:
        return self.root / "index"

    @property
    def current_index(self) -> Path:
        return self.index_dir / "current.sqlite"

    @property
    def snapshots_dir(self) -> Path:
        return self.index_dir / "snapshots"

    @property
    def building_dir(self) -> Path:
        return self.index_dir / "building"

    @property
    def index_lock(self) -> Path:
        return self.index_dir / ".lock"

    @property
    def mirrors_git(self) -> Path:
        return self.root / "mirrors" / "git"

    def git_mirror(self, repo_key: str) -> Path:
        return self.mirrors_git / f"{flatten_key(repo_key)}.git"

    @property
    def vault(self) -> Path:
        return self.root / "vault"

    @property
    def audit_dir(self) -> Path:
        return self.root / "audit"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    def all_dirs(self) -> list[Path]:
        return [
            self.root,
            self.index_dir,
            self.snapshots_dir,
            self.building_dir,
            self.mirrors_git,
            self.root / "mirrors" / "docs",
            self.vault,
            self.root / "worktrees",
            self.root / "datasets",
            self.root / "adapters",
            self.logs_dir,
            self.audit_dir,
        ]
