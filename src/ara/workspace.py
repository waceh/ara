"""Workspace: config + paths + state DB + egress guard, bundled for commands."""

from __future__ import annotations

import re
import sqlite3
import subprocess
from dataclasses import dataclass
from functools import cached_property

from .config.loader import ConfigError, load_global, load_workspace, save_global, save_workspace
from .config.models import GlobalConfig, WorkspaceConfig
from .net.egress import EgressGuard, host_of
from .net.git import GuardedGit
from .paths import WorkspacePaths
from .state import db as state_db
from .util import iso, sha256_text

WORKSPACE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

VAULT_README = """# ARA Vault

이 저장소는 ARA가 관리하는 승인된 지식(Markdown)입니다. 사람이 직접 편집해도 됩니다.
다음 `ara sync` 때 색인에 반영됩니다.

| 폴더 | 내용 |
| :--- | :--- |
| `memory/` | 조직 공통 사실, 아키텍처 개요 |
| `repos/` | 저장소별 역할·Scope·Non-Scope |
| `facts/` | 승인된 사실 (정책, 규칙) |
| `skills/` | 재사용 가능한 절차 |
| `decisions/` | 수정 위치 결정 선례 |
| `glossary.md` | 용어집 |
"""


class WorkspaceError(Exception):
    pass


@dataclass
class Workspace:
    paths: WorkspacePaths
    config: WorkspaceConfig
    global_config: GlobalConfig

    # ------------------------------------------------------------ lifecycle

    @classmethod
    def create(cls, workspace_id: str, name: str | None = None) -> "Workspace":
        if not WORKSPACE_ID_RE.match(workspace_id):
            raise WorkspaceError("workspace id must match ^[a-z0-9][a-z0-9_-]{0,63}$")
        paths = WorkspacePaths.for_id(workspace_id)
        if paths.config.exists():
            raise WorkspaceError(f"workspace '{workspace_id}' already exists at {paths.root}")
        for d in paths.all_dirs():
            d.mkdir(parents=True, exist_ok=True)
        for sub in ("memory", "repos", "facts", "skills", "decisions"):
            (paths.vault / sub).mkdir(exist_ok=True)
            (paths.vault / sub / ".gitkeep").touch()
        (paths.vault / "README.md").write_text(VAULT_README, encoding="utf-8")
        (paths.vault / "glossary.md").write_text("# 용어집\n", encoding="utf-8")
        _init_vault_git(paths)
        cfg = WorkspaceConfig(id=workspace_id, name=name)
        save_workspace(paths.config, cfg)
        gcfg = load_global()
        if gcfg.default_workspace is None:
            gcfg.default_workspace = workspace_id
            save_global(gcfg)
        ws = cls(paths, cfg, gcfg)
        ws.state  # create state DB
        return ws

    @classmethod
    def open(cls, workspace_id: str | None = None) -> "Workspace":
        gcfg = load_global()
        wid = workspace_id or gcfg.default_workspace
        if not wid:
            raise WorkspaceError("no workspace given and no default workspace set; run `ara init <id>` first")
        paths = WorkspacePaths.for_id(wid)
        try:
            cfg = load_workspace(paths.config)
        except ConfigError as e:
            raise WorkspaceError(str(e)) from e
        return cls(paths, cfg, gcfg)

    def save(self) -> None:
        save_workspace(self.paths.config, self.config)

    # ------------------------------------------------------------ services

    @cached_property
    def state(self) -> sqlite3.Connection:
        return state_db.connect(self.paths.state_db)

    def source_hosts(self) -> set[str]:
        hosts = set()
        for s in self.config.sources:
            for attr in ("url", "api_url"):
                url = getattr(s, attr, None)
                if url and (h := host_of(url)):
                    hosts.add(h)
        return hosts

    @cached_property
    def guard(self) -> EgressGuard:
        return EgressGuard(self.global_config.egress, self.source_hosts(), self.state, self.paths.audit_dir)

    @cached_property
    def git(self) -> GuardedGit:
        return GuardedGit(self.guard)

    def register_sources(self) -> None:
        """Mirror ara.yaml sources into state.sources (config hash tracks edits)."""
        now = iso()
        configured = set()
        for s in self.config.sources:
            configured.add(s.id)
            h = sha256_text(s.model_dump_json())
            self.state.execute(
                "INSERT INTO sources(source_id, type, config_hash, added_at) VALUES (?,?,?,?) "
                "ON CONFLICT(source_id) DO UPDATE SET type=excluded.type, config_hash=excluded.config_hash",
                (s.id, s.type, h, now))
        for (sid,) in self.state.execute("SELECT source_id FROM sources").fetchall():
            if sid not in configured:
                self.state.execute("DELETE FROM sources WHERE source_id=?", (sid,))


def _init_vault_git(paths: WorkspacePaths) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=paths.vault, check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=ARA", "-c", "user.email=ara@localhost", "commit", "-q", "-m", "vault: initialize")
