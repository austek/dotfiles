"""Links `zoom-unfullscreen` into `~/.local/bin` and binds it to Super+Z in GNOME when Zoom and `x11-utils` are wanted, Zoom is installed or about to be, and `gsettings` is installed."""
from __future__ import annotations

import ast
import json
import os
import shlex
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


def applies(packages: Collection[str], installing: Collection[str] = ()) -> bool:
    """True when Zoom and the desktop-only `x11-utils` are wanted, Zoom is installed or in `installing`, and `gsettings` is installed."""
    zoom_present = shutil.which("zoom") is not None or "zoom" in installing
    return WANTED_PACKAGES <= set(packages) and zoom_present and shutil.which("gsettings") is not None


def source(dotfiles_dir: Path) -> Path:
    return dotfiles_dir / "optional-bin" / SCRIPT


def _expected(t: Tooling) -> dict[str, str]:
    return {"name": NAME, "command": shlex.quote(str(user_bin_dir(t) / SCRIPT)), "binding": BINDING}


def _value(t: Tooling, schema: str, key: str) -> object | None:
    probe = t.run(["gsettings", "get", schema, key], capture_output=True, text=True)
    try:
        return ast.literal_eval((probe.stdout or "").strip().removeprefix("@as ")) if probe.returncode == 0 else None
    except (ValueError, SyntaxError):
        return None


def _registered(t: Tooling) -> list[str] | None:
    registered = _value(t, MEDIA_KEYS_SCHEMA, CUSTOM_KEYS)
    return registered if isinstance(registered, list) else None


def _binding_pending(t: Tooling, registered: list[str]) -> bool:
    stale = [key for key, value in _expected(t).items() if _value(t, ITEM_SCHEMA, key) != value]
    return ITEM_PATH not in registered or bool(stale)


def _script_ready(t: Tooling, dotfiles_dir: Path, predicted: bool) -> bool:
    """True when the link is an executable file; with `predicted`, a missing link counts when the source exists, because the link is yet to be made."""
    link = user_bin_dir(t) / SCRIPT
    if link.exists():
        return link.is_file() and os.access(link, os.X_OK)
    return predicted and source(dotfiles_dir).is_file()


def pending(t: Tooling, packages: Collection[str], dotfiles_dir: Path, installing: Collection[str] = ()) -> tuple[str, ...]:
    """The link and binding `configure_zoom_shortcut` would write, assuming earlier steps install the packages in `installing`; empty unless `applies`. The binding is listed only when the script is, or will be, linked and executable."""
    if not applies(packages, installing):
        return ()
    link = user_bin_dir(t) / SCRIPT
    rows = [f"link {link}"] if source(dotfiles_dir).is_file() and user_links.needs_link(source(dotfiles_dir), link) else []
    registered = _registered(t)
    bind = registered is not None and _script_ready(t, dotfiles_dir, predicted=True) and _binding_pending(t, registered)
    return (*rows, *((f"bind {BINDING} to {SCRIPT}",) if bind else ()))


def _previous(t: Tooling, schema: str, key: str, existed: bool) -> str | None:
    probe = t.run(["gsettings", "get", schema, key], capture_output=True, text=True)
    return probe.stdout.strip() if existed and probe.returncode == 0 else None


def _snapshot(t: Tooling, sets: list[list[str]], registered: list[str]) -> list[list[str | None]]:
    """The `[schema, key, value]` that restores every key in `sets`, in GVariant text; a `None` value means reset to the default, used for an unregistered item or a key that could not be read."""
    return [[schema, key, _previous(t, schema, key, schema != ITEM_SCHEMA or ITEM_PATH in registered)] for schema, key, _ in sets]


def _gvariant_string(value: str) -> str:
    """GVariant text for a string. Python's `repr` writes `\\x85` for U+0085, which GVariant does not read."""
    return '"' + "".join(_gvariant_char(c) for c in value) + '"'


def _gvariant_list(values: list[str]) -> str:
    return "[" + ", ".join(_gvariant_string(v) for v in values) + "]"


def _gvariant_char(c: str) -> str:
    if c in '"\\':
        return "\\" + c
    if c.isprintable():
        return c
    return f"\\u{ord(c):04x}" if ord(c) <= 0xFFFF else f"\\U{ord(c):08x}"


def _track(changes: RollbackLog | None, snapshot: list[list[str | None]]) -> None:
    if changes is not None:
        changes.track(f"GSETTINGS_CHANGED:{json.dumps(snapshot)}", dry_run=False)


def _write_binding(t: Tooling, registered: list[str], changes: RollbackLog | None) -> list[str]:
    """Returns a list holding the first failure message, which stops the writes: a failed `gsettings set`, or a failed re-read of the list; empty on success. Records the previous item values before the first write and the previous list just before it writes the list."""
    item_sets = [[ITEM_SCHEMA, key, _gvariant_string(value)] for key, value in _expected(t).items()]
    _track(changes, _snapshot(t, item_sets, registered))
    for args in item_sets:
        if failure := _set(t, args):
            return [failure]
    fresh = _registered(t)
    if fresh is None:
        return [f"{CUSTOM_KEYS}: could not re-read the list before registering"]
    list_set = [MEDIA_KEYS_SCHEMA, CUSTOM_KEYS, _gvariant_list([p for p in fresh if p != ITEM_PATH] + [ITEM_PATH])]
    _track(changes, [[MEDIA_KEYS_SCHEMA, CUSTOM_KEYS, _gvariant_list(fresh)]])
    failure = _set(t, list_set)
    return [failure] if failure else []


def _set(t: Tooling, args: list[str]) -> str | None:
    result = t.run(["gsettings", "set", *args], capture_output=True, text=True)
    return None if result.returncode == 0 else f"{args[1]}: {(result.stderr or '').strip()}"


def _bind(t: Tooling, dotfiles_dir: Path, changes: RollbackLog | None) -> None:
    registered = _registered(t)
    if registered is None:
        t.logger.warn(f"Could not read {CUSTOM_KEYS} from {MEDIA_KEYS_SCHEMA}. Skipping the Zoom shortcut.")
    elif not _script_ready(t, dotfiles_dir, predicted=t.logger.dry_run):
        t.logger.warn(f"{SCRIPT} is not available, so {BINDING} was not bound.")
    elif not _binding_pending(t, registered):
        t.logger.info("Zoom shortcut is already set. Skipping.")
    elif not dry_run_all(t, f"Would bind {BINDING} to {SCRIPT} in {MEDIA_KEYS_SCHEMA}"):
        failures = _write_binding(t, registered, changes)
        if failures:
            t.logger.error("Failed to set the Zoom shortcut (" + "; ".join(failures) + "). Please add it in Settings > Keyboard > Custom Shortcuts.")
        else:
            t.logger.success(f"Bound {BINDING} to {SCRIPT}.")


def configure_zoom_shortcut(t: Tooling, packages: Collection[str], dotfiles_dir: Path, changes: RollbackLog | None = None) -> None:
    t.logger.step(f"Step 11: Linking {SCRIPT} and binding {BINDING}...")
    if not applies(packages):
        t.logger.info("Zoom or the desktop packages are not installed. Skipping.")
        return
    if source(dotfiles_dir).is_file():
        user_links.link_tool(t, SCRIPT, source(dotfiles_dir), changes)
    _bind(t, dotfiles_dir, changes)
