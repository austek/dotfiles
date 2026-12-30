"""The install: every setup step in run order, inside a sudo session and rollback log."""
from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotfiles_setup import (
    apt_components,
    apt_packages,
    apt_sources,
    claude_profile,
    claude_tools,
    desktop_defaults,
    flatpak,
    gpaste_settings,
    mise_trust,
    removals,
    secrets_env,
    stale_copies,
    stow,
    system_steps,
    terminfo,
    tool_upgrades,
    tools,
    uninstallers,
    user_links,
    zoom_shortcut,
    zsh_cache,
)
from dotfiles_setup.backends import InstallResult
from dotfiles_setup.log import Logger
from dotfiles_setup.plan_types import StepPlan, row
from dotfiles_setup.release_installers import user_bin_dir
from dotfiles_setup.result import Err, Ok
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.step_plans import STEP_ROWS
from dotfiles_setup.system_check import system_stage_reasons
from dotfiles_setup.system_steps import SudoSession, SystemContext
from dotfiles_setup.tooling import Tooling, dry_run_all

Step = tuple[str, Callable[[], bool | None]]
INTERRUPTED_EXIT_CODE = 130
SYSTEM_STEPS = frozenset({
    "install_core_deps", "disable_snapd", "install_sysctl", "strip_snap_from_system_path", "configure_apt_sources",
    "enable_apt_components", "install_system_tools", "install_packages", "upgrade_packages", "remove_apt_packages", "install_github_bins", "configure_docker_group",
    "change_shell", "set_default_terminal", "uninstall_system_tools",
})


@dataclass(frozen=True)
class FlowInputs:
    t: Tooling
    dotfiles_dir: Path
    preset_name: str
    packages: frozenset[str]
    overlay_root: Path | None
    force: bool
    stamp: str
    euid: int = field(default_factory=os.geteuid)
    system: Literal["auto", "always", "never"] = "auto"
    upgrade: bool = False
    removals: tuple[str, ...] = ()
    removed: list[str] = field(default_factory=list)
    interactive: bool = False
    plans: tuple[StepPlan, ...] = ()
    prune: bool = False


def _announce(t: Tooling, kind: str, names: tuple[str, ...]) -> None:
    for name in names:
        t.logger.info(f"Would remove {kind} {name}")


def _remove_flatpak_apps(inputs: FlowInputs, changes: RollbackLog, failed: list[str]) -> None:
    t = inputs.t
    if failed:
        if inputs.removals:
            t.logger.warn("Skipping removals: a Flatpak install failed.")
        return
    split = removals.split_removals(inputs.removals)
    if t.logger.dry_run:
        _announce(t, "Flatpak app", split.flatpak)
        return
    present = removals.installed_only(t, split).flatpak
    gone = removals.remove_flatpaks(t, changes, present)
    inputs.removed.extend(f"{flatpak.PREFIX}{app_id}" for app_id in gone)


def _remove_apt_packages(inputs: FlowInputs, ctx: SystemContext, failed: list[str]) -> None:
    t = inputs.t
    if failed:
        return
    split = removals.split_removals(inputs.removals)
    if t.logger.dry_run:
        _announce(t, "apt package", (*split.apt, *split.debs))
        return
    present = removals.installed_only(t, split)
    deb_names = frozenset(removals.dpkg_name(entry) for entry in present.debs)
    covered = removals.dpkg_names(inputs.packages)
    gone = removals.remove_apt(ctx, [name for name in present.apt if name not in covered], deb_names)
    inputs.removed.extend(removals.entries_for(present, gone))


def _report_unremoved(inputs: FlowInputs) -> None:
    manual = set(removals.split_removals(inputs.removals).manual)
    left = [e for e in inputs.removals if e not in set(inputs.removed) and e not in manual]
    if left and not inputs.t.logger.dry_run:
        inputs.t.logger.warn(f"not removed: {', '.join(left)}; they will be offered again next run")


