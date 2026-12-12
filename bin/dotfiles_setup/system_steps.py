"""System-level steps that need root. A step returns False to stop the run and records its changes for rollback."""
from __future__ import annotations

import getpass
import shutil
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

from dotfiles_setup.result import Err, Ok, Result
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling, dry_run_all

CORE_PACKAGES = (
    "curl", "gpg", "stow", "zsh", "wget", "sed", "build-essential", "unzip", "zip", "software-properties-common",
    "openssl",
)
SYSCTL_SOURCE = "system/etc/sysctl.d"
SYSCTL_TARGET = Path("/etc/sysctl.d")
GPASTE_ID = "GPaste@gnome-shell-extensions.gnome.org"
SUDO_REFRESH_SECONDS = 60


TIMEOUT_EXIT_CODE = 124


def failure_reason(returncode: int, output: str) -> str:
    """The last line a failed command printed, which for a traceback is the exception."""
    if returncode == TIMEOUT_EXIT_CODE:
        return "timed out"
    last = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "")
    return last or f"exit status {returncode}"


@dataclass(frozen=True)
class SystemContext:
    t: Tooling
    dotfiles_dir: Path
    packages: Collection[str]
    changes: RollbackLog
    removals: Collection[str] = ()
    skipped: set[str] = field(default_factory=set)
    interactive: bool = False
    ask: Callable[[str], str] = input

    def quiet(self, *argv: str, cwd: Path | None = None) -> bool:
        return self.t.logger.quiet_run(list(argv), run=self.t.run, cwd=cwd).returncode == 0

    def attempt(self, *argv: str) -> Result[None]:
        """Runs argv without printing its output; a failure comes back as a one-line reason, the output goes to syslog."""
        done = self.t.run(list(argv), capture_output=True, text=True)
        if done.returncode == 0:
            return Ok(None)
        output = (done.stdout or "") + (done.stderr or "")
        self.t.logger.record(f"{' '.join(argv)} exited {done.returncode}\n{output}", "warning", transcribe=False)
        return Err(failure_reason(done.returncode, output))

    def track(self, entry: str) -> None:
        self.changes.track(entry, dry_run=self.t.logger.dry_run)


class SudoSession:
    """Keeps sudo credentials fresh for the length of a run."""

    def __init__(self, ctx: SystemContext) -> None:
        self._ctx = ctx
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._refresh, daemon=True)

    def _refresh(self) -> None:
        while not self._stop.wait(SUDO_REFRESH_SECONDS):
            self._ctx.t.run(["sudo", "-n", "true"], capture_output=True)

    def start(self) -> bool:
        t = self._ctx.t
        t.logger.info("This script requires sudo access to install packages and configure the system.")
        if dry_run_all(t, "Would verify sudo credentials and start refresh loop"):
            return True
        # Passwordless sudo (CI, containers) is already valid; `sudo -v` can still demand a terminal there.
        if t.run(["sudo", "-n", "true"], capture_output=True).returncode != 0 and t.run(["sudo", "-v"]).returncode != 0:
            t.logger.error("Sudo password entry failed or was cancelled.")
            return False
        self._thread.start()
        t.logger.step("Sudo credentials verified. Starting setup...")
        return True

    def stop(self) -> None:
        self._stop.set()


def install_core_deps(ctx: SystemContext) -> bool:
    t = ctx.t
    t.logger.step("Step 1: Installing core dependencies (curl, gpg, stow, zsh)...")
    if dry_run_all(t, f"Would install: {', '.join(CORE_PACKAGES)}"):
        return True
    if not ctx.quiet("sudo", "apt-get", "install", "-y", *CORE_PACKAGES):
        return False
    t.logger.success("Core dependencies installed.")
    return True


def _installed_snaps(ctx: SystemContext) -> list[str]:
    listing = ctx.t.run(["snap", "list", "--all"], capture_output=True, text=True).stdout or ""
    return [line.split()[0] for line in listing.splitlines()[1:] if line.strip()]


def _remove_snaps(ctx: SystemContext) -> bool:
    logger = ctx.t.logger
    snaps = _installed_snaps(ctx)
    if snaps:
        logger.info(f"Removing {len(snaps)} snap packages...")
    else:
        logger.info("No snap packages found to remove.")
    for snap in snaps:
        logger.info(f"Removing snap package: {snap}")
        if not ctx.quiet("sudo", "snap", "remove", "--purge", snap):
            logger.warn(f"Failed to remove snap package '{snap}'. Continuing...")
    logger.info("Removing snapd apt package...")
    if not ctx.quiet("sudo", "apt-get", "remove", "-y", "--purge", "snapd"):
        logger.warn("Failed to remove snapd apt package (it may be already removed).")
    if not ctx.quiet("sudo", "apt-get", "-y", "autoremove", "--purge"):
        return False
    logger.success("Snapd and all snap packages removed.")
    return True


