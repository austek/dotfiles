"""Reconciles Claude Code marketplaces and user-scope plugins with the generated settings after an install."""
from __future__ import annotations

import json
import stat
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotfiles_setup import fsutil, settings_drift
from dotfiles_setup.log import Logger

Settings = dict[str, Any]
RunFn = Callable[..., Any]

LEGACY_MARKETPLACES = frozenset({"claude-skills", "cozempic"})
UPDATE_WORKERS = 4
UNMANAGED_SUFFIXES = ("@builtin", "@synced")


@dataclass(frozen=True)
class Action:
    label: str
    args: tuple[str, ...]


def _claude(*args: str, run: RunFn = subprocess.run) -> subprocess.CompletedProcess[str]:
    return run(["claude", "plugin", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)


def _list_json(run: RunFn, *args: str) -> list[dict[str, Any]] | None:
    listed = _claude(*args, "--json", run=run)
    return json.loads(listed.stdout or "[]") if listed.returncode == 0 else None


def _marketplace_source(declared: Settings) -> str | None:
    source = declared.get("source", {})
    return {"github": source.get("repo"), "git": source.get("url")}.get(source.get("source"))


def _enabled_plugins(settings: Settings) -> tuple[str, ...]:
    return tuple(sorted(pid for pid, on in settings.get("enabledPlugins", {}).items() if on))


def _declared_marketplaces(settings: Settings) -> frozenset[str]:
    return frozenset(settings.get("extraKnownMarketplaces", {}))


def _managed_marketplaces(settings: Settings) -> frozenset[str]:
    return _declared_marketplaces(settings) | LEGACY_MARKETPLACES


def _marketplace_adds(settings: Settings, registered: frozenset[str]) -> tuple[Action, ...]:
    declared = settings.get("extraKnownMarketplaces", {})
    return tuple(
        Action(f"add marketplace {name}", ("marketplace", "add", source))
        for name, source in ((n, _marketplace_source(d)) for n, d in declared.items())
        if source and name not in registered
    )


def _install_actions(plugin: str, enabled: bool) -> tuple[Action, ...]:
    install = Action(f"install {plugin}", ("install", plugin, "--scope", "user"))
    if enabled:
        return (install,)
    # `claude plugin install` enables the plugin in settings.json.
    return (install, Action(f"disable {plugin}", ("disable", plugin, "--scope", "user")))


def _plugin_installs(settings: Settings, installed: tuple[str, ...]) -> tuple[Action, ...]:
    return tuple(
        action
        for plugin, enabled in sorted(settings.get("enabledPlugins", {}).items())
        if plugin not in installed and not plugin.endswith(UNMANAGED_SUFFIXES)
        for action in _install_actions(plugin, bool(enabled))
    )


def _plugin_removals(settings: Settings, installed: tuple[str, ...]) -> tuple[Action, ...]:
    enabled, managed = _enabled_plugins(settings), _managed_marketplaces(settings)
    declared = settings.get("enabledPlugins", {})
    stale = [p for p in installed if p not in declared and p.partition("@")[2] in managed]
    return tuple(Action(f"uninstall {p}", ("uninstall", p, "--scope", "user")) for p in stale) if enabled else ()


def _marketplace_removals(settings: Settings, registered: frozenset[str]) -> tuple[Action, ...]:
    if not _enabled_plugins(settings):
        return ()
    stale = sorted((registered & LEGACY_MARKETPLACES) - _declared_marketplaces(settings))
    return tuple(Action(f"remove marketplace {n}", ("marketplace", "remove", n)) for n in stale)


def _updates(settings: Settings, installed: tuple[str, ...]) -> tuple[Action, ...]:
    gone = {a.args[1] for a in _plugin_removals(settings, installed)}
    return tuple(
        Action(f"update {p}", ("update", p, "--scope", "user"))
        for p in installed
        if p not in gone and not p.endswith(UNMANAGED_SUFFIXES)
    )


def plan_actions(settings: Settings, registered: frozenset[str], installed: tuple[str, ...]) -> tuple[Action, ...]:
    """Ordered actions that sync Claude Code with settings; uninstalls and marketplace adds/removes cover only managed marketplaces.

    Legacy marketplaces go before adds because a renamed marketplace collides with its old name.
    """
    return (
        *_plugin_removals(settings, installed),
        *_marketplace_removals(settings, registered),
        *_marketplace_adds(settings, registered),
        Action("refresh marketplaces", ("marketplace", "update")),
        *_plugin_installs(settings, installed),
        *_updates(settings, installed),
    )


def _snapshot(run: RunFn) -> tuple[frozenset[str], tuple[str, ...]] | None:
    marketplaces, plugins = _list_json(run, "marketplace", "list"), _list_json(run, "list")
    if marketplaces is None or plugins is None:
        return None
    user_ids = dict.fromkeys(e["id"] for e in plugins if e.get("scope") == "user")
    return frozenset(m["name"] for m in marketplaces), tuple(user_ids)


def _apply(action: Action, logger: Logger, run: RunFn) -> bool:
    if logger.dry_run_notice(f"Would {action.label}."):
        return True
    logger.info(f"Running: {action.label}")
    try:
        result = _claude(*action.args, run=run)
    except OSError as exc:
        logger.warn(f"Could not {action.label}: {exc}")
        return False
    if result.returncode != 0:
        logger.warn(f"Could not {action.label}: {result.stderr.strip() or result.stdout.strip()}")
        return False
    return True


def _restore_disabled_flag(settings_file: Path | None, plugin: str, logger: Logger) -> None:
    if settings_file is None:
        return
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
        enabled = settings.setdefault("enabledPlugins", {})
        if enabled.get(plugin) is False:
            return
        enabled[plugin] = False
        mode = stat.S_IMODE(settings_file.stat().st_mode)
        fsutil.atomic_write_text(settings_file, settings_drift.render(settings), mode)
    except (OSError, ValueError) as exc:
        logger.warn(f"Could not set {plugin} back to false in {settings_file}: {exc}; the next apply reports drift.")


def _apply_in_order(actions: tuple[Action, ...], logger: Logger, run: RunFn, settings_file: Path | None) -> None:
    """Applies actions one by one, skipping the disable of a plugin whose install failed. Afterwards every plugin
    that had a disable action is set to false in the settings file, whatever an install or a dependency did to it, so
    the file matches the recorded baseline."""
    not_installed: set[str] = set()
    for action in actions:
        verb, target = action.args[0], action.args[1]
        if verb == "disable" and target in not_installed:
            continue
        if not _apply(action, logger, run) and verb == "install":
            not_installed.add(target)
    if not logger.dry_run:
        for target in dict.fromkeys(a.args[1] for a in actions if a.args[0] == "disable"):
            _restore_disabled_flag(settings_file, target, logger)


def _apply_all(actions: tuple[Action, ...], logger: Logger, run: RunFn, settings_file: Path | None) -> None:
    updates = [a for a in actions if a.args[0] == "update"]
    _apply_in_order(tuple(a for a in actions if a not in updates), logger, run, settings_file)
    workers = 1 if logger.dry_run else UPDATE_WORKERS
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda a: _apply(a, logger, run), updates))


def update_claude_plugins(
    logger: Logger, settings: Settings, run: RunFn = subprocess.run, settings_file: Path | None = None,
) -> None:
    """Applies (or, in a dry run, prints) the plan that syncs Claude Code with settings. Warns instead of raising."""
    try:
        snapshot = _snapshot(run)
        if snapshot is None:
            logger.warn("Could not list Claude Code plugins; skipping plugin sync.")
            return
        actions = plan_actions(settings, *snapshot)
        _apply_all(actions, logger, run, settings_file)
    except FileNotFoundError:
        logger.warn("claude is not installed; skipping plugin sync.")
        return
    except (json.JSONDecodeError, KeyError) as exc:
        logger.warn(f"Unexpected `claude plugin` output ({exc!r}); skipping plugin sync.")
        return
    verb = "Planned" if logger.dry_run else "Attempted"
    logger.info(f"{verb} {len(actions)} Claude Code plugin action(s); restart Claude Code to apply.")
