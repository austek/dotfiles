"""The apt package install and the .deb files listed in packages/github_bins.txt."""
from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path

from dotfiles_setup import checksums, flatpak
from dotfiles_setup.deb_helpers import _is_older, deb_is_current
from dotfiles_setup.release_installers import SPEC_DATA, Resolved, download_with_cache
from dotfiles_setup.system_steps import SystemContext
from dotfiles_setup.tooling import dry_run_all

# Package names installed outside apt; the apt install skips them. Every release_specs.json package is one.
CUSTOM_INSTALL_PACKAGES = frozenset({
    "oh-my-zsh", "sdkman", "nvm", "ruff", "coderabbit", "auditr", "sonarqube-cli", "uv",
    "cargo-audit", "llvm-tools-preview", *SPEC_DATA,
})

# An overlay list may still name these; apt cannot locate them and would fail the whole install.
RETIRED_PACKAGES = frozenset({"antigravity-ide"})

# Custom entries whose installer leaves a dpkg package of the same name.
DPKG_BACKED_CUSTOM = frozenset({"zoom"})

PIN_PREFIX = "github:"


# The upgrade output is hidden, so a dpkg conffile prompt would hang the run unseen.
KEEP_LOCAL_CONFIG = ("-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold")


def is_apt_package(name: str) -> bool:
    return (
        name not in CUSTOM_INSTALL_PACKAGES | RETIRED_PACKAGES
        and not flatpak.is_flatpak_entry(name)
        and not name.startswith(PIN_PREFIX)
    )


def _remove_superseded_lists(ctx: SystemContext, sources_dir: Path) -> None:
    """Some packages drop a legacy .list next to a stow-managed .sources of the same name."""
    for sources in sorted(sources_dir.glob("*.sources")):
        legacy = sources.with_suffix(".list")
        if legacy.is_file():
            ctx.t.logger.info(f"Removing duplicate apt source: {legacy.name} (superseded by {sources.name})")
            ctx.t.run(["sudo", "rm", "-f", str(legacy)])


def _to_install(ctx: SystemContext, install: Sequence[str] | None) -> list[str]:
    names = ctx.packages if install is None else install
    return sorted(p for p in names if is_apt_package(p) and p not in ctx.skipped)


def install_packages(
    ctx: SystemContext, sources_dir: Path = Path("/etc/apt/sources.list.d"), install: Sequence[str] | None = None,
) -> bool:
    """Installs `install` when given (the plan's list, not checked again), else every wanted package."""
    logger = ctx.t.logger
    logger.step("Step 4: Installing packages...")
    apt_packages = _to_install(ctx, install)
    if not apt_packages:
        (logger.warn if install is None else logger.info)("No apt packages to install.")
        return True
    if dry_run_all(ctx.t, "Would update package lists",
                   f"Would install {len(apt_packages)} apt packages: {' '.join(apt_packages)}"):
        return True
    _remove_superseded_lists(ctx, sources_dir)
    logger.info("Updating package lists...")
    if not ctx.quiet("sudo", "apt-get", "update"):
        return False
    logger.info(f"Installing {len(apt_packages)} apt packages...")
    if not ctx.quiet("sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", *apt_packages):
        return False
    logger.success("All apt packages installed.")
    _remove_superseded_lists(ctx, sources_dir)
    return True


def _bin_entries(listing: Path) -> list[tuple[str, str, str, str]]:
    """Returns (line, repo, version, filename) for each non-comment line; missing fields come back empty."""
    entries = []
    for line in listing.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = (line.split() + ["", "", ""])[:3]
        entries.append((line, *fields))
    return entries


def _listed_pins(packages_dir: Path) -> frozenset[str]:
    """`github:<user>/<repo>` names that an `apt_*.txt` list carries; those pins are wanted only where the machine's preset lists name them."""
    lines = (line.strip() for path in packages_dir.glob("apt_*.txt") for line in path.read_text().splitlines())
    return frozenset(line for line in lines if line.startswith(PIN_PREFIX))


def pin_entries(listing: Path) -> tuple[str, ...]:
    """`github:<user>/<repo>` for each valid line of the listing that no `apt_*.txt` list claims; empty when the file is absent."""
    if not listing.is_file():
        return ()
    claimed = _listed_pins(listing.parent)
    pins = (
        f"{PIN_PREFIX}{repo}" for _, repo, version, filename in _bin_entries(listing) if repo and version and filename
    )
    return tuple(pin for pin in pins if pin not in claimed)


def _wanted_bins(ctx: SystemContext, listing: Path) -> list[tuple[str, str, str, str]]:
    return [
        entry for entry in _bin_entries(listing)
        if not all(entry[1:]) or f"{PIN_PREFIX}{entry[1]}" in ctx.packages
    ]


def _installed_version(ctx: SystemContext, filename: str) -> str | None:
    package = filename.split("_", 1)[0]
    listing = ctx.t.run(
        ["dpkg", "-l"], capture_output=True, text=True, env={**os.environ, "COLUMNS": "400"},
    ).stdout or ""
    match = re.search(rf"^ii  {re.escape(package)}(?::\S+)?\s+(\S+)", listing, re.MULTILINE)
    return match.group(1) if match else None


