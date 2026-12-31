"""Clones the optional overlay repo (see overlay.py)."""
from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CloneResult:
    succeeded: bool
    returncode: int
    stdout: str


def _ssh_environment(ssh_options: Sequence[str]) -> dict[str, dict[str, str]]:
    """The `env` argument for the clone, if any. It uses GIT_SSH_COMMAND, because an exported one beats `core.sshCommand`."""
    if not ssh_options:
        return {}
    return {"env": {**os.environ, "GIT_SSH_COMMAND": shlex.join(["ssh", *ssh_options])}}


def clone_overlay(repo: str, dest: Path, *, run=subprocess.run, ssh_options: Sequence[str] = ()) -> CloneResult:
    if dest.exists() or dest.is_symlink():
        return CloneResult(
            succeeded=False,
            returncode=1,
            stdout=(
                f"{dest} already exists — refusing to overwrite it. "
                f"If it's already your overlay clone, update it with "
                f"`git -C {dest} pull` instead."
            ),
        )
    result = run(
        ["git", "clone", repo, str(dest)],
        capture_output=True, text=True, errors="replace", **_ssh_environment(ssh_options),
    )
    return CloneResult(
        succeeded=result.returncode == 0,
        returncode=result.returncode,
        stdout=(result.stdout or "") + (result.stderr or ""),
    )
