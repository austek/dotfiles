"""Sets the GPaste preferences in `SETTINGS`; the global shortcuts are cleared because they clash with IntelliJ IDEA."""
from __future__ import annotations

import json
import shutil
from collections.abc import Collection

from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling, dry_run_all

PACKAGE = "gnome-shell-extension-gpaste"
SCHEMA = "org.gnome.GPaste"
SHORTCUTS = ("launch-ui", "make-password", "pop", "show-history", "sync-clipboard-to-primary", "sync-primary-to-clipboard", "upload")
FLAGS = ("growing-lines", "open-centered", "trim-items", "track-extension-state", "images-support", "track-changes")
SETTINGS = {**dict.fromkeys(SHORTCUTS, "''"), **dict.fromkeys(FLAGS, "true")}


def _get(t: Tooling, key: str) -> str | None:
    probe = t.run(["gsettings", "get", SCHEMA, key], capture_output=True, text=True)
    return probe.stdout.strip() if probe.returncode == 0 else None


def _read(t: Tooling) -> tuple[list[list[str]], list[str]]:
    """`[key, current]` for each readable key whose value differs from `SETTINGS`, and the keys that cannot be read."""
    current = {key: _get(t, key) for key in SETTINGS}
    unreadable = [key for key, value in current.items() if value is None]
    return [[key, value] for key, value in current.items() if value is not None and value != SETTINGS[key]], unreadable


def _differing(t: Tooling) -> list[list[str]]:
    """The differing keys, or none when any key cannot be read, so a partial schema is never half-written."""
    differing, unreadable = _read(t)
    return [] if unreadable else differing


def _applies(packages: Collection[str]) -> bool:
    return PACKAGE in packages and shutil.which("gsettings") is not None


def pending(t: Tooling, packages: Collection[str], installing: Collection[str] = ()) -> tuple[str, ...]:
    """Plan lines, `set KEY to VALUE`, for the keys `configure_gpaste` would write; every key when `installing` holds the package. Empty unless the package is in `packages` and `gsettings` is on PATH. Read-only."""
    if not _applies(packages):
        return ()
    keys = list(SETTINGS) if PACKAGE in installing else [key for key, _ in _differing(t)]
    return tuple(f"set {key} to {SETTINGS[key]}" for key in keys)


def _write(t: Tooling, differing: list[list[str]], changes: RollbackLog | None) -> str | None:
    """Records the previous values of the differing keys, then writes each one; returns the first failure as `KEY: stderr` and skips the rest."""
    if changes is not None:
        changes.track(f"GSETTINGS_CHANGED:{json.dumps([[SCHEMA, key, value] for key, value in differing])}", dry_run=False)
    for key, _ in differing:
        result = t.run(["gsettings", "set", SCHEMA, key, SETTINGS[key]], capture_output=True, text=True)
        if result.returncode != 0:
            return f"{key}: {(result.stderr or '').strip()}"
    return None


def configure_gpaste(t: Tooling, packages: Collection[str], changes: RollbackLog | None = None) -> None:
    if not _applies(packages):
        return
    t.logger.step("Step 12: Setting GPaste preferences...")
    differing, unreadable = _read(t)
    if unreadable:
        t.logger.warn(f"Could not read {', '.join(unreadable)} from {SCHEMA}; leaving every GPaste preference unchanged.")
    elif not differing:
        t.logger.info("GPaste preferences already set. Skipping.")
    elif not dry_run_all(t, f"Would set {', '.join(key for key, _ in differing)} in {SCHEMA}"):
        _report(t, _write(t, differing, changes))


def _report(t: Tooling, failure: str | None) -> None:
    if failure:
        t.logger.warn(f"Could not set GPaste preferences ({failure}).")
    else:
        t.logger.success("GPaste preferences set.")
