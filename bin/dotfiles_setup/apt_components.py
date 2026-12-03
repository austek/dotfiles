"""Enables the apt component that some wanted packages come from, before apt installs them."""
from __future__ import annotations

import json
import time
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from dotfiles_setup import apt_official_sources
from dotfiles_setup.system_steps import SystemContext
from dotfiles_setup.tooling import dry_run_all

COMPONENT = "multiverse"
# Add every listed package that comes from COMPONENT, or apt cannot find it while the component is disabled.
MULTIVERSE_PACKAGES = frozenset({"mbrola", "mbrola-en1", "ubuntu-restricted-addons"})
# The system python carries python3-apt, which add-apt-repository also reads and rewrites apt's sources with.
LIST_OFFICIAL = ("/usr/bin/python3", "-I", apt_official_sources.__file__)
BACKUP_ROOT = Path("/var/backups/dotfiles-apt")


class Source(NamedTuple):
    file: str
    uri: str
    suite: str
    components: frozenset[str]


class Listing(NamedTuple):
    official: list[Source]
    files: list[str]


def _parse(output: str) -> Listing | None:
    try:
        listing = json.loads(output)
        official = [Source(row["file"], row["uri"], row["suite"], frozenset(row["components"])) for row in listing["official"]]
        return Listing(official, [str(file) for file in listing["files"]])
    except (ValueError, KeyError, TypeError):
        return None


def _official(ctx: SystemContext) -> Listing | None:
    """The enabled official Ubuntu binary sources and every sources file, or None when they cannot be read."""
    done = ctx.t.run(list(LIST_OFFICIAL), capture_output=True, text=True)
    return _parse(done.stdout or "") if done.returncode == 0 else None


def _missing(sources: Iterable[Source]) -> bool:
    # add-apt-repository merges a suite split over several entries, so the check does too.
    merged: dict[tuple[str, str], set[str]] = {}
    for source in sources:
        merged.setdefault((source.uri, source.suite), set()).update(source.components)
    return any(COMPONENT not in components for components in merged.values())


def pending(ctx: SystemContext) -> bool:
    """True when a wanted package needs the component and an official suite lacks it, or the sources cannot be read."""
    if not MULTIVERSE_PACKAGES.intersection(ctx.packages):
        return False
    listing = _official(ctx)
    return listing is None or _missing(listing.official)


def enable_multiverse(ctx: SystemContext) -> bool:
    if not MULTIVERSE_PACKAGES.intersection(ctx.packages):
        return True
    before = _official(ctx)
    if before is None:
        ctx.t.logger.error(f"Cannot read apt's official sources to check the {COMPONENT} component; is python3-apt installed?")
        return False
    if not _missing(before.official) or dry_run_all(ctx.t, f"Would enable the {COMPONENT} apt component"):
        return True
    if not _back_up_sources(ctx, before.files):
        return False
    if not ctx.quiet("sudo", "add-apt-repository", "-y", "--no-update", "--component", COMPONENT):
        return False
    return _verify_enabled(ctx)


def _back_up_sources(ctx: SystemContext, files: Iterable[str]) -> bool:
    """Copies each sources file into BACKUP_ROOT and records it, so rollback restores it as it was."""
    if not ctx.quiet("sudo", "mkdir", "-p", str(BACKUP_ROOT)):
        return False
    stamp = int(time.time())
    return all(_back_up(ctx, Path(file), stamp) for file in sorted(set(files)))


def _back_up(ctx: SystemContext, original: Path, stamp: int) -> bool:
    # The whole path names the backup, so files sharing a name in different directories keep separate copies.
    backup = f"{BACKUP_ROOT}/{'_'.join(original.parts[1:])}.backup-{stamp}"
    if not ctx.quiet("sudo", "cp", "-a", str(original), backup):
        return False
    ctx.track(f"FILE_BACKUP:{backup}|{original}")
    return True


def _verify_enabled(ctx: SystemContext) -> bool:
    after = _official(ctx)
    # add-apt-repository exits 0 without a change when the Ubuntu entries are in a file it does not edit.
    if after is None or _missing(after.official):
        ctx.t.logger.error(f"The {COMPONENT} apt component is still missing; enable it by hand and re-run.")
        return False
    ctx.t.logger.success(f"Enabled the {COMPONENT} apt component.")
    return True
