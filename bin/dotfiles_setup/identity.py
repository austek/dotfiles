"""First-run git identity setup: writes ~/.gitconfig.local (included
unconditionally from the repo's identity-free git/.gitconfig, Task 11) so a
stranger's fork never inherits your name/email, and prompts only once.

When the overlay (see overlay.py) provides `git/gitconfig.local`,
~/.gitconfig.local is symlinked to it and the prompt is skipped, including
under `force`. A regular file there is first kept as
~/.gitconfig.local.bak-<timestamp>."""
from __future__ import annotations

import enum
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from dotfiles_setup import fsutil
from dotfiles_setup.tooling import Tooling

GITCONFIG_LOCAL = Path.home() / ".gitconfig.local"
_SIGN_COMMITS = "commit.gpgsign"
_SIGN_TAGS = "tag.gpgsign"
_AS_BOOL = "--type=bool"
_KEY_NOT_SET = 1


@dataclass(frozen=True)
class Identity:
    name: str
    email: str


class Signing(enum.Enum):
    KEEP = "keep"
    OFF = "off"
    COMMITS_OFF = "commits off"


@dataclass(frozen=True)
class CurrentSigning:
    """`off`: the file disables commit signing and does not sign tags.

    `on`: the file signs commits or tags, or lets git find the key and does not disable commit signing.

    `tags_only`: the file signs tags and disables commit signing.

    `only_tags_set`: the file signs tags and does not set commit signing, which the stowed `~/.gitconfig` turns on.

    `commits_with_ssh`: the file names a key, and commits are signed with it over SSH. Without a `commit.gpgsign`
    line the stowed `~/.gitconfig` turns commit signing on."""

    key: str
    off: bool = False
    on: bool = False
    tags_only: bool = False
    only_tags_set: bool = False
    commits_with_ssh: bool = False


def _overlay_identity_path(overlay_root: Path | None) -> Path | None:
    if overlay_root is None:
        return None
    candidate = overlay_root / "git" / "gitconfig.local"
    return candidate.resolve() if candidate.is_file() else None


def overlay_supplies_identity(overlay_root: Path | None) -> bool:
    return _overlay_identity_path(overlay_root) is not None


def _git_config(t: Tooling, path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Bytes that are not valid text come back as U+FFFD, because git allows any encoding."""
    return t.run(["git", "config", "--file", str(path), *args], capture_output=True, text=True, errors="replace")


def _get(t: Tooling, path: Path, key: str, *flags: str) -> str:
    result = _git_config(t, path, *flags, "--get", key)
    return result.stdout.removesuffix("\n") if result.returncode == 0 else ""


def read_identity(t: Tooling, path: Path) -> Identity:
    return Identity(_get(t, path, "user.name"), _get(t, path, "user.email"))


def has_includes(t: Tooling, path: Path) -> bool:
    return _git_config(t, path, "--name-only", "--get-regexp", r"^include(if)?\.").returncode == 0


def config_error(t: Tooling, path: Path) -> str | None:
    """Git's message when it cannot read the file, a signing setting in it or its own configuration, else None."""
    if not path.is_file():
        return None
    signing = ((_AS_BOOL, "--get", key) for key in (_SIGN_COMMITS, _SIGN_TAGS))
    for args in (("--name-only", "--list"), *signing):
        result = _git_config(t, path, *args)
        if result.returncode not in (0, _KEY_NOT_SET):
            return result.stderr.strip() or f"git exited with code {result.returncode}"
    return None


def _uses_ssh(t: Tooling, path: Path) -> bool:
    """Also true when the file names no format, which leaves the SSH default of the stowed `~/.gitconfig`."""
    return _get(t, path, "gpg.format") in ("", "ssh")


def _git_finds_key(t: Tooling, path: Path) -> bool:
    return not _uses_ssh(t, path) or bool(_get(t, path, "gpg.ssh.defaultKeyCommand"))


def read_signing(t: Tooling, path: Path) -> CurrentSigning:
    commits = _get(t, path, _SIGN_COMMITS, _AS_BOOL)
    tags = _get(t, path, _SIGN_TAGS, _AS_BOOL) == "true"
    key = _get(t, path, "user.signingkey")
    return CurrentSigning(
        key,
        off=commits == "false" and not tags,
        on=tags or commits == "true" or (commits != "false" and _git_finds_key(t, path)),
        tags_only=tags and commits == "false",
        only_tags_set=tags and not commits,
        commits_with_ssh=bool(key) and commits != "false" and _uses_ssh(t, path),
    )


def _signing_values(signing: Path | Signing) -> dict[str, str]:
    match signing:
        case Signing.KEEP:
            return {}
        case Signing.OFF:
            return {_SIGN_COMMITS: "false", _SIGN_TAGS: "false"}
        case Signing.COMMITS_OFF:
            return {_SIGN_COMMITS: "false"}
        case key:
            return {"user.signingkey": str(key), "gpg.format": "ssh", _SIGN_COMMITS: "true", _SIGN_TAGS: "true"}


def _set(t: Tooling, path: Path, key: str, value: str) -> bool:
    """Whether `key` has `value` afterwards. Logs an error when git cannot write it."""
    # Git drops a comment on a line it rewrites, so a matching value stays untouched.
    if _get(t, path, key) == value:
        return True
    result = _git_config(t, path, "--replace-all", key, value)
    if result.returncode != 0:
        t.logger.error(f"Could not set {key} in {path}: {(result.stderr or '').strip()}")
    return result.returncode == 0


def write_identity(t: Tooling, path: Path, identity: Identity, signing: Path | Signing) -> bool:
    """Updates the identity and signing in place and keeps every other setting; stops at the first failed write.

    A regular file replaces a dangling symlink at `path`."""
    if path.is_symlink() and not path.exists():
        path.unlink()
    values = {"user.name": identity.name, "user.email": identity.email, **_signing_values(signing)}
    return all(_set(t, path, key, value) for key, value in values.items())


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _keep_regular_file(path: Path, now: datetime, report: Callable[[str], None]) -> None:
    if path.is_file() and not path.is_symlink():
        copy = fsutil.keep_copy(path, path.with_name(f"{path.name}.bak-{now:%Y%m%d%H%M%S}"))
        report(f"The overlay replaces {path}; the old file is kept as {copy}.")


def _symlink_to_overlay(
    gitconfig_local: Path, overlay_identity: Path, now: datetime, report: Callable[[str], None],
) -> Path:
    if gitconfig_local.is_symlink() and gitconfig_local.resolve() == overlay_identity.resolve():
        return gitconfig_local
    gitconfig_local.parent.mkdir(parents=True, exist_ok=True)
    _keep_regular_file(gitconfig_local, now, report)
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
    clock: Callable[[], datetime] = _utc_now,
    report: Callable[[str], None] = lambda _: None,
) -> Path:
    gitconfig_local = gitconfig_local if gitconfig_local is not None else GITCONFIG_LOCAL
    overlay_identity = _overlay_identity_path(overlay_root)
    if overlay_identity is not None:
        return _symlink_to_overlay(gitconfig_local, overlay_identity, clock(), report)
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