def _uninstall_one(t: Tooling, name: str) -> None:
    if dry_run_all(t, f"Would uninstall {name}"):
        return
    if uninstallers.remove(t, name):
        t.logger.say(f"Removed {name}; deleted data cannot be restored by rollback.")
    else:
        t.logger.warn(f"Could not fully remove {name}; it is offered again next run.")


def _held_back_message(inputs: FlowInputs, found: tuple[str, ...]) -> str:
    root = [n for n in found if inputs.system == "never" and uninstallers.needs_root(inputs.t, n)]
    also = f"; {', '.join(root)} also needs the system stage (use --system)" if root else ""
    return f"Uninstall held back (pass --prune to remove{also}): {', '.join(found)}"


def _run_uninstalls(inputs: FlowInputs, names: tuple[str, ...]) -> None:
    t = inputs.t
    for name in uninstallers.unknown(names):
        t.logger.warn(f"uninstall entry '{name}' is not in the registry; nothing removed.")
    found = uninstallers.pending(t, names)
    if found and not inputs.prune:
        t.logger.info(_held_back_message(inputs, found))
        return
    for name in found:
        if not uninstallers.needs_root(t, name):
            _uninstall_one(t, name)


def _pending_root_uninstalls(inputs: FlowInputs) -> tuple[str, ...]:
    """Empty when the list cannot be read; `uninstall_tools` reports that."""
    match uninstallers.load(inputs.dotfiles_dir, inputs.overlay_root):
        case Ok(value=names):
            return tuple(name for name in names if uninstallers.needs_root(inputs.t, name))
        case Err():
            return ()


def _uninstall_system_tools(inputs: FlowInputs) -> None:
    if inputs.prune:
        for name in _pending_root_uninstalls(inputs):
            _uninstall_one(inputs.t, name)


def _warn_skipped_root_uninstalls(inputs: FlowInputs) -> None:
    names = _pending_root_uninstalls(inputs) if inputs.prune else ()
    if names:
        inputs.t.logger.warn(f"uninstall of {', '.join(names)} skipped: system stage not run (use --system)")


def _uninstall_tools(inputs: FlowInputs) -> None:
    match uninstallers.load(inputs.dotfiles_dir, inputs.overlay_root):
        case Err(error=message):
            inputs.t.logger.warn(message)
        case Ok(value=names):
            _run_uninstalls(inputs, names)


def _report_skipped_sources(ctx: SystemContext) -> None:
    if ctx.skipped:
        ctx.t.logger.warn(f"Not installed because their apt server was unreachable: {', '.join(sorted(ctx.skipped))}. "
                          "Re-run the install to retry them.")


def _warn_skipped_apt_removals(inputs: FlowInputs) -> None:
    split = removals.split_removals(inputs.removals)
    if split.apt or split.debs:
        inputs.t.logger.warn("apt removals skipped: system stage not run (use --system)")


def _planned(inputs: FlowInputs, step: str) -> tuple[str, ...] | None:
    """The install list the plan holds for `step`, or None when there is no plan and the step checks for itself."""
    found = row(inputs.plans, step)
    return found.install if found is not None and found.known else None


def _upgrade_steps(inputs: FlowInputs, ctx: SystemContext) -> list[Step]:
    if inputs.upgrade:
        return [("upgrade_packages", lambda: apt_packages.upgrade_packages(ctx))]
    return [("report_upgradable", lambda: apt_packages.report_upgradable(ctx))]


def _tool_upgrade_steps(inputs: FlowInputs, packages: frozenset[str]) -> list[Step]:
    if not inputs.upgrade:
        return []
    return [("upgrade_tools", lambda: tool_upgrades.upgrade_tools(inputs.t, packages))]


