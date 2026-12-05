"""GuardedGit: runs git commands, checking the remote host against the egress guard first.

Credentials are passed through GIT_CONFIG_* environment variables (not argv) so they do not
appear in the process list or in remote URLs stored on disk.
"""

from __future__ import annotations

import base64
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .egress import EgressGuard, host_of


class GitError(Exception):
    pass


@dataclass
class GuardedGit:
    guard: EgressGuard

    def _env(self, token: str | None, user: str) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["LC_ALL"] = "C"
        if token:
            basic = base64.b64encode(f"{user}:{token}".encode()).decode()
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic}"
        return env

    def run(self, args: list[str], *, cwd: Path | None = None, input: bytes | None = None,
            timeout: int = 600) -> bytes:
        proc = subprocess.run(["git", *args], cwd=cwd, input=input, capture_output=True,
                              timeout=timeout, env=self._env(None, ""))
        if proc.returncode != 0:
            raise GitError(f"git {' '.join(args[:3])} failed: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout

    def remote(self, args: list[str], *, url: str, purpose: str, source_id: str | None,
               cwd: Path | None = None, token: str | None = None, user: str = "x-access-token",
               timeout: int = 3600) -> bytes:
        """Run a git command that talks to `url`, after the egress check."""
        self.guard.check(host_of(url), purpose=purpose, method="git", source_id=source_id)
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=timeout,
                              env=self._env(token, user))
        if proc.returncode != 0:
            raise GitError(f"git {' '.join(args[:2])} failed: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout
