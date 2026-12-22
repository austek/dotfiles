"""Trusts the dotfiles repo's `mise.toml`, so the mise shims that hooks and `dfctl` run through can load it."""
from __future__ import annotations

import shutil
from collections.abc import Collection
from pathlib import Path

from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling, dry_run_all

CONFIG = "mise.toml"


def _status(line: str) -> tuple[Path, str]:
    folder, _, status = line.rpartition(": ")
    return Path(folder).expanduser().resolve(), status.strip()


def _show(t: Tooling, config: Path) -> dict[Path, str] | None:
    shown = t.run(["mise", "trust", "--show", "-C", str(config.parent)], capture_output=True, text=True)
    return dict(map(_status, shown.stdout.splitlines())) if shown.returncode == 0 else None


def _untrusted(t: Tooling, config: Path) -> bool:
    return (_show(t, config) or {}).get(config.parent.resolve()) == "untrusted"


def _needs_trust(t: Tooling, config: Path, installing: Collection[str]) -> bool:
    if shutil.which("mise") is None:
        return "mise" in installing
    return _untrusted(t, config)


def pending(t: Tooling, dotfiles_dir: Path, installing: Collection[str] = ()) -> list[str]:
    """What the step would do: trust the repo config when it exists and is untrusted, or when an earlier step installs `mise`. Read-only."""
    config = dotfiles_dir / CONFIG
    if not config.is_file() or not _needs_trust(t, config, installing):
        return []
    return [f"trust {config}"]


def _untrusted_or_warn(t: Tooling, config: Path) -> bool:
    if not config.is_file() or shutil.which("mise") is None:
        return False
    statuses = _show(t, config)
    if statuses is None:
        t.logger.warn(f"Could not read the mise trust status of {config}; run `mise trust --show` there to see why.")
        return False
    return statuses.get(config.parent.resolve()) == "untrusted"


def trust_dotfiles_config(t: Tooling, dotfiles_dir: Path, changes: RollbackLog | None = None) -> None:
    """Trusts the repo config only when it is pending; a failed status read or trust warns and never fails the step."""
    config = dotfiles_dir / CONFIG
    if not _untrusted_or_warn(t, config):
        return
    if dry_run_all(t, f"Would trust {config}"):
        return
    if t.run(["mise", "trust", str(config)], capture_output=True, text=True).returncode != 0:
        t.logger.warn(f"Could not trust {config}; run `mise trust {config}` by hand.")
        return
    if changes is not None:
        changes.track(f"MISE_TRUSTED:{config}", dry_run=False)
    t.logger.info(f"Trusted {config}.")