def build_steps(inputs: FlowInputs, packages: frozenset[str], changes: RollbackLog) -> list[Step]:
    t = inputs.t
    ctx = SystemContext(t, inputs.dotfiles_dir, packages, changes, inputs.removals, interactive=inputs.interactive)
    failed: list[str] = []
    stow_plan = stow.StowPlan(
        t, inputs.dotfiles_dir, inputs.overlay_root, inputs.force,
        t.home / ".local/state/dotfiles/stow-backups", inputs.stamp, changes, inputs.preset_name,
    )
    return [
        ("install_core_deps", lambda: system_steps.install_core_deps(ctx)),
        ("disable_snapd", lambda: system_steps.disable_snapd(ctx)),
        ("install_sysctl", lambda: system_steps.install_sysctl(ctx)),
        ("strip_snap_from_system_path", lambda: system_steps.strip_snap_from_system_path(ctx)),
        ("configure_apt_sources", lambda: apt_sources.configure_apt_sources(ctx)),
        ("enable_apt_components", lambda: apt_components.enable_multiverse(ctx)),
        ("install_tools", lambda: tools.install_tools(t, packages, changes)),
        ("install_user_binaries", lambda: tools.install_user_binaries(t, packages, changes, inputs.upgrade)),
        ("link_user_tools", lambda: user_links.link_user_tools(t, packages, changes)),
        ("install_ghostty_terminfo", lambda: terminfo.install_ghostty_terminfo(t, inputs.dotfiles_dir / terminfo.SOURCE_RELATIVE, changes)),
        ("install_system_tools", lambda: tools.install_system_tools(t, packages, inputs.upgrade)),
        ("install_packages", lambda: apt_packages.install_packages(ctx, install=_planned(inputs, "apt"))),
        *_upgrade_steps(inputs, ctx),
        ("trust_dotfiles_mise", lambda: mise_trust.trust_dotfiles_config(t, inputs.dotfiles_dir, changes)),
        ("install_flatpaks", lambda: failed.extend(
            flatpak.install_flatpaks(t, packages, inputs.upgrade, only=_planned(inputs, "flatpak")))),
        ("remove_flatpaks", lambda: _remove_flatpak_apps(inputs, changes, failed)),
        ("remove_apt_packages", lambda: _remove_apt_packages(inputs, ctx, failed)),
        ("report_unremoved", lambda: _report_unremoved(inputs)),
        ("report_skipped_sources", lambda: _report_skipped_sources(ctx)),
        ("install_post_apt_tools", lambda: tools.install_post_apt_tools(t, packages)),
        ("enable_gpaste_extension", lambda: system_steps.enable_gpaste_extension(ctx)),
        ("install_github_bins", lambda: apt_packages.install_github_bins(ctx, only=_planned(inputs, "github debs"))),
        ("configure_docker_group", lambda: system_steps.configure_docker_group(ctx)),
        ("configure_dotfiles", lambda: stow.configure_dotfiles(stow_plan)),
        ("refresh_zsh_completion_cache", lambda: zsh_cache.refresh_zsh_completion_cache(t)),
        ("ensure_secrets_env", lambda: secrets_env.ensure_secrets_env(t, changes)),
        ("retire_claude_profile", lambda: claude_profile.retire_claude_profile(t)),
        ("uninstall_tools", lambda: _uninstall_tools(inputs)),
        ("uninstall_system_tools", lambda: _uninstall_system_tools(inputs)),
        ("configure_claude_tools", lambda: claude_tools.configure_claude_tools(t)),
        *_tool_upgrade_steps(inputs, packages),
        ("report_stale_copies", lambda: stale_copies.report_stale_copies(t, stale_copies.managed_names(packages))),
        ("change_shell", lambda: desktop_defaults.change_shell(t)),
        ("set_default_terminal", lambda: desktop_defaults.set_default_terminal(t)),
        ("disable_ibus_unicode_hotkey", lambda: desktop_defaults.disable_ibus_unicode_hotkey(t)),
        ("configure_zoom_shortcut", lambda: zoom_shortcut.configure_zoom_shortcut(t, packages, inputs.dotfiles_dir, changes)),
        ("configure_gpaste", lambda: gpaste_settings.configure_gpaste(t, packages, changes)),
    ]


def _dry_run_steps(inputs: FlowInputs, steps: list[Step]) -> list[Step]:
    """With a plan, a dry run lets only the steps the plan could not check print their 'Would ...' lines."""
    if not (inputs.t.logger.dry_run and inputs.plans):
        return steps
    unknown = {plan.step for plan in inputs.plans if not plan.known}
    return [step for step in steps if STEP_ROWS.get(step[0]) in unknown]