def _has_snap() -> bool:
    return shutil.which("snap") is not None


def disable_snapd(ctx: SystemContext) -> bool:
    logger = ctx.t.logger
    logger.step("Step 2: Disabling and removing snapd...")
    logger.info("Stowing 'system' package to / to block snapd...")
    if dry_run_all(ctx.t, "Would stow 'system' package to / (includes snapd block preferences)"):
        removal = "Would remove snap packages and snapd" if _has_snap() else "Snapd not installed, would skip removal"
        dry_run_all(ctx.t, removal)
        return True
    stowed = ctx.quiet(
        "sudo", "stow", f"--dir={ctx.dotfiles_dir}", "--restow", "--target=/", "--verbose=1", "--ignore=sysctl\\.d", "system",
        cwd=ctx.dotfiles_dir,
    )
    if stowed:
        ctx.track("STOW_ROOT:system")
    if not _has_snap():
        logger.info("Snapd is not installed. Skipping removal.")
        return True
    return _remove_snaps(ctx)


def _sysctl_sources(ctx: SystemContext) -> list[Path]:
    return sorted((ctx.dotfiles_dir / SYSCTL_SOURCE).glob("*.conf"))


def _installed_copy(source: Path, target: Path) -> bool:
    installed = target / source.name
    if not installed.is_file() or installed.is_symlink():
        return False
    try:
        return installed.read_bytes() == source.read_bytes()
    except OSError:
        return False


def _unapplied_path(ctx: SystemContext) -> Path:
    return ctx.t.home / ".local/state/dotfiles-setup/sysctl-unapplied"


def _unapplied(ctx: SystemContext) -> set[str]:
    try:
        return set(_unapplied_path(ctx).read_text().split())
    except OSError:
        return set()


def _store_unapplied(ctx: SystemContext, names: set[str]) -> bool:
    path = _unapplied_path(ctx)
    try:
        if names:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(sorted(names)) + "\n")
        else:
            path.unlink(missing_ok=True)
    except OSError as error:
        ctx.t.logger.warn(f"Could not update {path}: {error}")
        return False
    return True


def sysctl_pending(ctx: SystemContext, target: Path = SYSCTL_TARGET) -> list[str]:
    """Names of the sysctl files that are not regular copies of the checkout's file in `target`, or failed to apply."""
    unapplied = _unapplied(ctx)
    return [s.name for s in _sysctl_sources(ctx) if s.name in unapplied or not _installed_copy(s, target)]


def install_sysctl(ctx: SystemContext, target: Path = SYSCTL_TARGET) -> bool:
    """Installs the pending sysctl files into `target` as regular files, then applies each with `sysctl -p`.

    `systemd-sysctl` did not apply a symlink into `/home` at boot, so a replaced file is backed up first.
    A file whose `sysctl -p` failed stays pending in a state file and is applied again without a new copy.
    """
    logger = ctx.t.logger
    logger.step("Step 2c: Installing sysctl settings as regular files...")
    pending = sysctl_pending(ctx, target)
    if not pending:
        logger.info("Sysctl settings are already installed.")
        return True
    if dry_run_all(ctx.t, f"Would install {', '.join(pending)} into {target} and reload the sysctl settings"):
        return True
    destinations = [target / name for name in pending]
    stale = [d for d in destinations if not _installed_copy(ctx.dotfiles_dir / SYSCTL_SOURCE / d.name, target)]
    installed = all(_install_and_mark_sysctl_file(ctx, destination) for destination in stale)
    return installed and _apply_sysctl_files(ctx, destinations)


def _install_and_mark_sysctl_file(ctx: SystemContext, destination: Path) -> bool:
    """Records `destination` as unapplied before installing it, so a run interrupted after the copy applies it next time."""
    return _store_unapplied(ctx, _unapplied(ctx) | {destination.name}) and _install_sysctl_file(ctx, destination)


def _install_sysctl_file(ctx: SystemContext, destination: Path) -> bool:
    """Moves an existing `destination` aside, then installs the checkout's file; rollback restores the old one."""
    if destination.is_symlink() or destination.exists():
        backup = f"{destination}.backup-{int(time.time())}"
        if not ctx.quiet("sudo", "mv", str(destination), backup):
            return False
        ctx.track(f"FILE_BACKUP:{backup}|{destination}")
    source = ctx.dotfiles_dir / SYSCTL_SOURCE / destination.name
    if not ctx.quiet("sudo", "install", "-m", "0644", str(source), str(destination)):
        return False
    ctx.track(f"FILE_CREATED:{destination}")
    return True


