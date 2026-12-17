"""Links `zoom-unfullscreen` into `~/.local/bin` and binds it to Super+Z in GNOME when Zoom, `x11-utils` and `gsettings` are present."""
from __future__ import annotations

import ast
import shutil
from collections.abc import Collection
from pathlib import Path

from dotfiles_setup import user_links
from dotfiles_setup.release_installers import user_bin_dir
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling, dry_run_all

SCRIPT = "zoom-unfullscreen"
WANTED_PACKAGES = frozenset({"zoom", "x11-utils"})
MEDIA_KEYS_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_KEYS = "custom-keybindings"
ITEM_PATH = f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/{SCRIPT}/"
ITEM_SCHEMA = f"{MEDIA_KEYS_SCHEMA}.custom-keybinding:{ITEM_PATH}"
BINDING = "<Super>z"
NAME = "Zoom: fix Meeting window"


def applies(packages: Collection[str]) -> bool:
    """True when Zoom and the desktop-only `x11-utils` are wanted and Zoom and `gsettings` are installed."""
    return WANTED_PACKAGES <= set(packages) and shutil.which("zoom") is not None and shutil.which("gsettings") is not None


def source(dotfiles_dir: Path) -> Path:
    return dotfiles_dir / "optional-bin" / SCRIPT


def _expected(t: Tooling) -> dict[str, str]:
    return {"name": NAME, "command": str(user_bin_dir(t) / SCRIPT), "binding": BINDING}


def _value(t: Tooling, schema: str, key: str) -> object | None:
    probe = t.run(["gsettings", "get", schema, key], capture_output=True, text=True)
    try:
        return ast.literal_eval((probe.stdout or "").strip().removeprefix("@as ")) if probe.returncode == 0 else None
    except (ValueError, SyntaxError):
        return None


def _binding_pending(t: Tooling) -> bool:
    registered = _value(t, MEDIA_KEYS_SCHEMA, CUSTOM_KEYS)
    if not isinstance(registered, list):
        return False
    stale = [key for key, value in _expected(t).items() if _value(t, ITEM_SCHEMA, key) != value]
    return ITEM_PATH not in registered or bool(stale)


def pending(t: Tooling, packages: Collection[str], dotfiles_dir: Path) -> tuple[str, ...]:
    """The link and binding `configure_zoom_shortcut` would write; empty unless `applies`. The binding is listed even when the script source is missing."""
    if not applies(packages):
        return ()
    link = user_bin_dir(t) / SCRIPT
    rows = [f"link {link}"] if source(dotfiles_dir).is_file() and user_links.needs_link(source(dotfiles_dir), link) else []
    return (*rows, *((f"bind {BINDING} to {SCRIPT}",) if _binding_pending(t) else ()))


def _write_binding(t: Tooling) -> bool:
    paths = [p for p in _value(t, MEDIA_KEYS_SCHEMA, CUSTOM_KEYS) if p != ITEM_PATH] + [ITEM_PATH]
    sets = [[ITEM_SCHEMA, key, value] for key, value in _expected(t).items()]
    sets.append([MEDIA_KEYS_SCHEMA, CUSTOM_KEYS, repr(paths)])
    return all(t.run(["gsettings", "set", *args]).returncode == 0 for args in sets)


def _bind(t: Tooling) -> None:
    if not _binding_pending(t):
        t.logger.info("Zoom shortcut is already set. Skipping.")
    elif not dry_run_all(t, f"Would bind {BINDING} to {SCRIPT} in {MEDIA_KEYS_SCHEMA}"):
        if _write_binding(t):
            t.logger.success(f"Bound {BINDING} to {SCRIPT}.")
        else:
            t.logger.error("Failed to set the Zoom shortcut. Please add it in Settings > Keyboard > Custom Shortcuts.")


def configure_zoom_shortcut(t: Tooling, packages: Collection[str], dotfiles_dir: Path, changes: RollbackLog | None = None) -> None:
    t.logger.step(f"Step 11: Linking {SCRIPT} and binding {BINDING}...")
    if not applies(packages):
        t.logger.info("Zoom or the desktop packages are not installed. Skipping.")
        return
    if source(dotfiles_dir).is_file():
        user_links.link_tool(t, SCRIPT, source(dotfiles_dir), changes)
    _bind(t)