def _leave_reason(ctx: SystemContext, filename: str, version: str) -> str | None:
    """Why a pinned .deb needs no install: it is at the pin, newer than it, or dpkg cannot compare the two."""
    installed = _installed_version(ctx, filename)
    package = filename.split("_", 1)[0]
    if installed is None:
        return None
    if deb_is_current(installed, version):
        return f"Package {package} is already at v{version}. Skipping."
    match _is_older(ctx.t, installed, version):
        case True:
            return None
        case False:
            return f"{package} v{installed} is newer than the pin v{version}; leaving it."
        case None:
            return f"Could not compare {package} v{installed} with the pin v{version}; leaving it."


def pending_github_bins(ctx: SystemContext) -> list[str]:
    """Filenames of listed .debs that are absent or older than the pinned version."""
    listing = ctx.dotfiles_dir / "packages" / "github_bins.txt"
    if not listing.is_file():
        return []
    return [
        filename for _, repo, version, filename in _wanted_bins(ctx, listing)
        if repo and version and filename and _leave_reason(ctx, filename, version) is None
    ]


def _install_deb(ctx: SystemContext, repo: str, version: str, filename: str, temp_dir: Path) -> None:
    logger = ctx.t.logger
    url = f"https://github.com/{repo}/releases/download/v{version}/{filename}"
    deb = temp_dir / filename
    logger.info(f"Fetching {filename} v{version} from {repo}...")
    try:
        hit = download_with_cache(
            ctx.t, f"github-bins/{repo}", Resolved(version, url, f"{version}-{filename}"), deb,
            verify=lambda path: checksums.verify_file(ctx.t.checksums, url, path),
        )
    except (OSError, ValueError) as error:
        logger.error(f"Failed to download {filename} from {url}: {error}")
        return
    if hit:
        logger.info("(using cached .deb)")
    logger.info(f"Installing {filename}...")
    if ctx.quiet("sudo", "dpkg", "-i", str(deb)):
        logger.success(f"Successfully installed {filename}.")
    else:
        logger.error(f"Failed to install {filename}. Running 'apt --fix-broken install'...")
        ctx.quiet("sudo", "apt-get", "-y", "--fix-broken", "install")


def _should_install(ctx: SystemContext, filename: str, version: str, only: Collection[str] | None) -> str | None:
    """None to install; otherwise the reason to leave it. With `only` (the plan's list) a file outside it is left, and one inside it is still checked so an install made after planning is never downgraded."""
    if only is not None and filename not in only:
        return f"{filename} is not in the plan; leaving it."
    return _leave_reason(ctx, filename, version)


def install_github_bins(ctx: SystemContext, only: Collection[str] | None = None) -> None:
    logger = ctx.t.logger
    logger.step("Step 5: Installing .deb packages from GitHub...")
    listing = ctx.dotfiles_dir / "packages" / "github_bins.txt"
    if not listing.is_file() or listing.stat().st_size == 0:
        logger.warn("github_bins.txt not found or is empty. Skipping.")
        return
    entries = _wanted_bins(ctx, listing)
    if logger.dry_run:
        for _, repo, version, filename in entries:
            if repo and version and filename:
                logger.dry_run_notice(f"Would download and install {filename} from {repo} v{version}")
        return
    with tempfile.TemporaryDirectory() as temp_dir:
        for line, repo, version, filename in entries:
            if not (repo and version and filename):
                logger.error(f"Invalid line in github_bins.txt: '{line}'")
            elif (reason := _should_install(ctx, filename, version, only)) is not None:
                logger.info(reason)
            else:
                _install_deb(ctx, repo, version, filename, Path(temp_dir))


def upgradable_names(ctx: SystemContext) -> tuple[str, ...] | None:
    """Packages a dist-upgrade would change, from a simulated run against the local apt cache; None when it fails."""
    result = ctx.t.run(["apt-get", "-s", "dist-upgrade"], capture_output=True, text=True)
    if result.returncode != 0:
        ctx.t.logger.warn(f"Could not check for apt upgrades: {(result.stderr or '').strip() or 'apt-get -s failed'}")
        return None
    lines = (result.stdout or "").splitlines()
    return tuple(line.split()[1] for line in lines if line.startswith("Inst ") and len(line.split()) > 1)


def upgradable_count(ctx: SystemContext) -> int | None:
    names = upgradable_names(ctx)
    return None if names is None else len(names)


def report_upgradable(ctx: SystemContext) -> None:
    count = upgradable_count(ctx)
    if count:
        ctx.t.logger.info(f"{count} apt package(s) can be upgraded; run `dfctl apply --upgrade` to apply them.")


def upgrade_packages(ctx: SystemContext) -> bool:
    logger = ctx.t.logger
    logger.step("Upgrading installed apt packages...")
    if dry_run_all(ctx.t, "Would run apt-get update and dist-upgrade"):
        return True
    if not ctx.quiet("sudo", "apt-get", "update"):
        return False
    if not ctx.quiet("sudo", "DEBIAN_FRONTEND=noninteractive", "apt-get", "dist-upgrade", "-y", *KEEP_LOCAL_CONFIG):
        return False
    logger.success("Installed apt packages upgraded.")
    return True