def _apply_sysctl_files(ctx: SystemContext, destinations: list[Path]) -> bool:
    """Applies each file on its own: `sysctl --system` also fails on an unrelated setting the kernel rejects."""
    results = [_apply_sysctl_file(ctx, destination) for destination in destinations]
    return all(results)


def _apply_sysctl_file(ctx: SystemContext, destination: Path) -> bool:
    if not ctx.quiet("sudo", "sysctl", "-p", str(destination)):
        ctx.t.logger.warn(f"Could not apply {destination}; once the setting is fixed, run `sudo sysctl -p {destination}`.")
        _store_unapplied(ctx, _unapplied(ctx) | {destination.name})
        return False
    return _store_unapplied(ctx, _unapplied(ctx) - {destination.name})


def strip_snap_from_system_path(ctx: SystemContext, env_file: Path = Path("/etc/environment")) -> bool:
    logger = ctx.t.logger
    logger.step("Step 2b: Removing /snap/bin from the system PATH...")
    if not _mentions_snap(env_file):
        logger.info(f"No /snap/bin in {env_file}. Skipping.")
        return True
    if dry_run_all(ctx.t, f"Would back up {env_file} and remove /snap/bin from its PATH"):
        return True
    backup = f"{env_file}.backup-{int(time.time())}"
    if not ctx.quiet("sudo", "cp", "-a", str(env_file), backup):
        return False
    ctx.track(f"FILE_BACKUP:{backup}")
    # Strip the colon along with the entry: a bare '' element in PATH means the cwd.
    if not ctx.quiet("sudo", "sed", "-i", "-e", "s#:/snap/bin##g", "-e", "s#/snap/bin:##g", str(env_file)):
        return False
    if _mentions_snap(env_file):
        logger.warn(f"Could not remove /snap/bin from {env_file} (is it the only PATH entry?). Left as-is.")
        return True
    logger.success(f"/snap/bin removed from {env_file} (backup: {backup}).")
    logger.warn("Log out and back in for the new system PATH to apply.")
    return True


def _mentions_snap(env_file: Path) -> bool:
    try:
        return "/snap/bin" in env_file.read_text()
    except OSError:
        return False


def enable_gpaste_extension(ctx: SystemContext) -> None:
    logger = ctx.t.logger
    if "gnome-shell-extension-gpaste" not in ctx.packages:
        return
    logger.step("Step 4b: Enabling GPaste GNOME Shell extension...")
    if shutil.which("gnome-extensions") is None:
        logger.warn("gnome-extensions command not found. Skipping GPaste extension enable.")
    elif dry_run_all(ctx.t, f"Would enable {GPASTE_ID}"):
        return
    elif ctx.t.run(["gnome-extensions", "enable", GPASTE_ID], capture_output=True).returncode == 0:
        logger.success("GPaste extension enabled.")
    else:
        logger.warn("Failed to enable GPaste extension (no active GNOME Shell session?).")
        logger.warn(f"Enable it manually with: gnome-extensions enable {GPASTE_ID}")


def _docker_group_exists(ctx: SystemContext) -> bool:
    return ctx.t.run(["getent", "group", "docker"], capture_output=True).returncode == 0


def _user_in_docker_group(ctx: SystemContext, user: str) -> bool:
    groups = ctx.t.run(["groups", user], capture_output=True, text=True).stdout or ""
    return "docker" in groups.replace(":", " ").split()


def docker_group_pending(ctx: SystemContext, user: str | None = None) -> bool:
    if "docker-ce" not in ctx.packages:
        return False
    return not _docker_group_exists(ctx) or not _user_in_docker_group(ctx, user or getpass.getuser())


def configure_docker_group(ctx: SystemContext, user: str | None = None) -> bool:
    if "docker-ce" not in ctx.packages:
        return True
    logger = ctx.t.logger
    user = user or getpass.getuser()
    logger.step("Step 6: Configuring docker group...")
    if logger.dry_run:
        if not _docker_group_exists(ctx):
            logger.dry_run_notice("Would create docker group")
        if _user_in_docker_group(ctx, user):
            logger.info(f"User {user} is already in docker group.")
        else:
            logger.dry_run_notice(f"Would add user {user} to docker group")
        return True
    if not _docker_group_exists(ctx):
        logger.info("Creating docker group...")
        if ctx.t.run(["sudo", "groupadd", "docker"]).returncode != 0:
            return False
    if _user_in_docker_group(ctx, user):
        logger.info(f"User {user} is already in docker group.")
        return True
    logger.info(f"Adding user {user} to docker group...")
    if ctx.t.run(["sudo", "usermod", "-aG", "docker", user]).returncode != 0:
        return False
    ctx.track(f"DOCKER_GROUP:{user}")
    logger.success("User added to docker group.")
    return True