def _run_steps(steps: list[Step], logger: Logger, log: RollbackLog) -> InstallResult:
    for name, step in steps:
        if step() is False:
            message = f"Step '{name}' failed. See output above."
            return InstallResult(False, 1, message, rollback_pending=not logger.dry_run)
    log.discard()
    return InstallResult(True, 0, "")


def _start_log(inputs: FlowInputs, logger: Logger) -> RollbackLog:
    log = RollbackLog.for_home(inputs.t.home)
    if not logger.dry_run:
        pending = len(log.entries())
        if pending:
            logger.warn(f"Keeping {pending} rollback entries from an earlier unfinished run ({log.path}).")
        log.path.touch()
        logger.info(f"Rollback tracking enabled. Log: {log.path}")
    return log


@contextmanager
def _user_bin_on_path(t: Tooling) -> Iterator[None]:
    """pipx and cargo install into ~/.local/bin, which a later step must be able to run."""
    original = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{user_bin_dir(t)}:{original}"
    try:
        yield
    finally:
        os.environ["PATH"] = original


def _system_stage_wanted(inputs: FlowInputs, ctx: SystemContext) -> bool:
    logger = inputs.t.logger
    if inputs.system != "auto":
        return inputs.system == "always"
    if inputs.upgrade:
        logger.info("System stage needed: --upgrade was requested.")
        return True
    reasons = system_stage_reasons(ctx, plans=inputs.plans) if inputs.plans else system_stage_reasons(ctx)
    if reasons:
        logger.info(f"System stage needed: {'; '.join(reasons)}.")
        return True
    logger.info("System stage is up to date; skipping the sudo steps (--system forces them).")
    return False


def _system_stage(inputs: FlowInputs, ctx: SystemContext) -> bool:
    wanted = _system_stage_wanted(inputs, ctx)
    if not wanted:
        _warn_skipped_apt_removals(inputs)
        _warn_skipped_root_uninstalls(inputs)
    return wanted


def run_install(inputs: FlowInputs) -> InstallResult:
    logger = inputs.t.logger
    if inputs.euid == 0:
        logger.error("This script must not be run as root. Use 'sudo' when prompted.")
        return InstallResult(False, 1, "Refusing to run as root.")
    packages = inputs.packages
    logger.info(f"Found {len(packages)} unique packages to install.")
    log = _start_log(inputs, logger)
    ctx = SystemContext(inputs.t, inputs.dotfiles_dir, packages, log, inputs.removals)
    system = _system_stage(inputs, ctx)
    session = SudoSession(ctx)
    try:
        if system and not session.start():
            return InstallResult(False, 1, "Could not obtain sudo credentials.")
        steps = [step for step in build_steps(inputs, packages, log) if system or step[0] not in SYSTEM_STEPS]
        steps = _dry_run_steps(inputs, steps)
        with _user_bin_on_path(inputs.t):
            return _run_steps(steps, logger, log)
    except KeyboardInterrupt:
        return InstallResult(False, INTERRUPTED_EXIT_CODE, "Interrupted.", rollback_pending=not logger.dry_run)
    finally:
        session.stop()


def print_completion_banner(logger: Logger) -> None:
    rule = "----------------------------------------------------"
    print()
    logger.banner(rule)
    if logger.dry_run:
        logger.banner("Dry-run complete! No changes were made.")
        logger.banner("Run without --dry-run to execute the setup.")
    else:
        logger.banner("Setup complete!")
        logger.banner("Please log out and log back in for all changes (especially the new shell) to apply.")
        logger.banner("Don't forget to manually add any secrets to ~/.config/dotfiles/secrets.env")
        logger.banner(
            "For Claude Code to control Chrome, install the 'Claude' extension from the Chrome Web Store and run "
            "'claude --chrome' once to complete onboarding (this pairing is per-machine and can't be scripted)."
        )
    logger.banner(rule)
