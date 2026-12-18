"""Detects an optional local-overlay root — a sibling overlay repo, or a bare
local directory — and merges its content over the public repo's generic
defaults. One mechanism serves a stranger's plain fork (no overlay found)
and a work machine with ~/.dotfiles-overlay cloned alongside alike."""
from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path
from typing import Any

from dotfiles_setup.presets import package_names

DEFAULT_OVERLAY_ROOT = Path.home() / ".dotfiles-overlay"
LOCAL_OVERLAY_ROOT = Path.home() / ".config" / "dotfiles" / "local-overlay"
OVERLAY_ROOT_VARIABLE = "DOTFILES_OVERLAY_ROOT"
RETIRED_OVERLAY_ROOT = Path.home() / ".dotfiles-private"


def find_overlay_root() -> Path | None:
    """An override variable wins even when its path is missing, which means no overlay rather than a fallback."""
    override = os.environ.get(OVERLAY_ROOT_VARIABLE)
    if override:
        candidate = Path(override)
        return candidate if candidate.is_dir() else None
    return next((root for root in (DEFAULT_OVERLAY_ROOT, LOCAL_OVERLAY_ROOT) if root.is_dir()), None)


def retired_overlay_left(overlay_root: Path | None) -> Path | None:
    """Returns `RETIRED_OVERLAY_ROOT` when it is a directory and differs from `overlay_root`, else `None`."""
    retired = RETIRED_OVERLAY_ROOT
    in_use = overlay_root is not None and overlay_root.resolve() == retired.resolve()
    return retired if retired.is_dir() and not in_use else None


def overlay_package_names(overlay_root: Path | None, preset_name: str) -> tuple[str, ...]:
    if overlay_root is None:
        return ()
    fragment = overlay_root / "packages" / f"{preset_name}_extra.txt"
    if not fragment.is_file():
        return ()
    return tuple(sorted(package_names(fragment.read_text())))


def _merge(base: dict[str, Any], overlay: dict[str, Any], union_lists: bool) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            merged[key] = _merge(current, value, union_lists)
        elif union_lists and isinstance(value, list) and isinstance(current, list):
            merged[key] = _union(current, value)
        else:
            merged[key] = value
    return merged


def _union(base: list[Any], extra: list[Any]) -> list[Any]:
    result = list(base)
    for item in extra:
        if item not in result:
            result.append(item)
    return result


def merge_settings(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    return _merge(base, overlay, union_lists=True)


_HOME_REFERENCE = re.compile(r"\$\{HOME\}|\$HOME(?!\w)|^~(?=/|$)", re.ASCII)


def _expand_home(value: Any, home: Path) -> Any:
    return _HOME_REFERENCE.sub(lambda _: str(home), value) if isinstance(value, str) else value


def expand_home_in_env(settings: dict[str, Any], home: Path) -> dict[str, Any]:
    """Returns settings with `$HOME`, `${HOME}` and a leading `~` in `env` string values replaced by home."""
    env = settings.get("env")
    if not isinstance(env, dict):
        return settings
    return {**settings, "env": {key: _expand_home(value, home) for key, value in env.items()}}


def _read_layer(path: Path | None) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else {}


def load_preset_settings(
    base_path: Path, profile_path: Path | None, overlay_root: Path | None, preset_name: str,
) -> dict[str, Any]:
    """Merges base, the preset's profile, then the overlay's settings and its `<preset>.json`; later layers win."""
    overlay_files = (
        (overlay_root / "claude-settings" / "settings.json", overlay_root / "claude-profiles" / f"{preset_name}.json")
        if overlay_root is not None else ()
    )
    layers = [_read_layer(path) for path in (profile_path, *overlay_files)]
    return functools.reduce(merge_settings, layers, json.loads(base_path.read_text(encoding="utf-8")))
