"""First-run git identity setup: writes ~/.gitconfig.local (included
unconditionally from the repo's identity-free git/.gitconfig, Task 11) so a
stranger's fork never inherits your name/email, and prompts only once.

When the overlay (see overlay.py) provides `git/gitconfig.local`,
~/.gitconfig.local is symlinked to it and the prompt is skipped, including
under `force`."""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

GITCONFIG_LOCAL = Path.home() / ".gitconfig.local"


def _overlay_identity_path(overlay_root: Path | None) -> Path | None:
    if overlay_root is None:
        return None
    candidate = overlay_root / "git" / "gitconfig.local"
    return candidate.resolve() if candidate.is_file() else None


def _symlink_to_overlay(gitconfig_local: Path, overlay_identity: Path) -> Path:
    if gitconfig_local.is_symlink() and gitconfig_local.resolve() == overlay_identity.resolve():
        return gitconfig_local
    gitconfig_local.parent.mkdir(parents=True, exist_ok=True)
    if gitconfig_local.is_symlink() or gitconfig_local.exists():
        gitconfig_local.unlink()
    os.symlink(overlay_identity, gitconfig_local)
    return gitconfig_local


def _identity_text(name: str, email: str, signing_key: str) -> str:
    user = f"[user]\n\tname = {name}\n\temail = {email}\n"
    if signing_key:
        return f"{user}\tsigningkey = {signing_key}\n[commit]\n\tgpgsign = true\n[gpg]\n\tformat = ssh\n"
    return f"{user}[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n"


def ensure_git_identity(
    gitconfig_local: Path | None = None,
    prompt: Callable[[str], str] = input,
    force: bool = False,
    overlay_root: Path | None = None,
) -> Path:
    gitconfig_local = gitconfig_local if gitconfig_local is not None else GITCONFIG_LOCAL
    overlay_identity = _overlay_identity_path(overlay_root)
    if overlay_identity is not None:
        return _symlink_to_overlay(gitconfig_local, overlay_identity)
    if gitconfig_local.is_file() and not force:
        return gitconfig_local
    try:
        name = prompt("Git user.name: ").strip()
        email = prompt("Git user.email: ").strip()
        signing_key = prompt("SSH signing key path (blank to skip commit signing): ").strip()
    except EOFError:
        return gitconfig_local
    gitconfig_local.parent.mkdir(parents=True, exist_ok=True)
    if gitconfig_local.is_symlink():
        gitconfig_local.unlink()
    gitconfig_local.write_text(_identity_text(name, email, signing_key))
    return gitconfig_local
